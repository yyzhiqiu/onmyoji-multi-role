from functools import lru_cache
from pathlib import Path
import re
import cv2
import numpy as np


def _ambiguous_account_error_cls():
    """Return an error class subclassing both AmbiguousAccountError (HardStopError) and role_vision.RotationError."""
    try:
        from module.exception import AmbiguousAccountError as _BaseAmbiguous
    except ImportError:
        class _BaseAmbiguous(RuntimeError):
            pass
    try:
        from module.role_vision import RotationError as _RVRotationError
    except ImportError:
        _RVRotationError = None
    if _RVRotationError is None or issubclass(_BaseAmbiguous, _RVRotationError):
        return _BaseAmbiguous
    cached = getattr(_ambiguous_account_error_cls, '_cache', None)
    if cached is not None and cached[0] is _BaseAmbiguous and cached[1] is _RVRotationError:
        return cached[2]

    class AmbiguousAccountError(_BaseAmbiguous, _RVRotationError):
        """Duplicate account display names prevent safe account selection."""

    _ambiguous_account_error_cls._cache = (_BaseAmbiguous, _RVRotationError, AmbiguousAccountError)
    return AmbiguousAccountError

@lru_cache(maxsize=1)
def _sdk_logo():
    return cv2.imread(str(Path(__file__).resolve().parents[1]/'rotation_reference'/'account-list-logo.png'))

def _has_header(image):
    result = cv2.matchTemplate(image[174:287,500:780], _sdk_logo(), cv2.TM_SQDIFF_NORMED)
    return cv2.minMaxLoc(result)[0] < 0.012

def _icon_centers(image):
    # 下拉框一次展示约三行。只使用完整的登录方式图标，裁掉的行留到下一屏读取。
    top, bottom = 288, 564
    hsv = cv2.cvtColor(image[top:bottom,432:489], cv2.COLOR_BGR2HSV)
    colored = (hsv[:,:,1] > 94) & (hsv[:,:,2] > 120)
    stripes = np.flatnonzero(colored.sum(axis=1) >= 11)
    if not stripes.size:
        return []
    runs = np.split(stripes, np.flatnonzero(np.diff(stripes) > 1) + 1)
    return [int(top + (run[0]+run[-1])//2) for run in runs
            if 35 <= len(run) <= 50 and run[0] > 0 and run[-1] < bottom-top-1]

def _footer(image):
    from module.role_vision import find
    return bool(find(image,'sdk-list',(465,492,599,518),(415,320,718,588),.021))

def is_saved_list(image):
    return _has_header(image) and (len(_icon_centers(image)) >= 2 or _footer(image))

def normalize_login(value):
    from module.role_vision import norm
    value = norm(value)
    phone = re.fullmatch(r'(\d{3})[＊*•·]{3,}(\d{4})',value)
    return phone[1] + '****' + phone[2] if phone else value

def read_account_name(image, center_y):
    """账号名固定为一行，避免文字检测把中文名称拆成多个片段。"""
    from module.ocr.models import get_ocr_model
    strip = image[center_y-33:center_y+4, 490:808]
    ys, xs = np.where(np.max(strip, axis=2) < 170)
    if not xs.size:
        return None
    crop = strip[max(0, ys.min()-3):ys.max()+4, max(0, xs.min()-3):xs.max()+4]
    label, confidence = get_ocr_model().ocr_single_line(np.ascontiguousarray(crop))
    label = normalize_login(label)
    if confidence < .90 or not 2 <= len(label) <= 64 or '登录' in label:
        return None
    return label, 490+int(xs.mean()), center_y-14


def visible_accounts(image):
    from module.role_vision import RotationError
    if not is_saved_list(image):
        raise RotationError('当前不是网易已保存账号列表')
    result = {}
    for center_y in _icon_centers(image):
        # 顶部弹窗会裁掉姓名上缘，留到上一屏读取完整行。
        if center_y < 318:
            continue
        # 与登录确认页使用同一整行读法，分段识别会把掩码手机号截成半个名称。
        row = read_account_name(image, center_y)
        if row is None or row[0] in {'常用', '添加新账号', '删除记录'}:
            raise RotationError('有一行账号名称未读清，请等列表停稳后重新识别')
        name, x, y = row
        if name in result:
            raise _ambiguous_account_error_cls()('网易列表有重复的账号显示名称，无法安全区分')
        result[name] = (x, y)
    if not result:
        raise RotationError('当前屏没有可完整读取的账号行')
    return result

def _stable(image):
    import time
    from module.role_vision import frame, RotationError
    def sample(im):
        return cv2.cvtColor(im[288:564,434:800],cv2.COLOR_BGR2GRAY)
    last=sample(image)
    end=time.monotonic()+12
    while time.monotonic()<end:
        time.sleep(.18)
        image=frame()
        current=sample(image)
        if is_saved_list(image) and cv2.absdiff(last,current).mean()<.65:
            return image
        last=current
    raise RotationError('账号列表仍在移动，请停止滑动后再识别')

def _scroll(toward_bottom):
    from module.role_vision import adb,wait
    import time
    start,end=(507,385) if toward_bottom else (375,505)
    adb('shell','input','swipe',630,start,630,end,520)
    time.sleep(.65)
    return _stable(wait({'list'},8)[1])

def _same(a,b):
    return list(a)==list(b) and all(abs(a[name][1]-b[name][1])<=3 for name in a)

def walk_accounts(image, target=None):
    """列出整个已保存列表，或返回目标在当前画面的位置。不能重用翻页前的坐标。"""
    from module.role_vision import RotationError
    image=_stable(image)
    current=visible_accounts(image)
    if target is not None and target in current:
        return current[target]
    # 用户可能把列表停在中间。先抵达顶部，再向下扫描并校验相邻页有重叠。
    for _ in range(48):
        previous=current
        image=_scroll(False)
        current=visible_accounts(image)
        if _same(previous,current):
            break
    else:
        raise RotationError('网易账号列表未能回到顶部，请重新识别')
    ordered=list(current)
    for _ in range(48):
        if target is not None and target in current:
            return current[target]
        if _footer(image):
            if target is None:
                return ordered
            raise RotationError('完整的网易列表里找不到所选账号')
        previous=current
        image=_scroll(True)
        current=visible_accounts(image)
        page=list(current)
        overlap=next((size for size in range(min(len(ordered),len(page)),0,-1)
                      if ordered[-size:]==page[:size]),0)
        if not overlap:
            raise RotationError('翻页后账号行不连续，本次没有使用不完整的账号名单')
        extra=page[overlap:]
        if set(extra).intersection(ordered):
            raise _ambiguous_account_error_cls()('网易列表有同名账号，无法安全区分')
        ordered.extend(extra)
        if _same(previous,current) and not _footer(image):
            raise RotationError('未能确认网易账号列表底部，请重新识别')
    raise RotationError('网易账号列表超出本次识别范围')
