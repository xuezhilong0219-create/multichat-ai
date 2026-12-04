"""输入框上边界回归：消息区的最后一条不能把输入框里的草稿算进去。"""

import sys
import unittest

if sys.platform != "win32":
    # 这些用例要 ctypes.windll / ctypes.wintypes 和真实窗口，Linux 上连模块都导不进来。
    # 用模块级 SkipTest，让非 Windows 环境显示「跳过」而不是「导入失败」。
    # 所以这个判断必须排在那些导入前面——下面的 import 是故意写在它之后的。
    raise unittest.SkipTest("Windows-only desktop tests")
import importlib.util
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import numpy as np

from integrations.jev_windows.app import profiles

ROOT = Path(__file__).resolve().parents[1] / "integrations/jev_windows"
_app = ModuleType("app")
_app.profiles = profiles
_spec = importlib.util.spec_from_file_location("_windows_capture_area_under_test",
                                               ROOT / "app/capture.py")
with patch.dict(sys.modules, {"app": _app, "app.profiles": profiles}):
    capture = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(capture)


class WechatInputTopTests(unittest.TestCase):
    def setUp(self):
        # 面板底色 #fafafa；一条局部绿气泡；输入框从 y=450 起是整行白底。
        self.full = np.full((800, 900, 3), 250, dtype=np.uint8)
        self.full[300:340, 150:260] = (149, 236, 105)
        self.full[450:760, 100:800] = 255
        self.full[450:452, 100:800] = 205

    def test_whole_width_input_edge_wins_over_local_bubble(self):
        top = capture._wechat_input_top(self.full, 100, 800, 100, 760)
        self.assertEqual(top, 450)

    def test_no_whole_width_edge_falls_back(self):
        blank = np.full((800, 900, 3), 250, dtype=np.uint8)
        self.assertIsNone(capture._wechat_input_top(blank, 100, 800, 100, 760))


class MediaChangeTests(unittest.TestCase):
    def setUp(self):
        self.last = np.full((420, 800, 3), 250, dtype=np.uint8)

    def test_large_new_picture_is_media(self):
        current = self.last.copy()
        current[150:320, 250:480] = 40
        self.assertTrue(capture.looks_like_media(self.last, current))

    def test_small_cursor_or_noise_is_not_media(self):
        current = self.last.copy()
        current[150:170, 250:270] = 40
        self.assertFalse(capture.looks_like_media(self.last, current))

    def test_shape_change_is_not_media(self):
        self.assertFalse(capture.looks_like_media(self.last, np.zeros((300, 800, 3), np.uint8)))


class TTAreaTests(unittest.TestCase):
    def _frame(self):
        # 1600x900：左边主页、右边聊天面板、最右联系人栏；聊天面板里有单行输入框和工具条。
        full = np.full((900, 1600, 3), (35, 35, 35), dtype=np.uint8)
        full[:40] = (20, 22, 28)
        full[:40, 960:1360] = (20, 22, 28)
        full[40:, 960:1360] = (31, 33, 42)
        full[:, 1360:] = (23, 25, 31)
        full[760:810, 1000:1320] = (54, 56, 64)
        full[810:890, 1000:1320] = (54, 56, 64)
        return full

    def test_chat_panel_not_main_page_or_contacts(self):
        area = capture.chat_area_tt(self._frame())
        self.assertIsNotNone(area)
        x0, y_top, x1, y_in, bg, y_pane = area[:6]
        self.assertEqual((x0, x1), (960, 1360))
        self.assertEqual(y_pane, 40)
        self.assertEqual(y_in, 760)
        self.assertGreater(y_top, y_pane)
        self.assertTrue(np.array_equal(bg, np.array([31, 33, 42], dtype=np.uint8)))

    def test_no_chat_panel_returns_none(self):
        blank = np.full((900, 1600, 3), (35, 35, 35), dtype=np.uint8)
        self.assertIsNone(capture.chat_area_tt(blank))


if __name__ == "__main__":
    unittest.main()
