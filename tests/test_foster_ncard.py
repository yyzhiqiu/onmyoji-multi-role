"""寄养 N 卡识别桩测试：在引擎容器内跑，cwd=/app/OnmyojiAutoScript。
测的是已部署的 tasks/KekkaiUtilize/script_task.py 里的 foster_candidate_states()。

    docker exec -w /app/OnmyojiAutoScript onmyoji-oas-engine python tests/test_foster_ncard.py

用图：matchtest/shots/foster-ncard-lv1.png（2026-11-25 22:05 角色丙寄养失败现场帧，
从 config/rotation/diagnostics/r000000000000000000000001-KekkaiUtilize.png 拷来；
画面是角色乙结界的好友育成页，下方 7 张 N 卡为 3 张 1 级 + 4 张满级）。
旧阈值下 3 张 1 级卡全读成 unknown（OCR 0.62 < 0.70，第 3 张边框 0.489 < 0.50，
白像素 31 贴着 30 的线），65 秒等不到稳定识别就报“未能稳定识别 N 卡候选等级”；
放宽阈值（边框 0.45、白像素 20、OCR 0.60）后 3 张应读成 available。
"""
import os
from pathlib import Path
import sys, types, importlib.util, unittest
import cv2

OAS = os.environ.get("OAS_ROOT", str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, OAS)

# 只桩掉重依赖，保留真实 RuleImage / logger / exception / cv2。
def stub_mod(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m

class FakeGameUi:
    def __init__(self, *a, **k):
        pass

class FakeAssets:
    pass


class FakeReplace:
    pass

stub_mod("tasks", __path__=[])
stub_mod("tasks.GameUi", __path__=[])
stub_mod("tasks.GameUi.game_ui", GameUi=FakeGameUi)
stub_mod("tasks.KekkaiUtilize", __path__=[])
stub_mod("tasks.KekkaiUtilize.assets", KekkaiUtilizeAssets=FakeAssets)
class _ShikigamiClass:
    N = "N"


class _SelectFriendList:
    SAME_SERVER = "SAME_SERVER"


stub_mod("tasks.KekkaiUtilize.config",
         UtilizeRule=object, SelectFriendList=_SelectFriendList)
stub_mod("tasks.KekkaiUtilize.utils",
         CardClass=object, target_to_card_class=lambda *a, **k: None)
stub_mod("tasks.Component", __path__=[])
stub_mod("tasks.Component.ReplaceShikigami", __path__=[])
stub_mod("tasks.Component.ReplaceShikigami.replace_shikigami",
         ReplaceShikigami=FakeReplace)
stub_mod("tasks.GameUi.default_pages", friend_foster_list=object)
stub_mod("tasks.GameUi.page", page_main=object(), page_guild=object(),
         page_own_growth=object(), page_own_realm=object(),
         page_friend_realm=object(), page_friend_growth=object())
stub_mod("tasks.Utils", __path__=[])
stub_mod("tasks.Utils.config_enum", ShikigamiClass=_ShikigamiClass)

spec = importlib.util.spec_from_file_location(
    "kekkai_under_test", "/app/OnmyojiAutoScript/tasks/KekkaiUtilize/script_task.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
ScriptTask = mod.ScriptTask

# 真实的 C_SHIKIGAMI_LEFT_* 坐标（foster_candidate_states 用它定位 7 个槽位）：
# ReplaceShikigamiAssets 只依赖 module.atom.*，直接按文件路径加载，不走桩掉的包。
_assets_spec = importlib.util.spec_from_file_location(
    "replace_assets_real",
    "/app/OnmyojiAutoScript/tasks/Component/ReplaceShikigami/assets.py")
_assets_mod = importlib.util.module_from_spec(_assets_spec)
_assets_spec.loader.exec_module(_assets_mod)
_REAL_ASSETS = _assets_mod.ReplaceShikigamiAssets


class FakeDevice:
    def __init__(self, image=None):
        self.image = image


def make_task(image):
    obj = ScriptTask.__new__(ScriptTask)
    obj.device = FakeDevice(image)
    for slot in range(1, 8):
        setattr(obj, f"C_SHIKIGAMI_LEFT_{slot}",
                getattr(_REAL_ASSETS, f"C_SHIKIGAMI_LEFT_{slot}"))
    return obj


def load_shot(name):
    # 真机 device.image 是 RGB（adb.py 里 BGR2RGB），测试用图同样转 RGB。
    return cv2.cvtColor(cv2.imread(f"{OAS}/matchtest/shots/{name}"),
                        cv2.COLOR_BGR2RGB)


class FosterNCardTests(unittest.TestCase):
    def test_lv1_cards_read_as_available(self):
        obj = make_task(load_shot("foster-ncard-lv1.png"))
        states = obj.foster_candidate_states()
        self.assertEqual(states, {1: "available", 2: "available", 3: "available",
                                  4: "max", 5: "max", 6: "max", 7: "max"})

    def test_choose_prefers_first_available(self):
        states = {1: "available", 2: "available", 3: "available",
                  4: "max", 5: "max", 6: "max", 7: "max"}
        self.assertEqual(ScriptTask.choose_foster_candidate(7, states), 3)
        self.assertEqual(ScriptTask.choose_foster_candidate(1, states), 1)

    def test_all_max_still_reports_no_candidate(self):
        states = {i: "max" for i in range(1, 8)}
        self.assertIsNone(ScriptTask.choose_foster_candidate(7, states))


if __name__ == "__main__":
    unittest.main(verbosity=2)
