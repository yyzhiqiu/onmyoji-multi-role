"""Unit tests for OAS CloudPhoneNode HTTP/1.1 fast remote device driver (module/device/method/node_http.py)."""
from __future__ import annotations

import types
import unittest
from unittest.mock import MagicMock, patch

from tests._helpers import isolated_modules, load_module_from_path, repo_path


def _stub_mod(name: str, **attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


class TestNodeHttpDriver(unittest.TestCase):
    def _load_node_http(self):
        class _FakeAdb:
            def __init__(self):
                self.forwarded = []
                self.reconnected = 0
                self.shell_outputs = {}
                self.package = "com.netease.onmyoji"

            def adb_forward(self, remote):
                self.forwarded.append(remote)
                return 54321

            def adb_reconnect(self):
                self.reconnected += 1

            def adb_shell(self, cmd):
                return self.shell_outputs.get(tuple(cmd), "")

            def app_current_adb(self):
                return "com.fallback.main"

            def app_start_adb(self, package_name=None):
                return True

        class _FakeArray:
            def __init__(self, data, shape=None):
                self.data = data
                self.shape = shape if shape is not None else (len(data),)
                self.size = len(data)

            def __getitem__(self, item):
                return self.data[item]

        class _FakeNp:
            uint8 = int
            ndarray = _FakeArray

            @staticmethod
            def frombuffer(buf, dtype):
                return _FakeArray(bytes(buf))

        class _FakeCv2:
            IMREAD_COLOR = 1
            COLOR_BGR2RGB = 4

            @staticmethod
            def imdecode(buf, flag):
                if buf.size == 0 or buf.data[:2] != b"\xff\xd8":
                    return None
                return _FakeArray([[[10, 20, 30]]], shape=(2, 3, 3))

            @staticmethod
            def cvtColor(img, code):
                px = img.data[0][0]
                return _FakeArray([[[px[2], px[1], px[0]]]], shape=img.shape)

        class _FakeConnErr(Exception):
            pass

        class _FakeTimeout(Exception):
            pass

        class _FakeSession:
            instances = []

            def __init__(self):
                self.trust_env = True
                self.calls = []
                self.closed = False
                self.next_responses = []
                _FakeSession.instances.append(self)

            def get(self, url, **kw):
                self.calls.append(("GET", url, kw))
                item = self.next_responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

            def post(self, url, **kw):
                self.calls.append(("POST", url, kw))
                item = self.next_responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

            def close(self):
                self.closed = True

        requests_stub = _stub_mod(
            "requests",
            Session=_FakeSession,
            exceptions=types.SimpleNamespace(ConnectionError=_FakeConnErr, ReadTimeout=_FakeTimeout),
        )

        class _FakeAdbError(Exception):
            pass

        class _ImageTruncated(Exception):
            pass

        class _RequestHumanTakeover(Exception):
            pass

        class _CachedProp:
            def __init__(self, fn):
                self.fn = fn
                self.name = fn.__name__

            def __get__(self, obj, cls=None):
                if obj is None:
                    return self
                val = self.fn(obj)
                obj.__dict__[self.name] = val
                return val

        def _del_cached(obj, name):
            obj.__dict__.pop(name, None)

        stubs = {
            "numpy": _FakeNp,
            "cv2": _FakeCv2,
            "requests": requests_stub,
            "adbutils": _stub_mod("adbutils"),
            "adbutils.errors": _stub_mod("adbutils.errors", AdbError=_FakeAdbError),
            "module": _stub_mod("module", __path__=[str(repo_path("module"))]),
            "module.base": _stub_mod("module.base", __path__=[]),
            "module.base.decorator": _stub_mod(
                "module.base.decorator",
                cached_property=_CachedProp,
                del_cached_property=_del_cached,
            ),
            "module.device": _stub_mod("module.device", __path__=[]),
            "module.device.method": _stub_mod("module.device.method", __path__=[]),
            "module.device.method.adb": _stub_mod("module.device.method.adb", Adb=_FakeAdb),
            "module.device.method.utils": _stub_mod(
                "module.device.method.utils",
                ImageTruncated=_ImageTruncated,
                RETRY_TRIES=3,
                handle_adb_error=lambda e: True,
                retry_sleep=lambda n: None,
            ),
            "module.exception": _stub_mod("module.exception", RequestHumanTakeover=_RequestHumanTakeover),
            "module.logger": _stub_mod(
                "module.logger",
                logger=types.SimpleNamespace(
                    info=lambda *a, **k: None,
                    warning=lambda *a, **k: None,
                    error=lambda *a, **k: None,
                    critical=lambda *a, **k: None,
                    exception=lambda *a, **k: None,
                ),
            ),
        }
        return stubs, _FakeSession, _FakeConnErr

    def test_node_http_info_screenshot_tap_swipe_key_launch_and_retry(self):
        stubs, fake_session_cls, fake_conn_err = self._load_node_http()
        with isolated_modules(stubs, clear_prefixes=("node_http_test",)):
            mod = load_module_from_path("node_http_test", repo_path("module", "device", "method", "node_http.py"))
            drv = mod.NodeHttp()

            def _resp(status=200, content=b"ok", text="ok", json_data=None):
                r = MagicMock()
                r.status_code = status
                r.content = content
                r.text = text
                r.json.return_value = json_data if json_data is not None else {}
                r.raise_for_status.return_value = None
                return r

            sess = drv.node_http_session
            self.assertFalse(sess.trust_env)
            self.assertEqual(drv.forwarded, ["tcp:53517"])

            # /info -> caches virtual_display_id
            sess.next_responses = [_resp(json_data={"ok": True, "virtual_display_id": 6})]
            self.assertEqual(drv.node_http_virtual_display_id(), 6)
            # cached hit makes no extra HTTP request
            self.assertEqual(drv.node_http_virtual_display_id(), 6)
            self.assertEqual(len(sess.calls), 1)

            # /shot.jpg -> decodes JPEG and converts BGR [10,20,30] to RGB [30,20,10]
            sess.next_responses = [_resp(content=b"\xff\xd8\xff\xe0fakejpeg")]
            rgb = drv.screenshot_node_http()
            self.assertEqual(rgb.shape, (2, 3, 3))
            self.assertEqual(rgb[0][0], [30, 20, 10])
            self.assertEqual(sess.calls[-1][1], "http://127.0.0.1:54321/shot.jpg")
            self.assertEqual(sess.calls[-1][2]["params"], {"q": 75})

            # /tap, /swipe, /key, /launch
            sess.next_responses = [_resp(), _resp(), _resp(), _resp(text="ok display=6")]
            drv.click_node_http(640, 360)
            drv.swipe_node_http((100, 200), (500, 200), duration=0.35)
            drv.key_node_http(4)
            launch_txt = drv.launch_app_node_http()
            self.assertIn("display=6", launch_txt)
            self.assertEqual(sess.calls[-4][2]["params"], {"x": 640, "y": 360})
            self.assertEqual(sess.calls[-3][2]["params"], {"x1": 100, "y1": 200, "x2": 500, "y2": 200, "dur": 350})
            self.assertEqual(sess.calls[-2][2]["params"], {"code": 4})
            self.assertEqual(sess.calls[-1][2]["params"], {"pkg": "com.netease.onmyoji", "activity": ".tag0"})

            # ConnectionError triggers node_http_reset() and retries on a fresh forwarded session
            sess.next_responses = [fake_conn_err("broken pipe")]
            orig_init = fake_session_cls.__init__

            def _init_with_ok(self_sess):
                orig_init(self_sess)
                self_sess.next_responses = [_resp(content=b"\xff\xd8\xff\xe0ok")]

            with patch.object(fake_session_cls, "__init__", _init_with_ok):
                rgb2 = drv.screenshot_node_http()
            self.assertEqual(rgb2.shape, (2, 3, 3))
            self.assertTrue(sess.closed)
            self.assertEqual(len(drv.forwarded), 2)

    def test_config_device_and_screenshot_control_wiring(self):
        cfg_src = repo_path("tasks", "Script", "config_device.py").read_text(encoding="utf-8")
        self.assertIn("NODE_HTTP = 'node_http'", cfg_src)

        ss_src = repo_path("module", "device", "screenshot.py").read_text(encoding="utf-8")
        self.assertIn("from module.device.method.node_http import NodeHttp", ss_src)
        self.assertIn("'node_http': self.screenshot_node_http", ss_src)

        ctl_src = repo_path("module", "device", "control.py").read_text(encoding="utf-8")
        self.assertIn("from module.device.method.node_http import NodeHttp", ctl_src)
        self.assertIn("'node_http': self.click_node_http", ctl_src)
        self.assertIn("self.swipe_node_http", ctl_src)

        ac_src = repo_path("module", "device", "app_control.py").read_text(encoding="utf-8")
        self.assertIn("self.app_current_node_http()", ac_src)
        self.assertIn("self.app_start_node_http()", ac_src)

    def test_virtual_display_app_current_and_start(self):
        stubs, _, _ = self._load_node_http()
        with isolated_modules(stubs, clear_prefixes=("node_http_app_test",)):
            mod = load_module_from_path("node_http_app_test", repo_path("module", "device", "method", "node_http.py"))
            sample_displays = """
  Display: mDisplayId=0 stacks=7
    mCurrentFocus=Window{ef17b52 mode=0 rootTaskId=48 u0 com.exitgate.node/com.exitgate.node.MainActivity}
    mFocusedApp=ActivityRecord{878d4de u0 com.exitgate.node/.MainActivity t48}
  Display: mDisplayId=6 stacks=1
    mCurrentFocus=Window{33ba9f4 mode=0 rootTaskId=49 u0 com.netease.onmyoji/com.netease.onmyoji.Client}
    mFocusedApp=ActivityRecord{6c3206b u0 com.netease.onmyoji/.Client t49}
"""
            self.assertEqual(mod.parse_display_focused_package(sample_displays, 0), "com.exitgate.node")
            self.assertEqual(mod.parse_display_focused_package(sample_displays, 6), "com.netease.onmyoji")
            self.assertEqual(mod.parse_display_focused_package(sample_displays, 9), "")

            drv = mod.NodeHttp()
            r_info = MagicMock()
            r_info.status_code = 200
            r_info.json.return_value = {"ok": True, "virtual_display_id": 6}
            r_info.raise_for_status.return_value = None
            r_launch = MagicMock()
            r_launch.status_code = 200
            r_launch.text = "ok display=6"

            sess = drv.node_http_session
            sess.next_responses = [r_info, r_launch]
            drv.shell_outputs[("dumpsys", "window", "displays")] = sample_displays

            self.assertEqual(drv.app_current_node_http(), "com.netease.onmyoji")
            self.assertTrue(drv.app_start_node_http())
            self.assertEqual(sess.calls[-1][2]["params"], {"pkg": "com.netease.onmyoji", "activity": ".tag0"})


if __name__ == "__main__":
    unittest.main()
