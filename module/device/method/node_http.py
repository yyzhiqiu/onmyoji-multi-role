"""Fast loopback HTTP/1.1 screenshot & input driver for CloudPhoneNode (port 53517).

Connects over ADB port-forwarding (`tcp:0 -> tcp:53517`) to `DisplayPowerDaemon`'s
embedded HTTP/1.1 server on remote Android phones, providing:
  - ~280-400ms 1280x720 JPEG screenshots (via zero-cutout VirtualDisplay ImageReader)
  - ~220ms in-process MotionEvent tap & swipe injection targeted at the virtual display
  - Direct app launch on the virtual display (`POST /launch`)
"""
from __future__ import annotations

from functools import wraps
import re
from typing import Any

import cv2
import numpy as np
import requests
from adbutils.errors import AdbError

from module.base.decorator import cached_property, del_cached_property
from module.device.method.adb import Adb
from module.device.method.utils import (
    ImageTruncated,
    RETRY_TRIES,
    handle_adb_error,
    retry_sleep,
)
from module.exception import RequestHumanTakeover
from module.logger import logger

NODE_HTTP_REMOTE_PORT = 53517
NODE_HTTP_JPEG_QUALITY = 75
NODE_HTTP_TIMEOUT = 6.0

_DISPLAY_SECTION_RE = re.compile(
    r'^\s*(?:Display:\s*mDisplayId=|Display\s*#)(\d+)\b',
    re.MULTILINE,
)
_DISPLAY_FOCUS_PATTERNS = (
    re.compile(r'mCurrentFocus=Window\{[^}]*\s+([A-Za-z0-9_.]+)/([^\s}]+)'),
    re.compile(r'mFocusedApp=.*ActivityRecord\{[^}]*\s+([A-Za-z0-9_.]+)/([^\s}]+)'),
    re.compile(r'(?:topResumedActivity|mResumedActivity|ResumedActivity)[:=][^\n]*?\s+([A-Za-z0-9_.]+)/([^\s}]+)'),
)


def parse_display_focused_package(dumpsys_text: str, display_id: int) -> str:
    """Extract the focused/resumed package name for a specific Android display ID."""
    if not dumpsys_text or display_id < 0:
        return ''
    matches = list(_DISPLAY_SECTION_RE.finditer(dumpsys_text))
    if not matches:
        return ''
    target = str(int(display_id))
    for idx, match in enumerate(matches):
        if match.group(1) != target:
            continue
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(dumpsys_text)
        section = dumpsys_text[start:end]
        for pat in _DISPLAY_FOCUS_PATTERNS:
            found = pat.search(section)
            if found:
                return found.group(1).strip()
    return ''


def _retry_node_http(func):
    @wraps(func)
    def wrapper(self, *args, **kwargs):
        init = None
        for attempt in range(RETRY_TRIES):
            try:
                if callable(init):
                    retry_sleep(attempt)
                    init()
                return func(self, *args, **kwargs)
            except RequestHumanTakeover:
                break
            except ConnectionResetError as exc:
                logger.error(f'node_http connection reset: {exc}')

                def init():
                    self.node_http_reset()
                    self.adb_reconnect()
            except AdbError as exc:
                if handle_adb_error(exc):
                    def init():
                        self.node_http_reset()
                        self.adb_reconnect()
                else:
                    break
            except (requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout) as exc:
                logger.error(f'node_http request error: {exc}')

                def init():
                    self.node_http_reset()
            except ImageTruncated as exc:
                logger.error(f'node_http truncated frame: {exc}')

                def init():
                    pass
            except Exception as exc:
                logger.exception(exc)

                def init():
                    pass

        logger.critical(f'Retry {func.__name__}() failed')
        raise RequestHumanTakeover

    return wrapper


class NodeHttp(Adb):
    """CloudPhoneNode embedded HTTP/1.1 fast capture & input transport (127.0.0.1:53517)."""

    _node_http_port: int = 0
    _node_http_info_cache: dict[str, Any] | None = None

    @cached_property
    def node_http_session(self) -> requests.Session:
        session = requests.Session()
        session.trust_env = False
        self._node_http_port = self.adb_forward(f'tcp:{NODE_HTTP_REMOTE_PORT}')
        return session

    def node_http_reset(self) -> None:
        old = self.__dict__.get('node_http_session')
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        del_cached_property(self, 'node_http_session')
        self._node_http_port = 0
        self._node_http_info_cache = None

    def _node_http_base(self) -> str:
        _ = self.node_http_session
        return f'http://127.0.0.1:{self._node_http_port}'

    def node_http_info(self, *, refresh: bool = False) -> dict[str, Any]:
        if not refresh and isinstance(self._node_http_info_cache, dict):
            return dict(self._node_http_info_cache)
        resp = self.node_http_session.get(f'{self._node_http_base()}/info', timeout=NODE_HTTP_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            self._node_http_info_cache = dict(data)
            return data
        return {}

    def node_http_virtual_display_id(self, *, refresh: bool = False) -> int:
        try:
            info = self.node_http_info(refresh=refresh)
            vd_id = int(info.get('virtual_display_id') or 0)
            return vd_id if vd_id > 0 else 0
        except Exception:
            return 0

    @_retry_node_http
    def screenshot_node_http(self, *, quality: int = NODE_HTTP_JPEG_QUALITY, display: str = '') -> np.ndarray:
        params: dict[str, Any] = {'q': int(quality)}
        if display:
            params['display'] = display
        resp = self.node_http_session.get(
            f'{self._node_http_base()}/shot.jpg',
            params=params,
            timeout=NODE_HTTP_TIMEOUT,
        )
        if resp.status_code != 200:
            raise ImageTruncated(f'node_http /shot.jpg status={resp.status_code}: {resp.text[:160]}')
        raw = np.frombuffer(resp.content, np.uint8)
        if raw.size == 0:
            raise ImageTruncated('Empty JPEG response from node_http /shot.jpg')
        bgr = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if bgr is None:
            raise ImageTruncated('Failed to decode JPEG from node_http /shot.jpg')
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        if rgb is None:
            raise ImageTruncated('Failed to convert BGR to RGB from node_http /shot.jpg')
        return rgb

    @_retry_node_http
    def click_node_http(self, x: int, y: int, *, display: str = '') -> None:
        params: dict[str, Any] = {'x': int(x), 'y': int(y)}
        if display:
            params['display'] = display
        resp = self.node_http_session.post(
            f'{self._node_http_base()}/tap',
            params=params,
            timeout=NODE_HTTP_TIMEOUT,
        )
        if resp.status_code != 200:
            raise RuntimeError(f'node_http /tap failed status={resp.status_code}: {resp.text[:160]}')

    @_retry_node_http
    def swipe_node_http(self, p1, p2, duration: float = 0.25, *, display: str = '') -> None:
        dur_ms = max(20, min(10_000, int(round(float(duration) * 1000.0))))
        params: dict[str, Any] = {
            'x1': int(p1[0]),
            'y1': int(p1[1]),
            'x2': int(p2[0]),
            'y2': int(p2[1]),
            'dur': dur_ms,
        }
        if display:
            params['display'] = display
        resp = self.node_http_session.post(
            f'{self._node_http_base()}/swipe',
            params=params,
            timeout=max(NODE_HTTP_TIMEOUT, float(duration) + 4.0),
        )
        if resp.status_code != 200:
            raise RuntimeError(f'node_http /swipe failed status={resp.status_code}: {resp.text[:160]}')

    @_retry_node_http
    def long_click_node_http(self, x: int, y: int, duration: float = 0.8, *, display: str = '') -> None:
        self.swipe_node_http((x, y), (x, y), duration=duration, display=display)

    @_retry_node_http
    def key_node_http(self, code: int, *, display: str = '') -> None:
        params: dict[str, Any] = {'code': int(code)}
        if display:
            params['display'] = display
        resp = self.node_http_session.post(
            f'{self._node_http_base()}/key',
            params=params,
            timeout=NODE_HTTP_TIMEOUT,
        )
        if resp.status_code != 200:
            raise RuntimeError(f'node_http /key failed status={resp.status_code}: {resp.text[:160]}')

    @_retry_node_http
    def launch_app_node_http(
        self,
        package: str = 'com.netease.onmyoji',
        activity: str = '.tag0',
        *,
        display: str = '',
    ) -> str:
        params: dict[str, Any] = {'pkg': package, 'activity': activity}
        if display:
            params['display'] = display
        resp = self.node_http_session.post(
            f'{self._node_http_base()}/launch',
            params=params,
            timeout=max(NODE_HTTP_TIMEOUT, 10.0),
        )
        if resp.status_code != 200:
            raise RuntimeError(f'node_http /launch failed status={resp.status_code}: {resp.text[:160]}')
        return resp.text.strip()

    def app_current_node_http(self) -> str:
        """Return foreground package on the CloudPhoneNode virtual display (fallback to default display)."""
        vd_id = self.node_http_virtual_display_id()
        if vd_id <= 0:
            return self.app_current_adb()
        out = self.adb_shell(['dumpsys', 'window', 'displays'])
        pkg = parse_display_focused_package(out, vd_id)
        if pkg:
            return pkg
        # If the virtual display ID disappeared (e.g. daemon restarted), refresh once
        if f'mDisplayId={vd_id}' not in out:
            refreshed_id = self.node_http_virtual_display_id(refresh=True)
            if refreshed_id > 0 and refreshed_id != vd_id:
                vd_id = refreshed_id
                pkg = parse_display_focused_package(out, vd_id)
                if pkg:
                    return pkg
        out_act = self.adb_shell(['dumpsys', 'activity', 'activities'])
        return parse_display_focused_package(out_act, vd_id)

    def app_start_node_http(self, package_name: str | None = None) -> bool:
        """Launch target package onto the CloudPhoneNode virtual display when active."""
        pkg = (package_name or getattr(self, 'package', '') or 'com.netease.onmyoji').strip()
        try:
            self.adb_shell(['input keyevent 224; wm dismiss-keyguard'])
        except Exception:
            pass
        vd_id = self.node_http_virtual_display_id()
        if vd_id <= 0:
            return self.app_start_adb(package_name=pkg)
        self.launch_app_node_http(package=pkg)
        return True
