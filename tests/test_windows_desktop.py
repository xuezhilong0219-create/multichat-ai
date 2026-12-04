"""Desktop-native behaviour that must not depend on Qt: window placement, hotkey parsing,
config file durability, draft memory and single-instance locking."""

import sys
import unittest

if sys.platform != "win32":
    # 这些用例要 ctypes.windll / ctypes.wintypes 和真实窗口，Linux 上连模块都导不进来。
    # 用模块级 SkipTest，让非 Windows 环境显示「跳过」而不是「导入失败」。
    # 所以这个判断必须排在那些导入前面——下面的 import 是故意写在它之后的。
    raise unittest.SkipTest("Windows-only desktop tests")
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integrations.jev_windows.app import (configio, device, diagnostics, drafts, focus, hotkey,
                                            logbook, single, startup, verify, watch)


class FillVerifyTests(unittest.TestCase):
    """填入之后要能证明「真的进了输入框」。

    以前坐标一漂就是静默失败：界面说已填入，框里其实还是上一句旧草稿，
    用户一回车就把旧话发出去。这组用例钉住三件事：坐标折算不能算歪、
    像素差异要能区分「变了/没变」、截不到图时不许猜。
    """

    @staticmethod
    def _noise(h=40, w=200):
        return np.tile((np.arange(h).reshape(-1, 1) * 6) % 255, (1, w)).astype(np.int16)

    def test_band_is_scaled_from_frame_pixels_to_screen(self):
        # 帧 2560 宽、窗口 1707：缩放 0.667。消息区 x 120..1600 → 屏幕 82..1064
        narrow, wide = verify.plan((0, 0, 1707, 960), (120, 180, 1600, 760, None, 100, 2560, 1440),
                                   (700, 700))
        self.assertEqual(narrow[0], 82)
        self.assertEqual(narrow[2], 1064)
        self.assertEqual((narrow[1], narrow[3]), (700 - verify.BAND_HALF, 700 + verify.BAND_HALF))
        self.assertEqual(wide[1], 508)  # 消息区下缘 760 * 0.667 往下一点，就是输入区顶部
        self.assertLess(wide[1], 700)   # 大块必须盖住整段输入区，不能比窄带顶还低

    def test_no_frame_size_falls_back_to_screen_coordinates(self):
        # 老包/老子进程不带原帧宽高：按 1:1 算，绝不能拿 0 去除
        narrow, _ = verify.plan((100, 50, 900, 700), (110, 200, 850, 600), (400, 600))
        self.assertEqual(narrow[0], 212)  # 窗口左边 100 + 消息区左缘 110 + 内缩 2
        self.assertEqual(narrow[2], 900)  # 右缘超出窗口，夹回窗口右边而不是拍到桌面

    def test_a_narrow_panel_widens_instead_of_measuring_nothing(self):
        narrow, _ = verify.plan((0, 0, 1000, 800), (10, 100, 30, 500), (500, 700))
        self.assertGreaterEqual(narrow[2] - narrow[0], verify.MIN_SIDE)

    def test_changed_ratio_counts_only_pixels_beyond_tolerance(self):
        before = self._noise()
        after = before.copy()
        after[10:20, 50:100] = (after[10:20, 50:100] + 80) % 255
        self.assertAlmostEqual(verify.changed_ratio(before, after), 500 / 8000, places=3)
        # 只差 5 个灰度（压缩噪点）不算变化
        self.assertEqual(verify.changed_ratio(before, before + 5), 0.0)
        self.assertIsNone(verify.changed_ratio(None, after))

    def test_typing_counts_as_filled_and_a_still_frame_counts_as_unchanged(self):
        before = self._noise()
        after = before.copy()
        after[14:24, 20:120] = 255  # 一行字
        self.assertEqual(verify.judge([before, before], [after, after])["state"], "filled")
        self.assertEqual(verify.judge([before, before], [before, before])["state"], "unchanged")

    def test_blank_or_missing_capture_is_unknown_not_failure(self):
        dead = np.zeros((40, 200), dtype=np.int16)
        self.assertEqual(verify.judge([dead, dead], [dead, dead])["state"], "unknown")
        self.assertEqual(verify.judge([None, None], [None, None])["state"], "unknown")
        # 窄带没变但大块变了（多行草稿的末行）：仍算填进去了
        before, after = self._noise(), self._noise()
        after[5:15, 5:60] = 255
        self.assertEqual(verify.judge([before, before], [self._noise(), after])["state"], "filled")

    def test_one_screenshot_is_sliced_into_both_bands(self):
        # 单次截图 60ms：窄带和大块合成一次外接框，再各切一份，别拍四张
        narrow, wide = verify.plan((0, 0, 1707, 960), (120, 180, 1600, 760, None, 100, 2560, 1440),
                                   (700, 700))
        shot = verify.union([narrow, wide])
        self.assertEqual(shot, (narrow[0], wide[1], narrow[2], wide[3]))
        img = np.zeros((shot[3] - shot[1], shot[2] - shot[0]), dtype=np.int16)
        cut = verify.crop(img, narrow, shot)
        self.assertEqual(cut.shape, (narrow[3] - narrow[1], narrow[2] - narrow[0]))
        self.assertIsNone(verify.crop(img, (0, 0, 10, 10), shot))  # 框不在图里：宁可 None，不切错位
        self.assertIsNone(verify.crop(None, narrow, shot))

    def test_unconfirmed_is_its_own_error_class(self):
        # 必须能和「填不进去」区分：一个叫用户看一眼再发，一个是真失败
        self.assertTrue(issubclass(verify.Unconfirmed, RuntimeError))


class FocusPauseTests(unittest.TestCase):
    """专注时段的时间口径：到点必须自己回来，倒计时要说人话。"""

    def test_deadline_counts_minutes_and_zero_means_manual(self):
        self.assertEqual(focus.deadline(100.0, 30), 100.0 + 1800)
        self.assertIsNone(focus.deadline(100.0, 0))
        self.assertIsNone(focus.deadline(100.0, -5))
        self.assertIsNone(focus.deadline(100.0, "坏的"))  # 脏配置不该把暂停变成永久

    def test_remaining_rounds_up_so_it_never_says_resume_a_second_early(self):
        self.assertEqual(focus.remaining(0.0, 30.0), 30)
        self.assertEqual(focus.remaining(29.4, 30.0), 1)  # 还剩 0.6 秒 → 显示 1 秒
        self.assertEqual(focus.remaining(30.0, 30.0), 0)
        self.assertEqual(focus.remaining(99.0, 30.0), 0)  # 过期不出现负数
        self.assertIsNone(focus.remaining(0.0, None))     # 不定时暂停

    def test_expiry_only_for_a_timed_pause(self):
        self.assertFalse(focus.expired(0.0, None))
        self.assertFalse(focus.expired(0.0, 10.0))
        self.assertTrue(focus.expired(10.0, 10.0))

    def test_span_text_reads_like_a_person(self):
        self.assertEqual(focus.span_text(45), "45 秒")
        self.assertEqual(focus.span_text(1800), "30 分钟")
        self.assertEqual(focus.span_text(3600), "1 小时")
        self.assertEqual(focus.span_text(3900), "1 小时 5 分钟")

    def test_summary_and_button_do_not_confuse_manual_with_idle(self):
        # until=None 同时代表「没暂停」和「不定时暂停」，只能靠 paused 区分
        self.assertEqual(focus.button_text(False, 0.0, None), "暂停 30 分钟")
        self.assertEqual(focus.button_text(True, 0.0, None), "恢复分析")
        self.assertIn("手动恢复", focus.summary(0.0, None))
        self.assertIn("12 分钟", focus.button_text(True, 0.0, 12 * 60))


class ScreenNameTests(unittest.TestCase):
    """混合缩放时不能靠猜倍率决定「窗口在哪块屏」。"""

    def test_device_names_match_case_insensitively(self):
        names = ["\\\\.\\DISPLAY1", "\\\\.\\DISPLAY2"]
        self.assertEqual(device.index_by_name(names, "\\\\.\\display2"), 1)
        self.assertEqual(device.index_by_name(names, " \\\\.\\DISPLAY1 "), 0)

    def test_unknown_or_empty_names_fall_back_to_the_geometry_guess(self):
        names = ["\\\\.\\DISPLAY1"]
        self.assertIsNone(device.index_by_name(names, ""))
        self.assertIsNone(device.index_by_name(names, "\\\\.\\DISPLAY9"))
        self.assertIsNone(device.index_by_name([], "\\\\.\\DISPLAY1"))
        self.assertIsNone(device.index_by_name(None, "\\\\.\\DISPLAY1"))


class CaptureReviveTests(unittest.TestCase):
    """采集子进程停了以后要自己接回来：目标应用被关掉再打开是每天都会发生的事。"""

    def test_first_retry_is_quick_then_backs_off_and_caps(self):
        w = watch.Watch()
        self.assertEqual(w.arm(0.0), 3.0)
        self.assertFalse(w.due(2.9))
        self.assertTrue(w.due(3.0))
        self.assertEqual(w.failed(3.0)[1], 6.0)
        self.assertEqual(w.failed(9.0)[1], 12.0)
        for _ in range(10):
            w.failed(100.0)
        self.assertEqual(w.delay_for(w.tries), 60.0)  # 不会越退越离谱

    def test_it_keeps_waiting_instead_of_giving_up(self):
        # 用户可能一小时后才重新打开应用；那时候「已经放弃」才是真的坏体验
        w = watch.Watch()
        w.arm(0.0)
        for _ in range(50):
            w.failed(1000.0)
        self.assertTrue(w.armed)
        self.assertGreater(w.due_at, 1000.0)

    def test_a_reset_starts_from_the_fast_end_again(self):
        w = watch.Watch()
        w.arm(0.0)
        for _ in range(5):
            w.failed(100.0)
        w.reset()
        self.assertFalse(w.armed)
        self.assertEqual(w.arm(0.0), 3.0)

    def test_stopping_by_hand_never_comes_back(self):
        w = watch.Watch()
        w.arm(0.0)
        w.stop()
        self.assertFalse(w.armed)
        self.assertFalse(w.due(10_000.0))

    def test_only_the_first_few_failures_are_worth_the_chat_log(self):
        w = watch.Watch()
        w.arm(0.0)
        self.assertTrue(w.loud)
        for _ in range(watch.LOUD_TRIES):
            w.failed(100.0)
        self.assertFalse(w.loud)


class DeviceTests(unittest.TestCase):
    def test_no_screens_falls_back_to_requested_size(self):
        self.assertEqual(device.place([], (440, 820)), (440, 820, 440, 820))

    def test_visible_saved_rect_is_reused(self):
        areas = [(0, 0, 1920, 1080)]
        self.assertEqual(device.place(areas, (440, 820), saved=(100, 100, 440, 820)),
                         (100, 100, 440, 820))

    def test_saved_rect_on_a_monitor_that_no_longer_exists_is_dropped(self):
        # 用户在扩展屏上摆好窗口，第二天把扩展屏拔了：老位置必须作废，不能把窗口落在看不见的地方
        areas = [(0, 0, 1920, 1080)]
        x, y, w, h = device.place(areas, (440, 820), saved=(2200, 300, 440, 820))
        self.assertEqual((x, y), (1920 - 440 - device.MARGIN, device.TOP))
        self.assertEqual((w, h), (440, 820))

    def test_saved_rect_that_is_only_peeking_onto_screen_is_rejected(self):
        areas = [(0, 0, 1920, 1080)]
        # 只有 10% 露在屏幕里，等于用户根本看不见，按失效处理
        self.assertLess(device.overlap_ratio((1850, 300, 440, 820), areas), device.MIN_VISIBLE)
        x, _, _, _ = device.place(areas, (440, 820), saved=(1850, 300, 440, 820))
        self.assertEqual(x, 1920 - 440 - device.MARGIN)

    def test_anchor_puts_the_window_on_the_screen_the_chat_app_is_on(self):
        areas = [(0, 0, 1920, 1080), (1920, 0, 2560, 1440)]
        x, y, _, _ = device.place(areas, (440, 820), anchor=(2000, 100, 1800, 1200))
        self.assertGreaterEqual(x, 1920)  # 落在第二块屏
        self.assertEqual(y, device.TOP)
        self.assertEqual(x, 1920 + 2560 - 440 - device.MARGIN)

    def test_anchor_off_every_screen_still_picks_the_nearest_monitor(self):
        areas = [(0, 0, 1920, 1080), (1920, 0, 2560, 1440)]
        x, _, _, _ = device.place(areas, (440, 820), anchor=(5000, 200, 400, 300))
        self.assertGreaterEqual(x, 1920)

    def test_primary_index_is_honoured_without_saved_or_anchor(self):
        areas = [(0, 0, 1920, 1080), (1920, 0, 2560, 1440)]
        x, _, _, _ = device.place(areas, (440, 820), primary=1)
        self.assertGreaterEqual(x, 1920)

    def test_window_never_exceeds_the_screen_it_lands_on(self):
        areas = [(0, 0, 800, 600)]
        x, y, w, h = device.place(areas, (440, 820))
        self.assertLessEqual(w, 800)
        self.assertLessEqual(h, 600)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + w, 800)
        self.assertLessEqual(y + h, 600)

    def test_clamp_pushes_a_stray_rect_back_inside(self):
        areas = [(0, 0, 1920, 1080)]
        x, y, w, h = device.clamp((-200, -100, 440, 820), areas)
        self.assertEqual((x, y), (0, 0))
        self.assertEqual((w, h), (440, 820))

    def test_overlap_ratio_is_bounded(self):
        # 跨两块屏时算总覆盖；伸到屏幕外面时按比例缩水（这是判断「记住的位置还有没有用」的依据）
        areas = [(0, 0, 100, 100), (100, 0, 100, 100)]
        self.assertEqual(device.overlap_ratio((0, 0, 200, 100), areas), 1.0)
        self.assertEqual(device.overlap_ratio((0, 0, 200, 100), areas[:1]), 0.5)
        self.assertEqual(device.overlap_ratio((500, 500, 100, 100), areas), 0.0)


class HotkeyTests(unittest.TestCase):
    def test_default_parses(self):
        mods, vk = hotkey.parse(hotkey.DEFAULT)
        self.assertEqual(mods, hotkey.MOD_CONTROL | hotkey.MOD_ALT)
        self.assertEqual(vk, ord("G"))

    def test_case_and_spacing_are_forgiving(self):
        self.assertEqual(hotkey.normalize("ctrl + alt + g"), "Ctrl+Alt+G")
        self.assertEqual(hotkey.normalize("CTRL+ALT+F5"), "Ctrl+Alt+F5")

    def test_modifier_only_or_key_only_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "至少要带一个修饰键"):
            hotkey.parse("G")
        with self.assertRaisesRegex(ValueError, "热键不能为空"):
            hotkey.parse("   ")

    def test_two_main_keys_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "只能有一个主键"):
            hotkey.parse("Ctrl+Alt+G+H")

    def test_unknown_key_names_the_offending_part(self):
        with self.assertRaisesRegex(ValueError, "认不出"):
            hotkey.parse("Ctrl+Alt+Foo")

    def test_description_round_trips_through_parse(self):
        for spec in ("Ctrl+Alt+G", "Alt+Shift+F2", "Win+Shift+S"):
            with self.subTest(spec=spec):
                self.assertEqual(hotkey.normalize(spec), hotkey.describe(*hotkey.parse(spec)))

    def test_empty_spec_normalizes_to_empty_rather_than_raising(self):
        self.assertEqual(hotkey.normalize(""), "")

    def test_install_returns_none_when_the_platform_cannot_do_it(self):
        if sys.platform == "win32":
            self.skipTest("Windows 上 RegisterHotKey 可能真的注册成功")
        self.assertIsNone(hotkey.install(None, "Ctrl+Alt+G", lambda: None))


class ConfigIOTests(unittest.TestCase):
    def test_missing_file_returns_default_without_creating_anything(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            self.assertEqual(configio.read_json(path, {"a": 1}), {"a": 1})
            self.assertFalse(path.exists())

    def test_broken_file_returns_default_instead_of_raising(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"a": 1,,,', encoding="utf-8")
            self.assertEqual(configio.read_json(path), {})

    def test_non_object_json_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("[1, 2, 3]", encoding="utf-8")
            self.assertEqual(configio.read_json(path), {})

    def test_atomic_write_leaves_no_temp_file_behind(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "config.json"
            configio.atomic_write_json(path, {"hotkey": "Ctrl+Alt+G"})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"hotkey": "Ctrl+Alt+G"})
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["config.json"])

    def test_unicode_survives_the_round_trip_unreadable_by_humans_is_wrong(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            configio.atomic_write_json(path, {"relationship": "恋人"})
            self.assertIn("恋人", path.read_text(encoding="utf-8"))

    def test_broken_config_is_backed_up_before_anything_overwrites_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("{oops", encoding="utf-8")
            backup = configio.backup_broken(path)
            self.assertTrue(backup)
            self.assertTrue(Path(backup).exists())
            self.assertEqual(Path(backup).read_text(encoding="utf-8"), "{oops")

    def test_healthy_config_is_not_backed_up(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"a": 1}', encoding="utf-8")
            self.assertEqual(configio.backup_broken(path), "")

    def test_merge_keeps_untouched_keys_and_ignores_none(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            configio.atomic_write_json(path, {"a": 1, "b": 2})
            data = configio.merge(path, {"b": None, "c": 3})
            self.assertEqual(data, {"a": 1, "b": 2, "c": 3})


class DraftBookTests(unittest.TestCase):
    def test_remembers_and_recalls_per_conversation(self):
        book = drafts.DraftBook()
        book.remember("小王", "周末一起吃饭？")
        book.remember("小李", "收到")
        self.assertEqual(book.last("小王")[0], "周末一起吃饭？")
        self.assertEqual(book.last("小李")[0], "收到")
        self.assertIsNone(book.last("没填过"))

    def test_empty_text_forgets_the_entry(self):
        book = drafts.DraftBook()
        book.remember("小王", "你好")
        book.remember("小王", "   ")
        self.assertIsNone(book.last("小王"))
        self.assertNotIn("小王", book)

    def test_blank_conversation_key_is_ignored(self):
        book = drafts.DraftBook()
        book.remember("", "你好")
        self.assertEqual(len(book), 0)

    def test_oldest_entry_is_dropped_past_the_limit(self):
        book = drafts.DraftBook(limit=2)
        book.remember("a", "1", now=1.0)
        book.remember("b", "2", now=2.0)
        book.remember("c", "3", now=3.0)
        self.assertEqual(len(book), 2)
        self.assertIsNone(book.last("a"))
        self.assertEqual(book.last("c")[0], "3")

    def test_forget_only_removes_one_conversation(self):
        book = drafts.DraftBook()
        book.remember("a", "1")
        book.remember("b", "2")
        book.forget("a")
        self.assertIsNone(book.last("a"))
        self.assertEqual(book.last("b")[0], "2")


class SingleInstanceTests(unittest.TestCase):
    def test_second_acquire_reports_an_existing_instance(self):
        if sys.platform != "win32":
            self.skipTest("命名互斥体只在 Windows 上有意义")
        first = single.acquire()
        self.assertIsNotNone(first)
        self.addCleanup(single.release, first)
        self.assertIsNone(single.acquire())

    def test_release_lets_the_next_launch_in(self):
        if sys.platform != "win32":
            self.skipTest("命名互斥体只在 Windows 上有意义")
        first = single.acquire()
        single.release(first)
        again = single.acquire()
        self.assertIsNotNone(again)
        single.release(again)


class TargetRectTests(unittest.TestCase):
    """采集子进程给的是物理像素边界；Qt 的 move/resize 吃逻辑像素。这里锁住折算规则。"""

    def test_edges_are_folded_into_a_box(self):
        self.assertEqual(device.edges_to_rect((100, 200, 900, 800)), (100, 200, 800, 600))

    def test_degenerate_edges_are_rejected(self):
        self.assertIsNone(device.edges_to_rect((100, 200, 100, 800)))
        self.assertIsNone(device.edges_to_rect(None))
        self.assertIsNone(device.edges_to_rect((1, 2)))

    def test_unscaled_target_is_returned_as_is(self):
        areas = [(0, 0, 1920, 1080)]
        self.assertEqual(device.fit_target(areas, (100, 100, 900, 700)), (100, 100, 800, 600))

    def test_scaled_target_is_folded_back_inside_the_screen(self):
        # 2560x1440 物理、150% 缩放 → Qt 的逻辑屏只有 1707x912；
        # 不折算的话 3000 这一侧直接跑到屏幕外，用户看到的是"窗口飘了"。
        areas = [(0, 0, 1707, 912)]
        box = device.fit_target(areas, (1500, 300, 3000, 1500))
        self.assertEqual(box, (1000, 200, 1000, 800))
        self.assertIsNotNone(device.screen_of(areas, (box[0] + box[2] // 2, box[1] + box[3] // 2)))

    def test_unknown_screen_still_returns_the_best_overlap(self):
        areas = [(0, 0, 1000, 800)]
        box = device.fit_target(areas, (4000, 4000, 4200, 4100))
        self.assertIsNotNone(box)

    def test_no_screens_means_no_conversion(self):
        self.assertEqual(device.fit_target([], (100, 100, 900, 700)), (100, 100, 800, 600))


class DraftRecallTests(unittest.TestCase):
    """草稿只活在内存里；这里锁住"取回上次那句"和"多久以前"两件事。"""

    def test_last_returns_text_and_stamp(self):
        book = drafts.DraftBook()
        self.assertIsNone(book.last("小王"))
        book.remember("小王", "周六见", now=100.0)
        self.assertEqual(book.last("小王"), ("周六见", 100.0))

    def test_age_counts_seconds_since_the_fill(self):
        book = drafts.DraftBook()
        self.assertEqual(book.age("小王", now=500.0), -1.0)
        book.remember("小王", "周六见", now=100.0)
        self.assertEqual(book.age("小王", now=190.0), 90.0)

    def test_age_never_goes_negative_on_clock_skew(self):
        book = drafts.DraftBook()
        book.remember("小王", "周六见", now=100.0)
        self.assertEqual(book.age("小王", now=50.0), 0.0)


class StartupTests(unittest.TestCase):
    """开机自启只写 HKCU 的 Run 键；这里只验命令行拼得对，不碰注册表。"""

    def test_command_quotes_the_launcher_and_script(self):
        line = startup.command()
        self.assertTrue(line.startswith('"'))
        self.assertIn("main.py", line)
        self.assertIn("-B", line)

    def test_registered_is_a_string(self):
        self.assertIsInstance(startup.registered(), str)


class DiagnosticsTests(unittest.TestCase):
    """自检与诊断包：全部离线，不联网、不读真实配置目录。"""

    def test_local_checks_flag_missing_keys_first(self):
        rows = diagnostics.local_checks(draft_key="", strategy_key="",
                                        draft_model="", strategy_model="",
                                        target_app_name="微信", window_found=False,
                                        worker_running=False,
                                        ocr_ready=True, timeout=90)
        self.assertEqual(rows[0].level, diagnostics.BAD)
        self.assertIn("起草密钥", rows[0].title)
        self.assertEqual(diagnostics.summary(rows).level, diagnostics.BAD)

    def test_reused_key_is_reported_as_shared_gateway(self):
        rows = diagnostics.local_checks(draft_key="k", strategy_key="k",
                                        draft_provider_name="DeepSeek", draft_model="m1",
                                        strategy_model="m2", target_app_name="微信",
                                        window_found=True, worker_running=True,
                                        ocr_ready=True, timeout=90)
        self.assertTrue(any("共用" in row.detail for row in rows))
        self.assertEqual(diagnostics.summary(rows).level, diagnostics.OK)

    def test_probe_separates_missing_sdk_from_a_dead_endpoint(self):
        def boom(*_):
            raise ImportError("No module named 'openai'")
        row = diagnostics.model_probe("openai", "", "k", "m", lister=boom)
        self.assertEqual(row.level, diagnostics.BAD)
        self.assertIn("pip install openai", row.detail)

        def down(*_):
            raise RuntimeError("timed out")
        row = diagnostics.model_probe("openai", "", "k", "m", lister=down)
        self.assertIn("接口没通", row.title)
        self.assertIn("timed out", row.detail)

    def test_report_keeps_sections_and_drops_nothing_silently(self):
        rows = [diagnostics.Check(diagnostics.OK, "起草密钥已填写", "来源：DeepSeek")]
        text = diagnostics.report(header=("MultiChat AI · Windows v0.2.0-preview",), rows=rows,
                                  facts=(("目标应用", "微信"),), log_lines=["旧的一行"])
        self.assertIn("[自检]", text)
        self.assertIn("✓  起草密钥已填写：来源：DeepSeek", text)
        self.assertIn("[配置]", text)
        self.assertIn("目标应用：微信", text)
        self.assertIn("旧的一行", text)

    def test_report_without_rows_or_log_says_so(self):
        text = diagnostics.report()
        self.assertIn("还没跑过自检", text)
        self.assertIn("没有记录", text)

    def test_report_trims_the_log_and_caps_the_length(self):
        rows = [diagnostics.Check(diagnostics.OK, "都行", "")]
        text = diagnostics.report(rows=rows, log_lines=[f"row {i}" for i in range(200)])
        self.assertEqual(text.count("row "), diagnostics.REPORT_LOG_LINES)
        fat = diagnostics.report(rows=rows,
                                 log_lines=["x" * 400 for _ in range(diagnostics.REPORT_LOG_LINES)])
        self.assertLessEqual(len(fat), diagnostics.REPORT_MAX_CHARS)


class LogbookTests(unittest.TestCase):
    """日志必须能写、能读、能滚，且任何一种失败都不许抛出去。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = logbook._ROOT
        logbook._ROOT = Path(self._tmp.name)

    def tearDown(self):
        logbook._ROOT = self._saved
        self._tmp.cleanup()

    def test_write_then_read_back(self):
        logbook.write("分析失败", detail="Traceback: ValueError")
        rows = logbook.recent(5)
        self.assertEqual(len(rows), 2)
        self.assertIn("[error] 分析失败", rows[0])
        self.assertIn("ValueError", rows[1])

    def test_detail_is_flattened_to_a_single_line(self):
        logbook.write("坏了", detail="line one" + chr(10) + "line two")
        self.assertNotIn(chr(10), "".join(logbook.recent(5)))

    def test_missing_file_reads_as_empty(self):
        self.assertEqual(logbook.recent(5), [])

    def test_path_lands_under_data(self):
        self.assertEqual(logbook.path().name, "app.log")
        self.assertEqual(logbook.path().parent.name, "data")

    def test_keys_never_reach_the_log_file(self):
        # 网关报错常把请求头拼进异常消息；这个文件是用户要发出来的，不能带 Key
        secret = "sk-very-secret-value-123456"
        with patch.dict(os.environ, {"GOUTOU_LLM_API_KEY": secret}):
            logbook.write(f"分析失败: 401 Unauthorized key={secret}",
                          detail=f"Authorization: Bearer {secret}")
        text = "".join(logbook.recent(5))
        self.assertNotIn(secret, text)
        self.assertIn("[REDACTED]", text)
        self.assertIn("401 Unauthorized", text)  # 该留的现场信息还得留

    def test_short_values_are_not_treated_as_keys(self):
        # 用 3 个字符的值当 Key 去替换，会把正常中文和数字一起抹花
        with patch.dict(os.environ, {"GOUTOU_OCR_API_KEY": "abc"}):
            logbook.write("abc 是正常文字")
        self.assertIn("abc 是正常文字", "".join(logbook.recent(3)))


if __name__ == "__main__":
    unittest.main()
