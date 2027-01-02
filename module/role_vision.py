"""从网易的已保存账号和游戏的「已有角色」页读取数据。坐标为 1280×720。"""
import base64, cv2, hashlib, importlib.util, re, struct, subprocess, time, unicodedata, os
from pathlib import Path
import numpy as np
from functools import lru_cache
from module.ocr.models import get_ocr_model

try:
    from module.exception import RotationError, HardStopError
except ImportError:
    class RotationError(RuntimeError):
        pass

    class HardStopError(RotationError):
        pass

try:
    from module.ocr.vision_ocr import box_bounds, clamp_roi
except ImportError:
    import sys as _sys
    _vo_spec = importlib.util.spec_from_file_location(
        '_role_vision_vision_ocr',
        Path(__file__).resolve().parent / 'ocr' / 'vision_ocr.py',
    )
    _vo_mod = importlib.util.module_from_spec(_vo_spec)
    _sys.modules[_vo_spec.name] = _vo_mod
    _vo_spec.loader.exec_module(_vo_mod)
    box_bounds = _vo_mod.box_bounds
    clamp_roi = _vo_mod.clamp_roi

try:
    from module.role_vision_parser import (
        detect_auth_prompt_tokens,
        parse_profile_identity_tokens,
        parse_title_fallback,
    )
except ImportError:
    import sys as _sys
    _rvp_spec = importlib.util.spec_from_file_location(
        '_role_vision_parser_fallback',
        Path(__file__).resolve().parent / 'role_vision_parser.py',
    )
    _rvp_mod = importlib.util.module_from_spec(_rvp_spec)
    _sys.modules[_rvp_spec.name] = _rvp_mod
    _rvp_spec.loader.exec_module(_rvp_mod)
    detect_auth_prompt_tokens = _rvp_mod.detect_auth_prompt_tokens
    parse_profile_identity_tokens = _rvp_mod.parse_profile_identity_tokens
    parse_title_fallback = _rvp_mod.parse_title_fallback

ROOT=Path(__file__).resolve().parents[1]
REF=ROOT/'rotation_reference'


class AuthExpiredError(RotationError):
    """账号登录授权已过期，需要用户扫码或重新授权。"""

    def __init__(self, message, *, provider='', screenshot=None):
        super().__init__(message)
        self.provider = provider
        self.screenshot = screenshot  # BGR 1280x720 ndarray or None


ANDROID_SERIAL = os.environ.get('ANDROID_SERIAL', '127.0.0.1:15555')
_ADB_RECONNECT_COOLDOWN = 10.0
_last_adb_connect_mono = 0.0


def get_android_serial() -> str:
    return os.environ.get('ANDROID_SERIAL') or ANDROID_SERIAL


def ensure_adb_connected(*, force: bool = False, timeout: float = 8.0) -> bool:
    """Ensure TCP/IP ADB emulator serial is connected (rate-limited, auto-heals offline drops)."""
    global _last_adb_connect_mono
    serial = get_android_serial().strip()
    if ':' not in serial:
        return True
    now = time.monotonic()
    if not force and (now - _last_adb_connect_mono) < _ADB_RECONNECT_COOLDOWN:
        return True
    _last_adb_connect_mono = now
    try:
        res = subprocess.run(
            ['adb', 'connect', serial],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        out = (res.stdout or '').lower()
        if res.returncode == 0 and ('connected to' in out or 'already connected' in out) and 'offline' not in out:
            return True
        if force:
            subprocess.run(
                ['adb', 'disconnect', serial],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            res2 = subprocess.run(
                ['adb', 'connect', serial],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout,
            )
            out2 = (res2.stdout or '').lower()
            return res2.returncode == 0 and ('connected to' in out2 or 'already connected' in out2)
    except (OSError, subprocess.SubprocessError):
        return False
    return False


def adb(*args, timeout=12):
    serial = get_android_serial()
    cmd = ['adb', '-s', serial, *map(str, args)]
    try:
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.CalledProcessError:
        if ':' in serial and ensure_adb_connected(force=True):
            return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=timeout)
        raise
FRAME_TIMEOUT = 25


class FrameUnavailable(RuntimeError):
    """两次只读取图均失败，与账号识别或操作失败分开处理。"""


def _capture_frame(png=False):
    from module.device.method.adb import load_screencap
    from module.device.method.utils import ImageTruncated
    if png:
        data = adb('exec-out', 'screencap', '-p', timeout=FRAME_TIMEOUT)
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
        if image is None:
            raise ImageTruncated('PNG 画面无法解码')
        return image

    data = adb('exec-out', 'screencap', timeout=FRAME_TIMEOUT)
    if len(data) < 12:
        raise ImageTruncated('原始截图缺少文件头')
    width, height, pixel_format = struct.unpack_from('<III', data)
    # screencap 使用 12 或 16 字节的头。先校验整帧长度，避免把残缺的画面交给 OCR。
    if pixel_format not in (1, 2) or len(data) - width * height * 4 not in (12, 16):
        raise ImageTruncated('原始截图格式或长度异常')
    # OAS 的原始截图解码返回 RGB，角色识别模板和原 PNG 路径均使用 BGR。
    return cv2.cvtColor(load_screencap(data), cv2.COLOR_RGB2BGR)


def frame():
    from module.device.method.utils import ImageTruncated
    from module.logger import logger
    from module.role_displacement import observe
    for png in (False, True):
        try:
            image = _capture_frame(png)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError, ImageTruncated) as exc:
            reason = f'等待 {FRAME_TIMEOUT} 秒超时' if isinstance(exc, subprocess.TimeoutExpired) else '未返回完整画面'
            if png:
                raise FrameUnavailable(f'模拟器连续两次取图失败，最后一次{reason}') from exc
            logger.warning(f'模拟器原始截图{reason}，再取一张 PNG 画面')
            continue
        if image.shape[:2] != (720, 1280):
            raise RotationError(f'模拟器画面为 {image.shape[1]}×{image.shape[0]}，角色识别需要 1280×720')
        observe(image, bgr=True)
        return image

def tap(x,y): adb('shell','input','tap',int(x),int(y))
def norm(s): return unicodedata.normalize('NFKC',s).strip().replace(' ','')
def key(*v): return hashlib.sha256('\x00'.join(v).encode()).hexdigest()[:24]
def masked(s):
    if '@' in s:
        a,b=s.split('@',1);return a[:3]+'•••@'+b
    if re.fullmatch(r'\d{11}',s): return s[:3]+'••••'+s[-4:]
    return s
def _image_hw(im):
    if im is None:
        return None
    shape = getattr(im, 'shape', None)
    if shape is not None:
        try:
            if len(shape) >= 2 and int(shape[0]) > 0 and int(shape[1]) > 0:
                return int(shape[0]), int(shape[1])
        except (TypeError, ValueError):
            return None
        return None
    data = getattr(im, 'data', None)
    if isinstance(data, list) and data and isinstance(data[0], list) and data[0]:
        return len(data), len(data[0])
    return None


@lru_cache(maxsize=32)
def ref(n):
    image = cv2.imread(str(REF/(n+'.png')))
    if image is None:
        raise RotationError(f'缺少识别参考图: {n}')
    return image


def find(im,n,box,area=None,tol=.025):
    hw = _image_hw(im)
    if hw is None:
        return None
    ih, iw = hw
    ref_im = ref(n)
    rhw = _image_hw(ref_im)
    if rhw is None:
        return None
    tbox = clamp_roi(rhw, *box)
    if tbox is None:
        return None
    x, y, X, Y = tbox
    raw_area = area or (max(0, x-3), max(0, y-3), min(iw, X+3), min(ih, Y+3))
    sbox = clamp_roi((ih, iw), *raw_area)
    if sbox is None:
        return None
    a, b, A, B = sbox
    if (B - b) < (Y - y) or (A - a) < (X - x):
        return None
    tpl=ref_im[y:Y,x:X]; res=cv2.matchTemplate(im[b:B,a:A],tpl,cv2.TM_SQDIFF_NORMED)
    low,_,pos,_=cv2.minMaxLoc(res)
    return (int(a+pos[0]+(X-x)/2),int(b+pos[1]+(Y-y)/2)) if low<tol else None


def is_role_confirmation(im):
    hw = _image_hw(im)
    if hw != (720, 1280):
        return False
    from tasks.Restart.assets import RestartAssets
    if not RestartAssets.I_LOGIN_SPECIFIC_SERVE.match(im[:, :, ::-1].copy()):
        return False
    # 左上角返回图标单独并不唯一，必须同时读到本页底部的提示。
    return any(text == '点击屏幕进入游戏' for text, *_ in boxes(im, (450, 558, 845, 686)))


def confirm_entry(im, name, zone, corrected_name=None, ocr_at_edit=None):
    display_name = corrected_name or name
    spellings = {norm(text) for text in (name, corrected_name, ocr_at_edit) if text}
    from module.logger import logger
    try:
        selected_marker = ref('selected-role-check')
    except RotationError as exc:
        raise RotationError('角色勾选标记缺失') from exc
    mh, mw = selected_marker.shape[:2]
    for attempt in range(3):
        hw = _image_hw(im)
        if hw != (720, 1280) or not is_role_confirmation(im):
            raise RotationError('二次选角页已变化，请查看模拟器预览')
        words = boxes(im, (2, 100, 475, 690))
        hits = [(x,y,zy) for text,x,y,left,sc in words if text in spellings and 105 <= left <= 145
                for z,_,zy,zleft,zsc in words if norm(zone) == {'静灵廷':'瀞灵廷','浄灵廷':'瀞灵廷'}.get(z,z)
                and 23 <= zy-y <= 52 and abs(zleft-left) < 14]
        if len(hits) != 1:
            raise RotationError(f'二次选角页未唯一找到「{zone} · {display_name}」，已停止')
        x,y,zy = hits[0]
        center=(y+zy)//2
        tbox = clamp_roi(hw, 310, center - 39, 410, center + 44)
        if tbox is None or (tbox[3] - tbox[1]) < mh or (tbox[2] - tbox[0]) < mw:
            raise RotationError('二次选角勾选区域越界，已停止')
        tile = im[tbox[1]:tbox[3], tbox[0]:tbox[2]]
        error=cv2.matchTemplate(tile,selected_marker,cv2.TM_SQDIFF_NORMED).min()
        if error < .035:
            logger.info(f'二次选角 | 已核对勾选「{zone} · {display_name}」，进入游戏')
            tap(640,622)
            return
        if attempt < 2:
            logger.info(f'二次选角 | 正在选择「{zone} · {display_name}」')
            tap(x,y);time.sleep(1.0);im=frame()
    raise RotationError('二次选角后未能核实勾选标记，已停止')


def _title_ocr_fallback(im):
    """右侧图标因高亮/深色联动壁纸透底得分略低时，用底部「进入游戏」+ 右侧栏文字兜底。"""
    if get_ocr_model() is None:
        return False
    center = [t for t, *_ in boxes(im, (480, 540, 780, 645))]
    sidebar = [t for t, *_ in boxes(im, (1175, 100, 1278, 660))]
    return parse_title_fallback(center, sidebar)


def kind(im):
    if _image_hw(im) != (720, 1280):
        return 'other'
    from module.sdk_accounts import is_saved_list
    if is_saved_list(im): return 'list'
    if find(im,'sdk-collapsed',(583,419,690,449),(510,342,760,590),.012): return 'login'
    if find(im,'sdk-center',(897,215,987,248),tol=.012): return 'center'
    if find(im,'mail-roles',(208,140,364,185),tol=.025): return 'roles'
    if find(im,'qq-profile',(566,60,688,99),tol=.026): return 'profile'
    # 2026-11-25 客户端更新：标题页适龄标志从绿色 8+（约 164,565）换成橙色 16+（左下约 11,562）。
    # 2026-11-29 实测修正：此前裁切 (11,542,67,634) 把标志上方 y=542..561 共 20px 背景图一并裁入，
    # 当 16+ 标志横向偏移（x=11 -> x=163）或登录背景变化时 SQDIFF 飙升至 0.065 误判为 other 死循环。
    # 现收紧为纯 16+ 标志内部区域 (15,565,63,633)（不含任何背景像素），新标志先行、旧 8+ 保留回退；右侧头像核对不变。
    if (find(im,'qq-title',(15,565,63,633),(0,530,455,675),tol=.032)
            or find(im,'qq-title',(164,565,209,606),(0,530,455,675),tol=.032)):
        # 资源更新会更换登录背景。底部适龄标仍要求亮度精确匹配；
        # 右侧头像为透明图标，只比对它的纹理，避免背景颜色挡住识别。
        # 2026-12-23 魔卡少女樱联动壁纸右侧窗光过亮，透底将 CCOEFF 拉低至 0.7704；
        # 放宽快速通道至 0.70，并在更极端壁纸下通过 _title_ocr_fallback 兜底。
        marker=ref('qq-title')[291:336,1202:1248]
        score=cv2.matchTemplate(im[286:341,1197:1253],marker,cv2.TM_CCOEFF_NORMED).max()
        if score>=.70 or _title_ocr_fallback(im):return 'title'
    if is_role_confirmation(im):return 'role_confirm'
    from tasks.GameUi.courtyard_hud import courtyard_controls, town_landmarks
    from types import SimpleNamespace
    view = SimpleNamespace(device=SimpleNamespace(image=cv2.cvtColor(im, cv2.COLOR_BGR2RGB)))
    # 登录流程只能从真正的庭院核对角色；町中交回页面导航。
    if town_landmarks(view):return 'other'
    for n in ['mail-yard','qq-yard']:
        if find(im,n,(134,140,154,170),tol=.065) and (find(im,n,(541,135,557,169),(515,112,587,195),.08) or find(im,n,(1175,145,1223,178),tol=.085)):return 'yard'
    if courtyard_controls(view):return 'yard'
    return 'other'
CLEAN_KNOWN_PAGES = frozenset({'center', 'login', 'list', 'roles', 'role_confirm', 'profile'})
OCR_STALL_FALLBACK_SECONDS = 4.0
_POLL_FAST_SECONDS = 0.45
_POLL_IDLE_SECONDS = 0.70
_POLL_ADAPTIVE_THRESHOLD_SECONDS = 10.0
_FOLLOW_TAP_RETRY_SECONDS = 8.0
_STABLE_POLL_SECONDS = 0.55
_PROFILE_POLL_SECONDS = 0.50


def _adaptive_poll_sleep(stalled_seconds: float) -> float:
    return _POLL_FAST_SECONDS if stalled_seconds < _POLL_ADAPTIVE_THRESHOLD_SECONDS else _POLL_IDLE_SECONDS


def should_scan_login_ocr(page, *, entering_game=False, stalled_seconds=0.0, targets=None):
    """判定当前页面是否需要执行全帧 OCR 弹窗扫描（模板弹窗始终每帧检测）。
    - 已明确匹配非庭院目标页：跳过 2.3s 全帧 OCR，立刻推进下一步；
    - 未知页面 ('other') 或进入庭院流程中的庭院/标题页：保持全帧 OCR，捕获未完成战斗/自动加成/扩展包/运签/热更新；
    - 已知干净页面（用户中心/登录/账号列表/选角/设置/庭院离开）：仅在卡顿 >= 4s 时兜底扫描 OCR。"""
    if targets and page in targets and not entering_game:
        return False
    if page == 'other':
        return True
    if entering_game and page in ('yard', 'title'):
        return True
    if page in CLEAN_KNOWN_PAGES:
        return stalled_seconds >= OCR_STALL_FALLBACK_SECONDS
    return stalled_seconds >= OCR_STALL_FALLBACK_SECONDS


def read_login_page(notices, *, entering_game, targets=None, stalled_seconds=0.0, allow_ocr=None):
    im = frame()
    page = kind(im)
    use_ocr = (
        should_scan_login_ocr(
            page,
            entering_game=entering_game,
            stalled_seconds=stalled_seconds,
            targets=targets,
        )
        if allow_ocr is None
        else bool(allow_ocr)
    )
    if notices.handle(im, tap, allow_login_close=entering_game and page == 'other', allow_ocr=use_ocr):
        return None, im
    return page, im


def initial_page_with_frame():
    """读取初始登录相关页面并返回 ``(page, frame)``，供交接流程复用首帧避免重复截屏与 OCR。"""
    from module.login_notices import LoginNotices
    notices = LoginNotices()
    started = time.monotonic()
    end = started + 30
    while time.monotonic() < end:
        page, im = read_login_page(
            notices,
            entering_game=True,
            stalled_seconds=time.monotonic() - started,
        )
        if page is not None:
            return page, im
        time.sleep(0.5)
    raise RotationError('登录提示连续出现，30 秒内未恢复可识别的游戏画面')


def initial_page():
    """上次切号若停在登录推广页，先按登录流程关闭，再让任务导航接管。"""
    page, _ = initial_page_with_frame()
    return page


def detect_auth_prompt(im):
    """识别网易登录后弹出的第三方授权过期 / 扫码授权页面。"""
    if _image_hw(im) != (720, 1280):
        return None
    crop = np.ascontiguousarray(im[0:640, 80:1200])
    texts = []
    for v in get_ocr_model().detect_and_ocr(crop):
        if getattr(v, 'score', 0) >= 0.65:
            t = norm(getattr(v, 'ocr_text', '') or '')
            if t:
                texts.append(t)
    return detect_auth_prompt_tokens(texts)


def crop_auth_qr(im, auth_info=None):
    """裁切授权二维码区域（默认去掉底部系统导航栏），输入输出均为 BGR ndarray。"""
    if im is None or getattr(im, 'shape', None) is None or im.shape[:2] != (720, 1280):
        return im
    box = (auth_info or {}).get('crop') if isinstance(auth_info, dict) else None
    if isinstance(box, (tuple, list)) and len(box) == 4:
        x1, y1, x2, y2 = (max(0, int(v)) for v in box)
        x2, y2 = min(1280, x2), min(720, y2)
        if x2 > x1 and y2 > y1:
            return np.ascontiguousarray(im[y1:y2, x1:x2])
    return np.ascontiguousarray(im[0:648, 0:1280])


def wait(types,limit=55,*,enter_zone=None,detect_auth=False):
    from module.login_notices import LoginNotices
    notices = LoginNotices()
    started = time.monotonic()
    end = started + limit; last = 'other'
    same_page_since = started
    title_since=None; next_entry=0; entries=0
    auth_hits = 0; next_auth_check = 0.0
    entering_game = 'yard' in types and types <= {'yard','role_confirm'}
    while True:
        loop_now = time.monotonic()
        if loop_now >= end:
            break
        stalled = max(0.0, loop_now - same_page_since)
        page, im = read_login_page(
            notices,
            entering_game=entering_game,
            targets=types,
            stalled_seconds=stalled,
        )
        if page is None:
            same_page_since = loop_now
            time.sleep(_POLL_FAST_SECONDS)
            continue
        if page != last:
            same_page_since = loop_now
        last = page
        if last in types:return last,im
        if last != 'other':
            auth_hits = 0
        elif detect_auth and time.monotonic() >= next_auth_check:
            next_auth_check = time.monotonic() + 2.0
            auth_info = detect_auth_prompt(im)
            if auth_info:
                auth_hits += 1
                if auth_hits >= 2:
                    raise AuthExpiredError(
                        auth_info['message'],
                        provider=auth_info['provider'],
                        screenshot=im.copy(),
                    )
            else:
                auth_hits = 0
        if enter_zone and last=='title':
            # 选完区服后标题会先显示、再接受输入；只在同一个标题页稳定后重试。
            now=time.monotonic()
            if title_since is None:title_since=now
            if now-title_since>=2 and now>=next_entry and entries<3:
                from module.logger import logger
                entries+=1;next_entry=now+15
                logger.info(f'已选择「{enter_zone}」，第 {entries} 次点击进入游戏')
                tap(640,590)
                # 维护或更新提示只显示一瞬；在再次识别整页前先取几帧核对正文。
                from module.role_displacement import EntryUnavailable, entry_unavailable
                watch_until=time.monotonic()+6
                while time.monotonic()<watch_until:
                    message=entry_unavailable(frame())
                    if message:raise EntryUnavailable(message)
                    time.sleep(0.35)
        else:title_since=None
        if 'roles' in types and find(im,'new-zone-offer',(454,245,819,325),tol=.04) and find(im,'new-zone-offer',(463,424,607,480),tol=.025):tap(528,450);time.sleep(0.7)
        time.sleep(_adaptive_poll_sleep(stalled))
    labels={'role_confirm':'二次选角页','title':'游戏标题页','yard':'庭院','roles':'已有角色列表','profile':'角色设置','center':'网易用户中心','list':'已保存账号列表','login':'登录页','other':'未识别的页面'}
    wanted='或'.join(labels.get(k,k) for k in sorted(types))
    evidence = ''
    if last == 'other' and 'yard' in types:
        # 保留最近一次未知页面，供核对真实阻断原因；不向网页公开或持续积累截图。
        from module.role_store import D
        try:
            ok, data = cv2.imencode('.png', im)
            if ok:
                with open(D/'last-unknown.tmp', 'wb') as output:
                    os.fchmod(output.fileno(), 0o600)
                    output.write(data.tobytes())
                os.replace(D/'last-unknown.tmp', D/'last-unknown.png')
                evidence = '（已保存最后一帧）'
        except OSError:
            pass
    raise RotationError(f'{limit} 秒内未到达{wanted}，当前为{labels.get(last,last)}{evidence}')
def boxes(im,rect):
    hw = _image_hw(im)
    if hw is None:
        return []
    clamped = clamp_roi(hw, *rect)
    if clamped is None:
        return []
    x, y, X, Y = clamped
    out = []
    for v in get_ocr_model().detect_and_ocr(im[y:Y, x:X]) or ():
        if getattr(v, 'score', 0) <= .72:
            continue
        bounds = box_bounds(getattr(v, 'box', None))
        if bounds is None:
            continue
        left, _, _, _, cx, cy = bounds
        out.append((norm(v.ocr_text), int(cx) + x, int(cy) + y, int(left) + x, float(v.score)))
    return out
def roles(im, require_name=True, target=None, target_names=None, known_names_by_zone=None):
    if kind(im)!='roles':raise RotationError('未确认是「已有角色」页')
    hw = _image_hw(im)
    words=boxes(im,(417,120,1065,620));grouped={}
    for s,x,y,left,score in words:
        side=0 if x<740 else 1
        if not (516+334*side-8<=left<=533+334*side or side==1 and 837<=left<=867):continue
        if y<142 or y>559 or len(s)<2:continue
        dates=[t for t,xx,yy,ll,sc in words if (xx<740)==(side==0) and abs(yy-y-34)<13 and any(k in t for k in ('前','刚','今天','昨日','小时','分钟','天','登录'))]
        names=[t for t,xx,yy,ll,sc in words if (xx<740)==(side==0) and abs(yy-y-75)<12 and not t.isdecimal() and xx>530+side*327]
        if not dates:continue
        if score < .83:
            # 先确认卡片的日期和布局，再独立识别区名这一行。两次读数必须一致。
            right = min(left + 200, 730 if side == 0 else 1064)
            cbox = clamp_roi(hw, left - 8, y - 21, right, y + 20)
            if cbox is None:
                continue
            crop = np.ascontiguousarray(im[cbox[1]:cbox[3], cbox[0]:cbox[2]])
            checked, confidence = get_ocr_model().ocr_single_line(crop)
            if confidence < .90 or norm(checked) != s:
                continue
        zone={'静灵廷':'瀞灵廷','浄灵廷':'瀞灵廷'}.get(s,s)
        card={'zone':zone,'name':names[-1] if names else None,'point':(x,y)}
        grouped.setdefault(zone,[]).append(card)

    accepted = {norm(n) for n in (target_names or ()) if n}
    known_map = known_names_by_zone or {}
    out = {}
    for zone, group in grouped.items():
        if len(group) == 1:
            card = group[0]
            if require_name and not card['name']:
                continue
            out[zone] = card
            continue
        # 同一区服存在多张角色卡：
        # 1) 若正在查找其他区服，不因无关区服多卡阻断本次选角，取固定首张作稳定性签名；
        # 2) 若正是目标区服或全量扫描且提供了已知角色名，按卡片角色名精确消歧；
        # 3) 仅在无法按角色名唯一区分时才熔断，绝不盲选。
        if target is not None and zone != target:
            first_card = min(group, key=lambda c: (c['point'][1], c['point'][0]))
            if require_name and not first_card['name']:
                continue
            out[zone] = first_card
            continue
        zone_names = accepted if (target is not None and zone == target) else {
            norm(n) for n in (known_map.get(zone) or ()) if n
        }
        if zone_names:
            matches = [c for c in group if c['name'] and norm(c['name']) in zone_names]
            if len(matches) == 1:
                out[zone] = matches[0]
                continue
            if len(matches) > 1:
                raise HardStopError(
                    f'「{zone}」出现重复角色卡片（同名「{matches[0]["name"]}」），位置 {matches[0]["point"]} 与 {matches[1]["point"]}，不能唯一选择'
                )
        raise HardStopError(
            f'「{zone}」出现重复角色卡片，位置 {group[0]["point"]} 与 {group[1]["point"]}，不能仅凭区名选择'
        )
    if not out: raise RotationError('此账号没有识别到有效的已有角色卡片')
    return out
def _save_role_list_evidence(image):
    """只保留最近一帧异常选角画面，供排查；不通过网页公开。"""
    from module.role_store import D
    try:
        ok, data = cv2.imencode('.png', image)
        if ok:
            with open(D/'last-role-list.tmp', 'wb') as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(data.tobytes())
            os.replace(D/'last-role-list.tmp', D/'last-role-list.png')
    except OSError:
        pass

def stable_roles(require_name=True, target=None, target_names=None, known_names_by_zone=None):
    """动画和单帧 OCR 歧义只做有界重读；两帧位置、区服和姓名一致才允许选角。"""
    from module.logger import logger
    _, image = wait({'roles'})
    previous = None
    reason = '区服卡片尚未稳定'
    reported = False
    for attempt in range(6):
        try:
            current = roles(
                image,
                require_name=require_name,
                target=target,
                target_names=target_names,
                known_names_by_zone=known_names_by_zone,
            )
        except RotationError as error:
            reason = str(error)
            previous = None
            _save_role_list_evidence(image)
            if not reported:
                logger.info(f'角色列表暂未稳定，正在重新读取：{reason}')
                reported = True
        else:
            if previous is not None and current.keys() == previous.keys() and all(
                row['name'] == previous[zone]['name']
                and all(abs(a-b) <= 10 for a,b in zip(row['point'],previous[zone]['point']))
                for zone,row in current.items()
            ):
                if reported:
                    logger.info('角色列表已连续两次确认一致，继续核验角色身份')
                return current
            previous = current
            reason = '区服卡片的位置、区名或姓名尚未连续两次一致'
        if attempt < 5:
            time.sleep(_STABLE_POLL_SECONDS)
            image = frame()
    _save_role_list_evidence(image)
    raise RotationError(f'角色列表连续 6 次读取仍未稳定：{reason}（已保存异常画面，未选择角色）')

def all_roles(target=None, target_names=None, known_names_by_zone=None):
    # 逐屏只读已有角色；排行随最近登录变化，不保存行号。
    found={};last=None
    for _ in range(10):
        rows=stable_roles(
            require_name=target is None,
            target=target,
            target_names=target_names,
            known_names_by_zone=known_names_by_zone,
        )
        if target is not None and target in rows:return rows[target]
        found.update(rows);sig=tuple(rows)
        if sig==last:break
        last=sig;adb('shell','input','swipe',900,530,900,222,460);time.sleep(.8)
    if target is not None:
        raise RotationError(f'已有角色列表未识别到「{target}」，本次读到：'+ '、'.join(found))
    return found
def follow_login_link(source, targets, locate, label, limit=90):
    """只有按钮所属页面仍在时才重试；一旦到达目标或出现陌生页面就停止点击。"""
    from module.login_notices import LoginNotices
    from module.logger import logger
    notices = LoginNotices()
    started = time.monotonic()
    end = started + limit
    stalled_since = started
    next_tap = 0
    attempts = 0
    while time.monotonic() < end:
        stalled = max(0.0, time.monotonic() - stalled_since)
        page, image = read_login_page(
            notices,
            entering_game=False,
            targets=targets,
            stalled_seconds=stalled,
        )
        if page is None:
            stalled_since = time.monotonic()
            time.sleep(_POLL_FAST_SECONDS)
            continue
        if page in targets:
            return page, image
        now = time.monotonic()
        if page == source and now >= next_tap and attempts < 5:
            point = locate(image) if callable(locate) else locate
            if point:
                attempts += 1
                logger.info(f'{label}，第 {attempts} 次点击')
                tap(*point)
                next_tap = now + _FOLLOW_TAP_RETRY_SECONDS
                stalled_since = now
        time.sleep(_adaptive_poll_sleep(stalled))
    raise RotationError(f'{limit} 秒内未能{label}，已点击 {attempts} 次，已停止切号')


def open_profile():
    return follow_login_link('yard', {'profile'}, (54, 62), '打开角色设置', limit=150)[1]


def profile_center_button(image):
    for ref_name, box in [('mail-profile', (220,482,278,535)), ('qq-profile', (220,444,278,499))]:
        point = find(image, ref_name, box, (182,423,308,573), .07)
        if point:
            return point
    return None


def enter_list():
    k,im=wait({'yard','profile','center','title','roles','login','list','role_confirm'},22)
    if k=='role_confirm':tap(45,57);k,im=wait({'title','roles'})
    if k=='roles':tap(1100,109);k,im=wait({'title'})
    if k=='yard':
        im=open_profile();k='profile'
    if k=='profile':
        k,im=follow_login_link('profile', {'center','login','list'}, profile_center_button, '打开网易用户中心', limit=150)
    if k=='title':
        k,im=follow_login_link('title', {'center','login','list'}, (1225,238), '从标题页打开用户中心', limit=150)
    if k=='center':
        k,im=follow_login_link('center', {'login','list'}, (941,232), '打开切换账号页', limit=150)
    if k=='login':
        k,im=follow_login_link('login', {'list'}, (824,334), '展开已保存账号列表', limit=150)
    return im
def select_account(s):
    from module.sdk_accounts import walk_accounts, normalize_login, read_account_name
    tap(*walk_accounts(enter_list(),target=s))
    _,im=wait({'login'})
    row = read_account_name(im, 333)
    if row is None:
        raise RotationError('登录确认页的账号名称未读清，已停止')
    if normalize_login(s) != row[0]:
        from module.logger import logger
        logger.warning(f'登录账号核验未通过，所选「{masked(s)}」，确认页读到「{masked(row[0])}」')
        raise HardStopError('登录确认页显示的账号与所选账号不一致，已停止')
    from module.role_displacement import before_login
    before_login(s)
    tap(640,432);_,im=wait({'title'},100,detect_auth=True)
    # SDK 关闭后标题页可能先出现一帧，等它接受操作再点「切换」。
    time.sleep(1.2)
    from module.logger import logger
    for attempt in range(1, 6):
        k,im=wait({'title','roles','role_confirm'},65)
        if k=='roles':return im
        if k=='role_confirm':
            tap(45,57)
            time.sleep(0.9)
            continue
        logger.info(f'标题页打开已有角色列表，第 {attempt}/5 次点击')
        tap(746,524)
        try:return wait({'roles'},18)[1]
        except RotationError:pass
    raise RotationError('标题页未打开已有角色列表')
def verify_profile(im, expected_name=None, corrected_name=None, ocr_at_edit=None):
    words=boxes(im,(150,274,505,450))
    s, uid = parse_profile_identity_tokens(words)
    if not s or s not in (expected_name, corrected_name, ocr_at_edit):
        # 高亮边框可能把「昵称」和名字粘成同一段，直接读取输入框内部。
        cbox = clamp_roi(_image_hw(im), 235, 288, 459, 321)
        if cbox is not None:
            value,score=get_ocr_model().ocr_single_line(np.ascontiguousarray(im[cbox[1]:cbox[3],cbox[0]:cbox[2]]))
            if value and score>=.80:s=norm(value)
    if not uid or not s:raise RotationError('进入游戏后未读到角色名或编号')
    return s,uid

def wait_profile_identity(expected_name=None, corrected_name=None, ocr_at_edit=None, limit=150):
    """设置页标题出现后，等待姓名和编号连续两帧一致；不以缓存身份代替实读。"""
    from module.logger import logger
    from module.login_notices import LoginNotices
    notices = LoginNotices()
    started = time.monotonic()
    end = started + limit
    stalled_since = started
    previous = None
    announced = False
    while time.monotonic() < end:
        image = frame()
        page = kind(image)
        use_ocr = page != 'profile' or (time.monotonic() - stalled_since) >= OCR_STALL_FALLBACK_SECONDS
        if notices.handle(image, tap, allow_ocr=use_ocr):
            previous = None
            stalled_since = time.monotonic()
            time.sleep(_PROFILE_POLL_SECONDS)
            continue
        identity = None
        if page == 'profile':
            try:
                identity = verify_profile(image, expected_name, corrected_name, ocr_at_edit)
            except RotationError:
                if not announced:
                    logger.info('角色设置已打开，等待姓名和编号加载完整')
                    announced = True
        if identity is not None and identity == previous:
            logger.info('已连续两次读到一致的角色姓名和编号')
            return identity
        if identity is not None:
            stalled_since = time.monotonic()
        previous = identity
        time.sleep(_PROFILE_POLL_SECONDS)
    raise RotationError(f'{limit} 秒内未连续读到稳定的角色名和编号，未执行任务')

def activate(s,zone,stored_uid=None,*,before_verify=None):
    from module.role_store import database
    with database() as db:
        known = db.execute("""SELECT r.name,p.manual_name,p.ocr_at_edit FROM role r LEFT JOIN role_preferences p ON p.a=r.a AND p.zone=r.zone
            WHERE r.a=? AND r.zone=? AND r.present=1 AND COALESCE(p.archived_at,0)=0""",(key(s),zone)).fetchone()
    corrected_name = known['manual_name'] if known else None
    ocr_at_edit = known['ocr_at_edit'] if known else None
    target_names = tuple(n for n in (known['name'] if known else None, corrected_name, ocr_at_edit) if n)
    select_account(s)
    row=all_roles(zone, target_names=target_names)
    # 高亮区服卡有时只读得到区名。二次选角与进庭院后的身份验证仍使用已保存的角色名或编号。
    expected_name = known['name'] if known else row['name']
    if not expected_name:
        raise RotationError('没有可用于核验的角色名，请先重新识别账号')
    tap(*row['point']);wait({'title'})
    page,im=wait({'yard','role_confirm'},130,enter_zone=zone)
    if page=='role_confirm':
        confirm_entry(im,expected_name,zone,corrected_name,ocr_at_edit)
        wait({'yard'},130)
    if before_verify:before_verify()
    open_profile()
    name,uid=wait_profile_identity(expected_name,corrected_name,ocr_at_edit)
    # 已核验的角色始终按实际编号校验；显示名只补充同一区服的 OCR 读法。
    if (stored_uid and stored_uid!=uid) or (not stored_uid and name not in (expected_name,corrected_name,ocr_at_edit)):
        raise HardStopError('角色身份二次核对不一致，未执行日常')
    # 弱性能设备可能在设置页动画尚未结束时吞掉关闭点击。只在仍看得到设置页时重试。
    from module.login_notices import LoginNotices
    notices = LoginNotices()
    close_started = time.monotonic()
    end = close_started + 65
    next_tap = 0
    while time.monotonic() < end:
        image = frame()
        page = kind(image)
        use_ocr = page == 'other' or (time.monotonic() - close_started) >= OCR_STALL_FALLBACK_SECONDS
        if notices.handle(image, tap, allow_ocr=use_ocr):
            time.sleep(_PROFILE_POLL_SECONDS)
            continue
        if page == 'yard':
            return name, uid
        if page == 'profile' and time.monotonic() >= next_tap:
            tap(1107, 100)
            next_tap = time.monotonic() + 5
        time.sleep(_PROFILE_POLL_SECONDS)
    raise RotationError('已核实角色，但设置页未能返回庭院')
