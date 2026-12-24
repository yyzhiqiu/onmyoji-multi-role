"""标题页识别：2026-11-25 客户端更新，适龄标志 8+ -> 16+。
跑在引擎容器内（测的是已部署的 module/role_vision.py 和 rotation_reference/qq-title.png）：

    docker exec -w /app/OnmyojiAutoScript onmyoji-oas-engine python tests/test_title_16plus.py

测试帧在 matchtest/shots/（只部署在服务器，不进仓库）：
- title-16plus.png：2026-11-25 12:33 实机标题页（16+ 标志，客户端 2.8.88）
- title-8plus.png：更新前的 qq-title.png（8+ 标志），回退路径用
- title-dialog.png：2026-11-25 09:35 客户端更新弹窗帧，不能误判成标题页
"""
import os
from pathlib import Path
import sys
import unittest

import cv2

OAS = os.environ.get("OAS_ROOT", str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, OAS)

from module.role_vision import kind


def load_shot(name):
    im = cv2.imread(f"{OAS}/matchtest/shots/{name}")
    assert im is not None, name
    return im


class TitleTests(unittest.TestCase):
    def test_new_16plus_title_recognized(self):
        # 2026-11-25 回归：更新后标题页必须认出来，否则调度死循环
        self.assertEqual(kind(load_shot("title-16plus.png")), "title")

    def test_old_8plus_title_still_recognized(self):
        # 回退：旧版标题（8+ 标志）仍要认出来
        self.assertEqual(kind(load_shot("title-8plus.png")), "title")

    def test_update_dialog_is_not_title(self):
        # 更新弹窗不能误判成标题页，否则会在弹窗上乱点
        self.assertNotEqual(kind(load_shot("title-dialog.png")), "title")


if __name__ == "__main__":
    unittest.main(verbosity=2)
