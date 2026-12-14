"""单设备网页控制：官方 scrcpy 负责采集/输入，本站只转发并验证身份。"""
import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import struct
import time
from collections import defaultdict, deque
from pathlib import Path

from aiohttp import web, WSMsgType

ROOT = Path(__file__).parent
AUTH = json.loads(Path(os.environ.get('WEB_AUTH_FILE', '/run/secrets/web-auth.json')).read_text())
ORIGIN = os.environ.get('PUBLIC_ORIGIN', 'http://localhost:8080').rstrip('/')
EXTRA_ORIGINS = {o.strip().rstrip('/') for o in os.environ.get('EXTRA_ALLOWED_ORIGINS', '').split(',') if o.strip()}
OPS_HOSTS = {o.split('://', 1)[-1].lower() for o in EXTRA_ORIGINS}
ALLOWED_ORIGINS = EXTRA_ORIGINS | {ORIGIN}
BASE = os.environ.get('CONTROL_BASE_PATH', '/android/')
SERIAL = os.environ.get('ANDROID_SERIAL', 'android:5555')
SECURE_COOKIE = ORIGIN.startswith('https://')
COOKIE = 'android_control_session'
SESSION_SECONDS = 8 * 3600
REMEMBER_SESSION_SECONDS = 90 * 86400
gate = asyncio.Lock()
attempts = defaultdict(deque)
log = logging.getLogger('android-control')


def valid_session(request):
    value = request.cookies.get(COOKIE, '')
    try:
        expiry, nonce, signature = value.split('.')
        payload = expiry + '.' + nonce
        expected = hmac.new(bytes.fromhex(AUTH['session_key']), payload.encode(), hashlib.sha256).hexdigest()
        return time.time() < int(expiry) <= time.time() + REMEMBER_SESSION_SECONDS + 60 and hmac.compare_digest(expected, signature)
    except (ValueError, TypeError):
        return False


def make_session(ttl=SESSION_SECONDS):
    payload = str(int(time.time()) + int(ttl)) + '.' + secrets.token_hex(16)
    signature = hmac.new(bytes.fromhex(AUTH['session_key']), payload.encode(), hashlib.sha256).hexdigest()
    return payload + '.' + signature


@web.middleware
async def security(request, handler):
    if request.method not in ('GET', 'HEAD') or request.path == '/ws':
        if request.headers.get('Origin') not in ALLOWED_ORIGINS:
            raise web.HTTPForbidden(text='不允许跨站操作')
    if request.path not in ('/login', '/healthz') and not valid_session(request):
        if request.path == '/ws' or request.path.startswith('/api/'):
            raise web.HTTPUnauthorized(text='请先登录')
        if request.path == '/preview':
            return web.Response(status=401, content_type='text/html', charset='utf-8',
                headers={'Cache-Control':'no-store','X-Frame-Options':'SAMEORIGIN',
                         'Content-Security-Policy':"default-src 'none'; frame-ancestors 'self'"},
                text='<html lang="zh-CN"><meta charset="utf-8"><p>登录已过期，<a target="_top" href="login?next=tasks">重新登录</a>后即可查看画面。</p></html>')
        if request.path == '/panel-session':
            if request.headers.get('X-Forwarded-Host', '').lower() in OPS_HOSTS:
                raise web.HTTPFound('/login')
            raise web.HTTPFound(BASE + 'login?next=tasks')
        raise web.HTTPFound(BASE + 'login')
    response = await handler(request)
    # 只有嵌入式预览允许同源框架，控制台和登录页继续使用各自原有的保护。
    preview = request.path in ('/', '/preview')
    ancestors = "'self'" if preview else "'none'"
    response.headers.update({
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer',
        'X-Frame-Options': 'SAMEORIGIN' if preview else 'DENY',
        'Content-Security-Policy': f"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-ancestors {ancestors}; base-uri 'self'; form-action 'self'",
    })
    return response


async def login(request):
    if request.method == 'GET':
        return web.Response(text=(ROOT / 'login.html').read_text(), content_type='text/html')
    ip = request.headers.get('X-Real-IP', request.remote or '?')
    now = time.monotonic()
    # 限制失败尝试；同时清理过期键，避免匿名请求让内存持续增长。
    for key in list(attempts):
        while attempts[key] and attempts[key][0] < now - 300:
            attempts[key].popleft()
        if not attempts[key]:
            attempts.pop(key, None)
    if len(attempts) >= 1000 or len(attempts[ip]) >= 5:
        return web.json_response({'error': '尝试过多，请五分钟后再试'}, status=429)
    attempts[ip].append(now)
    try:
        data = await request.json()
        username = str(data.get('username', ''))[:100]
        password = str(data.get('password', ''))
        if len(password) > 256:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        return web.json_response({'error': '请输入账号和密码'}, status=400)
    digest = await asyncio.to_thread(hashlib.scrypt, password.encode(), salt=bytes.fromhex(AUTH['salt']), n=16384, r=8, p=1, dklen=32)
    if not (hmac.compare_digest(username.encode(), AUTH['username'].encode()) and hmac.compare_digest(digest.hex(), AUTH['password_hash'])):
        return web.json_response({'error': '账号或密码不正确'}, status=401)
    attempts.pop(ip, None)
    raw_rem = data.get('remember', True)
    remember = raw_rem if isinstance(raw_rem, bool) else str(raw_rem).strip().lower() not in ('0', 'false', 'no', '')
    ttl = REMEMBER_SESSION_SECONDS if remember else SESSION_SECONDS
    response = web.json_response({'ok': True})
    response.set_cookie(COOKIE, make_session(ttl), max_age=ttl, path='/', secure=SECURE_COOKIE, httponly=True, samesite='Lax')
    return response


async def logout(request):
    response = web.json_response({'ok': True})
    response.del_cookie(COOKIE, path='/', secure=SECURE_COOKIE, httponly=True, samesite='Lax'); response.del_cookie(COOKIE, path=BASE, secure=SECURE_COOKIE, httponly=True, samesite='Strict')
    return response


async def adb(*args, timeout=20):
    process = await asyncio.create_subprocess_exec('adb', *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError('ADB 操作失败：' + stderr.decode(errors='replace')[:200])
    return stdout.decode(errors='replace').strip()


async def connect_device():
    await adb('connect', SERIAL)
    if await adb('-s', SERIAL, 'get-state') != 'device':
        raise RuntimeError('安卓暂未就绪，请稍后重新连接')


async def status(request):
    try:
        await connect_device()
        boot = await adb('-s', SERIAL, 'shell', 'getprop', 'sys.boot_completed')
        return web.json_response({'online': boot == '1', 'streaming': gate.locked(), 'width': 1280, 'height': 720})
    except Exception:
        return web.json_response({'online': False, 'streaming': gate.locked()})


async def launch(request):
    try:
        await connect_device()
        await adb('-s', SERIAL, 'shell', 'am', 'start', '-n', 'com.netease.onmyoji/.tag0', timeout=30)
        return web.json_response({'ok': True})
    except Exception:
        return web.json_response({'error': '游戏启动失败，请稍后再试'}, status=503)


def key_packet(code, action):
    return struct.pack('>BBIII', 0, action, code, 0, 0)


async def handle_input(message, writer):
    # 白名单消息转换；客户端无法传入 shell 命令或任意 ADB 目标。
    kind = message.get('type')
    if kind == 'touch':
        action = int(message['action'])
        x, y, width, height = [int(message[k]) for k in ('x', 'y', 'width', 'height')]
        if action not in (0, 1, 2) or not (1 <= width <= 4096 and 1 <= height <= 4096 and 0 <= x < width and 0 <= y < height):
            raise ValueError('Invalid touch')
        writer.write(struct.pack('>BBQiiHHHII', 2, action, 0xfffffffffffffffe, x, y, width, height, 0 if action == 1 else 65535, 0, 0))
    elif kind == 'key':
        code = int(message['code'])
        if code not in (3, 4, 19, 20, 21, 22, 24, 25, 61, 62, 66, 67, 111, 112, 122, 123, 124, 187):
            raise ValueError('Unsupported key')
        writer.write(key_packet(code, 0) + key_packet(code, 1))
    elif kind == 'text':
        value = str(message.get('text', '')).encode()
        if len(value) > 4096:
            raise ValueError('Text too long')
        # scrcpy 原生 UTF-8 文本输入，适合账号和密码；不记录输入内容。
        writer.write(struct.pack('>BI', 1, len(value)) + value)
    elif kind == 'paste':
        value = str(message.get('text', '')).encode()
        if len(value) > 4096:
            raise ValueError('Text too long')
        writer.write(struct.pack('>BQB I', 9, 0, 1, len(value)) + value)
    else:
        raise ValueError('Unsupported input')
    await writer.drain()


async def stream(request):
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8192)
    await ws.prepare(request)
    if gate.locked():
        await ws.send_json({'type': 'error', 'message': '已有一个控制页面连接，请先关闭另一个页面，再重新连接'})
        await ws.close()
        return ws
    async with gate:
        process = None
        writers = []
        tasks = []
        port = None
        try:
            await ws.send_json({'type': 'status', 'message': '正在连接安卓…'})
            await connect_device()
            await adb('-s', SERIAL, 'push', '/app/scrcpy-server.jar', '/data/local/tmp/desk-scrcpy.jar')
            scid = secrets.randbelow(0x7fffffff)
            socket_name = f'scrcpy_{scid:08x}'
            port = int(await adb('-s', SERIAL, 'forward', 'tcp:0', 'localabstract:' + socket_name))
            process = await asyncio.create_subprocess_exec(
                'adb', '-s', SERIAL, 'shell', 'CLASSPATH=/data/local/tmp/desk-scrcpy.jar',
                'app_process', '/', 'com.genymobile.scrcpy.Server', '3.3.4',
                f'scid={scid:08x}', 'tunnel_forward=true', 'audio=false', 'control=true',
                'send_device_meta=false', 'send_codec_meta=true', 'send_frame_meta=true',
                'video_codec=h264', 'video_codec_options=profile=1', 'max_size=1280',
                'video_bit_rate=1500000', 'max_fps=15', 'stay_awake=true',
                'clipboard_autosync=false', 'log_level=warn',
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            # ADB forward 可早于安卓端 socket 就绪；首字节是握手信号。
            for _ in range(80):
                try:
                    video, vw = await asyncio.open_connection('127.0.0.1', port)
                    await asyncio.wait_for(video.readexactly(1), 2)
                    writers.append(vw)
                    break
                except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                    if 'vw' in locals():
                        vw.close()
                    if process.returncode is not None:
                        raise RuntimeError('投屏进程未能启动')
                    await asyncio.sleep(0.25)
            else:
                raise RuntimeError('投屏连接超时')
            control, cw = await asyncio.open_connection('127.0.0.1', port)
            writers.append(cw)
            codec, width, height = struct.unpack('>III', await asyncio.wait_for(video.readexactly(12), 30))
            if codec != 0x68323634:
                raise RuntimeError('不支持的视频编码')
            await ws.send_json({'type': 'video', 'width': width, 'height': height})

            async def forward_video():
                while True:
                    header = await video.readexactly(12)
                    length = struct.unpack('>I', header[8:])[0]
                    if length > 8 * 1024 * 1024:
                        raise ValueError('Oversized video frame')
                    await asyncio.wait_for(ws.send_bytes(header + await video.readexactly(length)), 20)

            async def read_inputs():
                async for message in ws:
                    if not valid_session(request):
                        await ws.send_json({'type': 'error', 'message': '登录已过期，请刷新页面重新登录'})
                        return
                    if message.type == WSMsgType.TEXT:
                        try:
                            await handle_input(json.loads(message.data), cw)
                        except (ValueError, KeyError, TypeError, AttributeError):
                            await ws.send_json({'type': 'error', 'message': '操作参数不正确'})

            async def drain_control():
                while await control.read(65536):
                    pass

            async def process_output():
                # 只保留服务错误；不输出输入事件、剪贴板、认证信息。
                while line := await process.stdout.readline():
                    log.warning('scrcpy: %s', line.decode(errors='replace').strip()[:400])

            tasks = [asyncio.create_task(coro()) for coro in (forward_video, read_inputs, drain_control, process_output)]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            if not ws.closed:
                await ws.send_json({'type': 'error', 'message': '投屏连接已断开，请重新连接'})
        except Exception as exc:
            log.warning('Stream failed: %s', type(exc).__name__)
            if not ws.closed:
                await ws.send_json({'type': 'error', 'message': '投屏暂不可用，请稍后重新连接'})
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for writer in writers:
                writer.close()
            if process and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
            if port:
                with contextlib.suppress(Exception):
                    await adb('-s', SERIAL, 'forward', '--remove', f'tcp:{port}', timeout=5)
            await ws.close()
    return ws


async def index(request):
    return web.Response(text=(ROOT / 'index.html').read_text(), content_type='text/html')


app = web.Application(middlewares=[security], client_max_size=16384)
app.router.add_route('*', '/login', login)
app.router.add_post('/logout', logout)
app.router.add_get('/', index)
app.router.add_get('/preview', index)
async def panel_session(request):
    return web.Response(status=204)


app.router.add_get('/panel-session', panel_session)
app.router.add_get('/api/status', status)
app.router.add_post('/api/launch', launch)
app.router.add_get('/ws', stream)
app.router.add_get('/healthz', lambda _: web.json_response({'ok': True}))

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    web.run_app(app, host='0.0.0.0', port=8080, access_log=None)
