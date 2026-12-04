"""Exercise Windows process/UI orchestration offline, with OS and Qt adapters mocked."""

import sys
import unittest

if sys.platform != "win32":
    # 这些用例要 ctypes.windll / ctypes.wintypes 和真实窗口，Linux 上连模块都导不进来。
    # 用模块级 SkipTest，让非 Windows 环境显示「跳过」而不是「导入失败」。
    # 所以这个判断必须排在那些导入前面——下面的 import 是故意写在它之后的。
    raise unittest.SkipTest("Windows-only desktop tests")
import ast
import importlib.util
import json
from pathlib import Path
import queue
import tempfile
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from integrations.jev_windows.app import (configio, focus, hotkey, jobobj, logbook, profiles, single,
                                          verify, watch)
from integrations.jev_windows.core import providers, transcript

ROOT = Path(__file__).resolve().parents[1] / "integrations/jev_windows"


def _load_capture_module():
    """按文件加载 capture.py，只给它一个够用的 app 模块（它只用 app.profiles）。

    这样既拿到了真的 LoopGuard / frame_digest，又不用把 jev_windows 插进 sys.path
    ——那个目录里也有一个叫 app 的包，插进去会影响同进程后面的导入。
    """
    stub = ModuleType("app")
    stub.profiles = profiles
    spec = importlib.util.spec_from_file_location("_windows_capture_under_test",
                                                  ROOT / "app/capture.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"app": stub}), patch("ctypes.windll", create=True):
        spec.loader.exec_module(module)
    return module
_app = ModuleType("app")
_app.profiles, _app.configio, _app.hotkey = profiles, configio, hotkey
_spec = importlib.util.spec_from_file_location("_windows_settings_under_test", ROOT / "app/settings.py")
settings = importlib.util.module_from_spec(_spec)
with patch.dict(sys.modules, {"core.providers": providers, "app": _app}):
    _spec.loader.exec_module(settings)


def load_main():
    app = ModuleType("app")
    app.profiles, app.settings, app.worker = profiles, Mock(), Mock()
    app.single, app.jobobj = single, jobobj
    app.logbook = logbook
    app.watch = watch
    app.focus = focus
    app.verify = verify  # 填入后核对：main 要用 verify.Unconfirmed 区分「没确认到」和真失败
    app.icon = SimpleNamespace(path=lambda: "", set_app_id=lambda: True)
    app.settings.target_app.return_value = "wechat"
    modules = {"app": app, "core": ModuleType("core"),
               "core.transcript": transcript}
    for name in ("app.capture", "app.fill", "app.overlay", "app.review", "app.version",
                 "core.windows_runtime", "core.experience"):
        modules[name] = Mock()
    spec = importlib.util.spec_from_file_location("_windows_capture_flow", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    module.ov, module.q, module.dbg, module.child = Mock(), queue.Queue(), None, None
    module.state.update(app="wechat", hwnd=100, chat="我是好人", area=(100, 100, 600, 500))
    module.ov.current_chat.return_value = "我是好人"
    module.settings.auto_analyze.return_value = False
    module.find_app_hwnd.return_value = 100
    return module


class LoopGuardTests(unittest.TestCase):
    """动图防抖的两个纯函数：指纹要稳、守卫要认得出「这一帧以前出现过」。"""

    @classmethod
    def setUpClass(cls):
        cls.capture = _load_capture_module()

    def test_digest_is_stable_for_identical_pixels_and_changes_with_content(self):
        import numpy as np

        frame = np.zeros((200, 300, 3), dtype=np.uint8)
        frame[20:40, 20:80] = 180
        again = frame.copy()
        moved = frame.copy()
        moved[20:40, 20:80] = 179  # 只差 1 个灰度：动图重绘不会这样，但真实变化必须能分辨
        self.assertEqual(self.capture.frame_digest(frame), self.capture.frame_digest(again))
        self.assertNotEqual(self.capture.frame_digest(frame), self.capture.frame_digest(moved))

    def test_a_looping_frame_is_recognised_as_seen(self):
        guard = self.capture.LoopGuard(keep=8, floor=6.0)
        self.assertTrue(guard.should_read("a", 0.0))   # 第一次见：读
        guard.mark_read(0.0)
        self.assertTrue(guard.should_read("b", 1.0))   # 新画面：读
        guard.mark_read(1.0)
        self.assertFalse(guard.should_read("a", 2.0))  # 动图绕回第一帧：跳过
        self.assertFalse(guard.should_read("b", 2.5))  # 还是循环里的帧：继续跳过
        self.assertEqual(guard.skipped, 2)

    def test_silence_has_a_floor_so_a_misread_sticker_cannot_blind_us(self):
        guard = self.capture.LoopGuard(keep=8, floor=6.0)
        guard.should_read("a", 0.0)
        guard.mark_read(0.0)
        self.assertFalse(guard.should_read("a", 5.9))
        self.assertTrue(guard.should_read("a", 6.0))   # 到兜底时限：强制再读一次
        guard.mark_read(6.0)
        self.assertEqual(guard.skipped, 0)             # 读过之后重新计数

    def test_the_ring_does_not_grow_without_bound(self):
        guard = self.capture.LoopGuard(keep=8, floor=600.0)
        for i in range(50):
            guard.should_read(str(i), float(i))
        self.assertLessEqual(len(guard.recent), 8)


class WindowsCaptureFlowTests(unittest.TestCase):
    def test_worker_capture_reports_rows_and_group_block(self):
        # Run the real worker loop; replace only Windows capture and image/OCR I/O.
        app = ModuleType("app")
        app.profiles, app.settings = profiles, Mock()
        frames = [object(), object()]
        class Frame:
            def __getitem__(self, key):
                return self
        cap = Mock()
        cap.alive.side_effect = lambda: bool(frames)
        def settled():
            frames.pop()
            return Frame()
        cap.settled.side_effect = settled
        capture = Mock(Capture=Mock(return_value=cap))
        capture.chat_area.return_value = (100, 100, 600, 500, None, 40)
        ocr = Mock()
        ocr.header_pixels.side_effect = [("single", "single"), ("group", "group")]
        ocr.read_chat_title.side_effect = ["我是好人", "测试群（12）"]
        ocr.strip_member_count.side_effect = lambda title: title

        class Local:
            def __init__(self, *args):
                self.last_boxes, self.last_ms, self.seen = [], 0, []

            def read(self, *args):
                return [("her", "周末见", 10)]

            def _seen(self, who, text):
                return any(row == (who, text) for row in self.seen)

            def new_lines(self, lines):
                fresh = [(w, t) for w, t, _ in lines if not self._seen(w, t)]
                self.seen.extend(fresh)
                return fresh

        ocr.Reader = Local
        modules = {"app": app, "app.capture": capture, "app.ocr": ocr,
                   "core.transcript": transcript,
                   "numpy": SimpleNamespace(array_equal=lambda a, b: a == b)}
        spec = importlib.util.spec_from_file_location("_windows_worker_test", ROOT / "app/worker.py")
        module = importlib.util.module_from_spec(spec)
        events = queue.Queue()
        enabled, debug = Mock(), Mock()
        enabled.is_set.return_value = True
        debug.is_set.return_value = False
        with patch.dict(sys.modules, modules), patch("ctypes.windll", create=True), patch("time.sleep"):
            spec.loader.exec_module(module)
            module.run(events, 100, enabled, debug, app="qq")
        events = list(events.queue)
        self.assertIn(("chat", "我是好人"), events)
        self.assertTrue(any(e[0] == "rescan" and e[2] == [("her", "周末见")] for e in events))
        self.assertTrue(any(e[0] == "blocked" for e in events))
        self.assertFalse(any(e[0] == "status" for e in events), events)

    def test_a_frame_that_fails_reports_a_readable_line_and_keeps_the_traceback(self):
        # 状态行是给用户看的。以前这里塞的是一行英文 traceback（File "D:\...\worker.py",
        # line 123），既看不懂，又把「等待对方的新消息」盖掉了。现在一句话给人看，
        # traceback 走第三位，父进程负责写进 data/app.log。
        app = ModuleType("app")
        app.profiles, app.settings = profiles, Mock()

        class Frame:
            def __getitem__(self, key):
                return self

        frames = [Frame()]
        cap = Mock()
        cap.alive.side_effect = lambda: bool(frames)
        cap.settled.side_effect = lambda: frames.pop() if frames else None
        capture = Mock(Capture=Mock(return_value=cap))
        capture.chat_area.return_value = (100, 100, 600, 500, None, 40)
        capture.unminimize = lambda hwnd: False
        capture.window_rect = lambda hwnd: (0, 0, 800, 600)
        ocr = Mock()
        ocr.header_pixels.return_value = ("h", "h")
        ocr.read_chat_title.return_value = "我是好人"

        class Broken:
            def __init__(self, *args):
                self.last_boxes, self.last_ms, self.seen = [], 0, []

            def read(self, *args):
                raise RuntimeError("OCR 崩了")

        ocr.Reader = Broken
        modules = {"app": app, "app.capture": capture, "app.ocr": ocr,
                   "core.transcript": transcript,
                   "numpy": SimpleNamespace(array_equal=lambda a, b: a == b)}
        spec = importlib.util.spec_from_file_location("_windows_worker_err", ROOT / "app/worker.py")
        module = importlib.util.module_from_spec(spec)
        events = queue.Queue()
        enabled, debug = Mock(), Mock()
        enabled.is_set.return_value = True
        debug.is_set.return_value = False
        with patch.dict(sys.modules, modules), patch("ctypes.windll", create=True), patch("time.sleep"):
            spec.loader.exec_module(module)
            module.run(events, 100, enabled, debug, app="wechat")
        statuses = [e for e in list(events.queue) if e[0] == "status"]
        self.assertTrue(statuses, list(events.queue))
        self.assertEqual(statuses[0][1], "这一帧没读出来，正在重试")
        # 一直读不出来时不能每帧刷一条：30 秒内只报一次，否则状态行会闪个不停
        self.assertEqual(len(statuses), 1)
        self.assertIn("Traceback", statuses[0][2])

    def test_an_animated_sticker_stops_being_ocrd_every_frame(self):
        """动图表情会让 settled() 永远停不稳，旧行为是「一秒一帧、一帧一次全量 OCR」。
        本地识图白烧 CPU；云端识图是每秒上传一张聊天区截图并按次计费。
        这里让采集交三帧：第一帧全新、第二帧与第一帧一模一样（动图回到同一像素）、
        第三帧画面变了但文字没变——只应 OCR 两次，并且只报一次新消息。"""
        import numpy as np

        # capture.py 用的是仓库内绝对导入（from app import profiles），直接 import 会把
        # jev_windows 塞进 sys.path、污染整个进程的 app 包；按文件加载并只喂它需要的 app 模块。
        real_capture = _load_capture_module()

        frame = np.zeros((600, 700, 3), dtype=np.uint8)
        frame[10:20, 10:60] = 200
        other = frame.copy()
        other[300:310, 400:460] = 255

        class FakeReader:
            # 计数与去重状态放类上：worker 每帧会 new 一个 Reader(app)，实例上看不到累计值
            calls, seen = 0, []

            def __init__(self, app=None):
                self.last_boxes, self.last_ms = [], 0

            def read(self, chat):
                FakeReader.calls += 1
                return [("her", "在吗", 10)]

            def _seen(self, who, text):
                return any(row == (who, text) for row in FakeReader.seen)

            def new_lines(self, lines):
                new = [(w, t) for w, t, _ in lines if not self._seen(w, t)]
                FakeReader.seen.extend(new)
                return new

        reader = FakeReader()
        frames = [other, frame, frame]  # pop() 顺序：frame、frame、other

        cap = Mock()
        cap.alive.side_effect = lambda: bool(frames)
        cap.settled.side_effect = lambda: frames.pop() if frames else None
        capture_mod = ModuleType("app.capture")
        capture_mod.Capture = Mock(return_value=cap)
        capture_mod.LoopGuard = real_capture.LoopGuard
        capture_mod.frame_digest = real_capture.frame_digest
        capture_mod.chat_area = lambda full, app=None: (0, 0, 700, 600, None, 40)
        capture_mod.looks_like_media = lambda a, b: False
        capture_mod.unminimize = lambda hwnd: False
        capture_mod.window_rect = lambda hwnd: (0, 0, 1000, 800)

        app = ModuleType("app")
        app.profiles, app.settings = profiles, Mock()
        ocr = ModuleType("app.ocr")
        ocr.Reader = FakeReader
        ocr.header_pixels = lambda *a, **k: ("h", "h")
        ocr.read_chat_title = lambda *a, **k: "我是好人"
        ocr.strip_member_count = lambda t: t

        modules = {"app": app, "app.capture": capture_mod, "app.ocr": ocr,
                   "core.transcript": transcript}
        spec = importlib.util.spec_from_file_location("_windows_worker_anim", ROOT / "app/worker.py")
        module = importlib.util.module_from_spec(spec)
        events = queue.Queue()
        enabled, debug = Mock(), Mock()
        enabled.is_set.return_value = True
        debug.is_set.return_value = False
        with patch.dict(sys.modules, modules), patch("ctypes.windll", create=True), patch("time.sleep"):
            spec.loader.exec_module(module)
            module.run(events, 100, enabled, debug, app="wechat")
        got = list(events.queue)
        self.assertEqual(FakeReader.calls, 2, got)  # 第二帧同一像素：跳过 OCR
        # 只应上报一次对话内容（首帧是 rescan 全量），跳过的帧不许再报「对方发来图片」
        self.assertEqual(sum(1 for e in got if e[0] in ("lines", "rescan")), 1, got)
        self.assertEqual(sum(1 for e in got if e[0] == "media"), 0, got)

    def test_actual_accumulate_method_updates_reviewed_revision(self):
        # The dialog method itself does not need Qt to combine text and revisions.
        tree = ast.parse((ROOT / "app/review.py").read_text(encoding="utf-8"))
        dialog = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ReviewDialog")
        method = next(n for n in dialog.body if isinstance(n, ast.FunctionDef) and n.name == "_accumulate")
        namespace = {name: getattr(transcript, name) for name in (
            "parse_review_rows", "format_review_rows", "merge_transcript", "merge_reviewed_transcript")}
        exec(compile(ast.Module(body=[method], type_ignores=[]), "review.py", "exec"), namespace)
        source = [("her", "周末见", None)]
        editor = Mock()
        editor.toPlainText.return_value = "我：周末见吧"
        review = SimpleNamespace(_history_of=lambda: source + [("her", "下午两点", None)],
                                 _revision_of=lambda: 3, reviewed_revision=1,
                                 _source_rows=source, editor=editor, _feedback=Mock())
        namespace["_accumulate"](review)
        self.assertEqual(review.reviewed_revision, 3)
        editor.setPlainText.assert_called_once_with("我：周末见吧\n对方：下午两点")

    def test_rescan_retains_latest_message_when_history_is_full(self):
        main = load_main()
        old = [("me", chr(0x4e00 + i) * 20, None) for i in range(60)]
        main.chat_of("我是好人")["history"].extend(old)
        fresh = ("her", "周六下午三点见", None)
        main.q.put(("rescan", "我是好人", [old[-1], fresh], (100, 100, 600, 500)))
        main.drain()
        self.assertEqual(list(main.chat_of("我是好人")["history"]), old[1:] + [fresh])

    def test_empty_wechat_session_opens_paste_fallback_instead_of_dead_end(self):
        main = load_main()
        main.state["app"] = "wechat"
        main.ov.current_chat.return_value = "我是好人"
        with patch.object(main, "start_analyze") as start:
            main.manual_analyze()
        start.assert_called_once_with("我是好人", [], interactive=True, browsing=False)
        main.ov.set_session_mode.assert_called_once_with("empty", "我是好人", "微信")

    def test_a_record_you_are_browsing_can_still_be_analyzed(self):
        # 用户翻回来看另一段记录（或目标应用已经关了、只剩认过的记录）：旧代码在这里直接
        # 「请先打开并读取要分析的会话」，把人堵死。现在照常分析，只是填不进去。
        main = load_main()
        main.state["chat"] = "当前会话"
        main.ov.current_chat.return_value = "翻回来的会话"
        main.chat_of("翻回来的会话")["history"].extend([("her", "在吗", None)])
        with patch.object(main, "start_analyze") as start:
            main.manual_analyze()
        start.assert_called_once_with("翻回来的会话", [("her", "在吗", None)],
                                      interactive=True, browsing=True)

    def test_a_browsed_record_with_nothing_in_it_opens_the_paste_dialog_not_a_wall(self):
        main = load_main()
        main.state["chat"] = "当前会话"
        main.ov.current_chat.return_value = "翻回来的会话"
        with patch.object(main, "start_analyze") as start:
            main.manual_analyze()
        start.assert_called_once_with("翻回来的会话", [], interactive=True, browsing=True)
        main.ov.set_session_mode.assert_called_once_with("empty", "翻回来的会话", "微信")

    def test_analyzing_a_browsed_record_survives_the_live_session_guard(self):
        main = load_main()
        main.state["chat"] = "当前会话"

        class Dialog:
            reviewed_revision = 0
            messages = [("her", "在吗", None)]

            def __init__(self, *args, **kwargs):
                self.browsing = kwargs.get("browsing")

            def exec(self):
                return True

        main.ReviewDialog = Dialog
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("翻回来的会话", [("her", "在吗", None)], browsing=True)
        thread.assert_called_once()  # 没有被「会话内容已变化」挡掉
        main.ov.set_status.assert_not_called()

    def test_filling_a_browsed_result_is_refused_on_purpose_and_copied(self):
        main = load_main()
        main.state["chat"] = "当前会话"
        main.ov.current_chat.return_value = "翻回来的会话"
        with self.assertRaises(verify.NotLive) as ctx:
            main.fill_reply("在的")
        self.assertEqual(ctx.exception.chat, "翻回来的会话")
        main.fill.assert_not_called()  # 一次坐标点击都不该发出去

    def test_rescan_now_uses_worker_event_without_resetting_capture(self):
        main = load_main()
        main.child = Mock()
        main.state["worker_rescan"] = Mock()
        main.capture_on = Mock()
        main.capture_on.is_set.return_value = True
        main.rescan_now()
        main.state["worker_rescan"].set.assert_called_once_with()
        main.ov.set_status.assert_called_once()

    def test_clear_chat_history_drops_only_one_runtime_chat(self):
        main = load_main()
        main.state["chat"] = ""
        main.chats[("wechat", "甲")] = {"history": [("her", "早")], "result": None, "rev": 0}
        main.chats[("wechat", "乙")] = {"history": [("her", "晚")], "result": None, "rev": 0}
        main.clear_chat_history("甲")
        self.assertNotIn(("wechat", "甲"), main.chats)
        self.assertIn(("wechat", "乙"), main.chats)
        main.ov.clear_chat.assert_called_once_with("甲")

    def test_group_block_revokes_fill_and_rejects_late_result(self):
        main = load_main()
        main.state["app"] = "qq"
        epoch = main.state["epoch"]
        main.q.put(("blocked", "当前是群聊，仅保留单聊"))
        main.drain()
        with self.assertRaises(RuntimeError):
            main.fill_reply("给之前好友的草稿")
        main.fill.assert_not_called()
        main.results.put(("ok", {"candidates": ["旧草稿"]}, "我是好人", 0, epoch))
        main.tick()
        main.ov.show.assert_not_called()

    def test_resume_keeps_current_rows_without_overlap_at_capacity(self):
        main = load_main()
        old = [("me", chr(0x4e00 + i) * 20) for i in range(60)]
        main.chat_of("我是好人")["history"].extend(old)
        fresh = ("her", "现在改到明天见面")
        main.q.put(("rescan", "我是好人", [fresh], (100,100,600,500), "newer"))
        main.drain()
        self.assertEqual(list(main.chat_of("我是好人")["history"]), old[1:] + [fresh])

    def test_same_title_history_and_results_are_scoped_by_app(self):
        main = load_main()
        wechat = main.chat_of("我是好人")
        wechat["history"].append(("me", "微信内容"))
        wechat["result"] = {"candidates": ["微信草稿"]}
        main.settings.target_app.return_value = "qq"
        main.on_settings_saved()
        main.q.put(("rescan", "我是好人", [("her", "QQ内容")], (100,100,600,500)))
        main.drain()
        qq = main.chat_of("我是好人")
        self.assertEqual(list(qq["history"]), [("her", "QQ内容")])
        self.assertIsNone(qq["result"])
        self.assertEqual(list(main.chat_of("我是好人", "wechat")["history"]), [("me", "微信内容")])
        main.ov.reset_chat_state.assert_called_once()

    def test_old_app_result_cannot_overwrite_same_title_new_app(self):
        main = load_main()
        epoch = main.state["epoch"]
        main.settings.target_app.return_value = "qq"
        main.on_settings_saved()
        main.state["chat"] = "我是好人"
        main.results.put(("ok", {"candidates": ["微信旧草稿"]}, "我是好人", 0, epoch))
        main.tick()
        main.ov.show.assert_not_called()

    def test_accumulated_review_can_confirm_latest_revision(self):
        main = load_main()
        main.chat_of("我是好人")["history"].append(("her", "周末见", None))
        class Dialog:
            def __init__(self, title, messages, parent, history_of, revision_of, **kwargs):
                self.revision_of = revision_of
                self.reviewed_revision = revision_of()
                self.messages = messages
            def exec(self):
                main.q.put(("rescan", "我是好人", [("her", "周末见", None),
                            ("her", "下午两点", None)], (100,100,600,500)))
                main.drain()
                self.messages = list(main.chat_of("我是好人")["history"])
                self.reviewed_revision = self.revision_of()
                return True
        main.ReviewDialog = Dialog
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "周末见", None)])
        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs["args"][0][-1][1], "下午两点")

    def test_unaccumulated_capture_change_still_requires_review(self):
        main = load_main()
        class Dialog:
            reviewed_revision = 0
            messages = [("her", "周末见")]
            def __init__(self, *args, **kwargs):
                pass
            def exec(self):
                main.chat_of("我是好人")["rev"] += 1
                return True
        main.ReviewDialog = Dialog
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "周末见")])
        thread.assert_not_called()

    def test_debug_can_be_disabled_before_any_capture_worker(self):
        main = load_main()
        main.set_debug(False)
        main.on_debug_closed()
        main.settings.save.assert_called_once_with(debug_view_on=False)

    def test_reply_count_and_chars_round_trip_and_clamp(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text("{}", encoding="utf-8")
            with patch.object(settings, "_CONFIG", str(config)):
                self.assertEqual(settings.reply_count(), 3)   # 没配置时的默认
                self.assertEqual(settings.reply_chars(), 100)
                settings.save(reply_count_n=2, reply_chars_n=40)
                self.assertEqual(settings.reply_count(), 2)
                self.assertEqual(settings.reply_chars(), 40)
                # 单项保存（比如只拨一个开关）不能把这两项写回默认值
                settings.save(debug_view_on=False)
                self.assertEqual(settings.reply_count(), 2)
                self.assertEqual(settings.reply_chars(), 40)
                settings.save(reply_count_n=9, reply_chars_n=1)  # 越界一律夹回去
                self.assertEqual(settings.reply_count(), 3)
                self.assertEqual(settings.reply_chars(), 20)

    def test_background_notice_is_on_by_default_and_survives_other_saves(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text("{}", encoding="utf-8")
            with patch.object(settings, "_CONFIG", str(config)):
                self.assertTrue(settings.notify_ready())  # 默认提醒，但只在窗口不在眼前时
                settings.save(notify_ready_on=False)
                self.assertFalse(settings.notify_ready())
                settings.save(reply_count_n=2)  # 改别的设置不能把提醒悄悄打开
                self.assertFalse(settings.notify_ready())

    def test_per_app_profiles_preserve_legacy_wechat_only(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps({"target_app": "wechat", "profiles": {
                "我是好人": {"stage": "了解中", "goal": "自然接话", "background": "微信背景"}}}), encoding="utf-8")
            with patch.object(settings, "_CONFIG", str(config)):
                self.assertEqual(settings.profile_of("我是好人")["background"], "微信背景")
                settings.save(target_app_text="tt")
                self.assertEqual(settings.target_app(), "tt")
                self.assertEqual(settings.profile_of("我是好人")["background"], "")
                settings.save_profile("我是好人", "初识", "自然接话", "TT背景")
                settings.save(debug_view_on=False)
                self.assertEqual(settings.profile_of("我是好人")["background"], "TT背景")
                settings.save(target_app_text="qq")
                self.assertEqual(settings.profile_of("我是好人")["background"], "")
                settings.save_profile("我是好人", "初识", "自然接话", "QQ背景")
                settings.save(debug_view_on=False)
                self.assertEqual(settings.profile_of("我是好人")["background"], "QQ背景")
                settings.save(target_app_text="wechat")
                self.assertEqual(settings.profile_of("我是好人")["background"], "微信背景")


class MissingConfigTests(unittest.TestCase):
    """缺配置时不能只留一句话：要指到设置页的那一栏，而且别给一个点了也没用的重试按钮。"""

    def _missing(self, main):
        main.ReviewDialog = Mock()
        main.ReviewDialog.return_value.exec.return_value = True
        main.ReviewDialog.return_value.reviewed_revision = 0
        main.ReviewDialog.return_value.messages = [("her", "在吗", None)]

    def test_no_strategy_key_points_at_the_model_tab(self):
        main = load_main()
        main.settings.has_strategy_key.return_value = False
        main.settings.has_llm_key.return_value = True
        self._missing(main)
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "在吗", None)])
        thread.assert_not_called()  # 缺密钥时不该起线程白跑一趟
        main.ov.show_setup_needed.assert_called_once_with(2)
        main.ov.open_settings.assert_called_once_with(2)  # 用户主动点的分析：直接跳过去
        self.assertIn("策略", main.ov.set_status.call_args[0][0])

    def test_no_draft_key_names_the_source_that_is_missing_it(self):
        main = load_main()
        main.settings.has_strategy_key.return_value = True
        main.settings.has_llm_key.return_value = False
        main.settings.draft_provider_name.return_value = "Moonshot"
        self._missing(main)
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "在吗", None)])
        thread.assert_not_called()
        text = main.ov.set_status.call_args[0][0]
        self.assertIn("Moonshot", text)
        main.ov.show_setup_needed.assert_called_once_with(2)

    def test_automatic_analysis_does_not_yank_the_settings_page_open(self):
        # 自动模式缺配置：只在状态行说清楚，别一轮一轮地把设置页顶到用户脸上
        main = load_main()
        main.settings.has_strategy_key.return_value = False
        self._missing(main)
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "在吗", None)], interactive=False)
        thread.assert_not_called()
        main.ov.open_settings.assert_not_called()
        main.ov.show_setup_needed.assert_called_once_with(2)

    def test_automatic_analysis_that_cannot_start_clears_the_progress_bar(self):
        # 自动模式下 drain 已经先摆出「正在确认完整内容」的进度条了。这一轮没跑起来，
        # 就得把进度条收掉，否则它一直转、状态行每秒被「正在整理回复… Ns」盖住，
        # 用户根本看不到刚写下的那句「还没配密钥」。
        main = load_main()
        main.settings.has_strategy_key.return_value = False
        self._missing(main)
        main.ov.set_busy.reset_mock()
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "在吗", None)], interactive=False)
        thread.assert_not_called()
        self.assertEqual(main.ov.set_busy.call_args_list, [call(False)])
        self.assertIsNone(main.state["pending"])  # debounce 里那条也别留着再补跑一次

    def test_automatic_analysis_in_the_focus_block_clears_the_progress_bar(self):
        main = load_main()
        main.state["paused"] = True
        main.state["pause_until"] = None  # 手动暂停：不到点，自己不会恢复
        self._missing(main)
        main.ov.set_busy.reset_mock()
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("我是好人", [("her", "在吗", None)], interactive=False)
        thread.assert_not_called()
        main.ov.set_busy.assert_called_once_with(False)

    def test_automatic_analysis_of_a_switched_session_clears_the_progress_bar(self):
        main = load_main()
        self._missing(main)
        main.ov.set_busy.reset_mock()
        with patch.object(main.threading, "Thread") as thread:
            main.start_analyze("另一个人", [("her", "在吗", None)], interactive=False)
        thread.assert_not_called()
        main.ov.set_busy.assert_called_once_with(False)


class LegacyConfigPurgeTests(unittest.TestCase):
    """删掉的功能留下的配置键要在启动时清掉：留在 config.json 里，用户会以为还能调。"""

    def _purge(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with patch.object(settings, "_CONFIG", str(path)):
                settings.purge_legacy()
            return json.loads(path.read_text(encoding="utf-8"))

    def test_keys_from_deleted_features_are_removed(self):
        # ocr_provider/ocr_model 属于已删的云端识图，check_update 属于已删的检查更新
        left = self._purge({"relationship": "friends", "context": 10,
                            "ocr_provider": "local", "ocr_model": "openrouter/free",
                            "check_update": True})
        self.assertEqual(left, {"relationship": "friends", "context": 10})

    def test_every_legacy_key_is_actually_listed(self):
        # 加一个旧键忘了写进 _LEGACY_CONFIG_KEYS，上面那条测试也照样过——这里正面钉住清单
        left = self._purge({key: "x" for key in settings._LEGACY_CONFIG_KEYS})
        self.assertEqual(left, {})

    def test_a_clean_config_is_not_rewritten(self):
        # 没有旧键就别碰文件：每次启动都重写一遍，mtime 变了，用户会以为程序在偷改配置
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"relationship": "friends"}), encoding="utf-8")
            before = path.stat().st_mtime_ns
            with patch.object(settings, "_CONFIG", str(path)):
                settings.purge_legacy()
            self.assertEqual(path.stat().st_mtime_ns, before)


class CaptureReviveWiringTests(unittest.TestCase):
    """采集断了之后的自愈接线：只在用户本来就在采集的时候才自己接回来。"""

    def test_a_dead_worker_schedules_a_retry_when_capture_was_wanted(self):
        main = load_main()
        main.log_error = Mock()
        main.state["want_capture"] = True
        main.q.put(("dead", "采集停了（微信关了？）"))
        main.drain()
        self.assertTrue(main.revive.armed)
        self.assertIn("自动", main.ov.set_status.call_args.args[0])

    def test_a_user_paused_capture_does_not_come_back_on_its_own(self):
        main = load_main()
        main.log_error = Mock()
        main.state["want_capture"] = False
        main.q.put(("dead", "采集停了"))
        main.drain()
        self.assertFalse(main.revive.armed)

    def test_reconnect_spawns_a_fresh_worker_once_the_window_is_back(self):
        main = load_main()
        main.find_app_hwnd.return_value = 4321
        main.spawn_worker = Mock(return_value=Mock())
        main.revive.arm(0.0)
        main.revive_once()
        main.spawn_worker.assert_called_once_with(True)
        self.assertEqual(main.state["hwnd"], 4321)
        self.assertFalse(main.revive.armed)  # 接上了就回到最快那一档
        main.ov.set_capture.assert_called_with(True)

    def test_a_missing_window_keeps_the_retry_alive_instead_of_giving_up(self):
        main = load_main()
        main.find_app_hwnd.side_effect = RuntimeError("没有窗口")
        main.revive.arm(0.0)
        main.revive_once()
        self.assertTrue(main.revive.armed)
        self.assertEqual(main.revive.tries, 2)

    def test_reading_a_session_again_resets_the_backoff(self):
        main = load_main()
        main.log_error = Mock()
        main.revive.arm(0.0)
        main.q.put(("chat", "另一个会话"))
        main.drain()
        self.assertFalse(main.revive.armed)


class FocusPauseTests(unittest.TestCase):
    """专注时段：暂停到底停了什么、到点怎么接回来。"""

    def test_pause_stops_capture_and_schedules_the_deadline(self):
        main = load_main()
        main.capture_on = Mock()
        main.capture_on.is_set.return_value = True
        main.child = Mock()
        main.pause_for(30)
        self.assertTrue(main.state["paused"])
        self.assertTrue(main.state["resume_capture"])  # 记住了「暂停前是在采集的」
        main.capture_on.clear.assert_called_once()
        paused, until = main.ov.set_pause.call_args[0][:2]
        self.assertTrue(paused)
        self.assertAlmostEqual(until - time.time(), 1800, delta=5)
        self.assertIn("已暂停分析", main.ov.set_status.call_args[0][0])

    def test_pause_without_minutes_means_until_i_say_so(self):
        main = load_main()
        main.capture_on = Mock()
        main.capture_on.is_set.return_value = True
        main.pause_for(0)
        self.assertIsNone(main.state["pause_until"])
        self.assertIn("手动恢复", main.ov.set_status.call_args[0][0])

    def test_resume_puts_capture_back_and_asks_for_a_fresh_read(self):
        main = load_main()
        main.capture_on = Mock()
        main.capture_on.is_set.return_value = True
        main.child = Mock()
        main.pause_for(60)
        main.capture_on.reset_mock()
        main.ov.reset_mock()
        main.resume_pause()
        self.assertFalse(main.state["paused"])
        main.capture_on.set.assert_called_once()
        main.ov.set_pause.assert_called_with(False, None)
        self.assertIn("重新读取", main.ov.set_status.call_args[0][0])

    def test_a_switch_flipped_back_on_cancels_the_pause(self):
        # 用户自己把采集拨回来 = 不想再暂停了，倒计时不能再把他关掉
        main = load_main()
        main.capture_on = Mock()
        main.capture_on.is_set.return_value = True
        main.child = Mock()
        main.pause_for(30)
        main.on_toggle_capture(True)
        self.assertFalse(main.state["paused"])
        self.assertIsNone(main.state["pause_until"])

    def test_the_clock_running_out_resumes_by_itself(self):
        main = load_main()
        main.capture_on = Mock()
        main.child = Mock()
        main.state.update(paused=True, pause_until=time.time() - 1, resume_capture=True)
        main.tick()
        self.assertFalse(main.state["paused"])
        main.capture_on.set.assert_called_once()

    def test_a_paused_app_refuses_to_spend_a_request_even_by_hand(self):
        # 「暂停」就是暂停：手动点分析也不该偷偷发请求，否则和按下的暂停自相矛盾
        main = load_main()
        main.capture_on = Mock()
        main.state.update(paused=True, pause_until=time.time() + 600)
        with patch.object(main.threading, "Thread") as thread:
            main.manual_analyze()
        thread.assert_not_called()
        self.assertIn("专注时段", main.ov.set_status.call_args[0][0])

    def test_fill_and_copy_still_work_while_paused(self):
        # 暂停只停「采集 + 模型」；手上已有的候选照样能填、能复制
        main = load_main()
        main.state.update(paused=True, pause_until=None)
        main.fill_reply("周六见")
        main.fill.assert_called_once()

    def test_a_fill_that_leaves_the_box_untouched_raises_unconfirmed(self):
        # 粘贴执行了、输入框却一个像素没变：必须让上层知道「没确认到」，
        # 绝不能在界面上说成「已填入」——用户会直接按回车把旧草稿发出去
        main = load_main()
        main.fill.return_value = {"state": "unchanged", "narrow": 0.0, "wide": 0.0005}
        with self.assertRaises(main.verify.Unconfirmed) as caught:
            main.fill_reply("周六见")
        self.assertIn("输入框没有变化", str(caught.exception))

    def test_a_verified_fill_passes_the_outcome_back(self):
        main = load_main()
        main.fill.return_value = {"state": "filled", "narrow": 0.04, "wide": 0.02}
        self.assertEqual(main.fill_reply("周六见")["state"], "filled")

    def test_an_unknown_verdict_is_not_treated_as_failure(self):
        # 截不到图（锁屏、远程桌面断开）时不许猜，也不许报错吓人
        main = load_main()
        main.fill.return_value = {"state": "unknown", "narrow": None, "wide": None}
        self.assertEqual(main.fill_reply("周六见")["state"], "unknown")

    def test_pausing_while_the_app_is_closed_arms_the_reconnect(self):
        main = load_main()
        main.capture_on = Mock()
        main.child = None
        main.state.update(paused=True, pause_until=time.time() - 1, resume_capture=True)
        main.find_app_hwnd.side_effect = RuntimeError("没找到微信窗口")
        main.tick()
        self.assertFalse(main.state["paused"])
        self.assertTrue(main.state["want_capture"])  # 打开聊天软件后会自己接上


class NotifyAndDrainTests(unittest.TestCase):
    """后台提醒和队列限流：一个决定「用户知不知道」，一个决定「界面卡不卡」。"""

    def _ok(self, main, title="我是好人", candidates=("周六见", "周日也行")):
        main.results.put(("ok", {"candidates": list(candidates), "scores": [1, 2]},
                          title, 0, 0, None))

    def test_candidates_ready_ping_the_tray_with_the_chat_name(self):
        main = load_main()
        self._ok(main)
        main.tick()
        main.ov.notify_ready.assert_called_once_with(2, "我是好人")

    def test_a_result_for_another_chat_still_pings_but_is_not_shown(self):
        # 分析期间用户切去看别的会话：结果不能静悄悄地没了，也不能盖掉当前画面
        main = load_main()
        main.ov.current_chat.return_value = "别人"
        main.state["chat"] = "别人"
        self._ok(main)
        main.tick()
        main.ov.show.assert_not_called()
        main.ov.notify_ready.assert_called_once_with(2, "我是好人")

    def test_failures_also_ping_when_the_window_is_out_of_sight(self):
        main = load_main()
        main.results.put(("err", "分析失败: 网关超时", "我是好人", 0, 0, None))
        main.tick()
        main.ov.notify_failure.assert_called_once()

    def test_an_on_demand_action_that_needs_settings_says_so(self):
        # 「详细分析 / 更像一点」也会撞上「密钥没填」：只写「操作失败」等于让用户反复点同一个按钮
        main = load_main()
        main.extras.put(("error", "缺少模型密钥，请先在设置中填写", "我是好人", 0, 0, "KEY_REQUIRED"))
        main.tick()
        text, kind = main.ov.set_status.call_args[0]
        self.assertNotIn("操作失败", text)
        self.assertEqual(kind, "warning")
        main.ov.show_setup_needed.assert_called_once_with(2)

    def test_an_on_demand_action_failing_for_other_reasons_keeps_its_wording(self):
        main = load_main()
        main.extras.put(("error", "模型服务超时，请检查网络或稍后重试", "我是好人", 0, 0, "TIMEOUT"))
        main.tick()
        text, kind = main.ov.set_status.call_args[0]
        self.assertIn("操作失败", text)
        self.assertEqual(kind, "warning")
        main.ov.show_setup_needed.assert_not_called()

    def test_a_missing_key_sends_you_to_settings_instead_of_a_retry_button(self):
        # 「还没同意上传对话」「密钥没填」重试一万次还是同一句：不给重试，直接送到设置页
        main = load_main()
        main.results.put(("err", "分析失败: 还没同意上传对话：请在设置页打开「同意把对话发给我配置的模型」再分析",
                          "我是好人", 0, 0, None, "CONSENT_REQUIRED"))
        main.tick()
        main.ov.set_status.assert_called_once()
        text, kind = main.ov.set_status.call_args[0]
        self.assertIn("同意", text)
        self.assertNotIn("分析失败", text)  # 分析压根没开始，别顶着这三个字
        self.assertEqual(kind, "warning")
        self.assertFalse(main.ov.set_status.call_args.kwargs.get("retryable", False))
        main.ov.show_setup_needed.assert_called_once_with(2)
        main.ov.notify_failure.assert_called_once()

    def test_a_bad_record_does_not_offer_a_retry_either(self):
        main = load_main()
        main.results.put(("err", "分析失败: 没有对方的消息，这一轮不需要回复",
                          "我是好人", 0, 0, None, "NEEDS_OCR"))
        main.tick()
        text, kind = main.ov.set_status.call_args[0]
        self.assertIn("换一段记录", text)
        self.assertEqual(kind, "warning")
        self.assertFalse(main.ov.set_status.call_args.kwargs.get("retryable", False))
        main.ov.show_setup_needed.assert_not_called()

    def test_a_rejected_key_sends_you_to_the_model_tab_not_a_retry_button(self):
        # 401/403/404 是密钥、权限、地址或模型名不对：重试一百次还是 401
        for code in ("HTTP_401", "HTTP_403", "HTTP_404", "HTTP_402"):
            main = load_main()
            main.results.put(("err", f"分析失败: 接口 {code}：请检查密钥", "我是好人", 0, 0, None, code))
            main.tick()
            text, kind = main.ov.set_status.call_args[0]
            self.assertNotIn("重试", text, code)
            self.assertEqual(kind, "warning", code)
            main.ov.show_setup_needed.assert_called_once_with(2)

    def test_a_busy_gateway_still_offers_the_retry_button(self):
        # 429 和 5xx 是对方忙，等一会儿真的会好：这条必须留着重试
        for code in ("HTTP_429", "HTTP_500", "HTTP_502", "HTTP_503", "HTTP_504"):
            main = load_main()
            main.results.put(("err", f"分析失败: 接口 {code}：请求过多", "我是好人", 0, 0, None, code))
            main.tick()
            self.assertTrue(main.ov.set_status.call_args.kwargs.get("retryable"), code)
            main.ov.show_setup_needed.assert_not_called()

    def test_a_network_failure_still_offers_the_retry_button(self):
        main = load_main()
        main.results.put(("err", "分析失败: 连不上模型服务，请检查网络与接口地址",
                          "我是好人", 0, 0, None, "NETWORK"))
        main.tick()
        self.assertTrue(main.ov.set_status.call_args.kwargs.get("retryable"))
        main.ov.show_setup_needed.assert_not_called()

    def test_an_unknown_code_stays_retryable(self):
        # 表外的码是意料之外的异常：我们不知道重试有没有用，留个按钮比断言「没用」诚实
        main = load_main()
        main.results.put(("err", "分析失败: 猜不到的错误", "我是好人", 0, 0, None, "WeirdError"))
        main.tick()
        self.assertTrue(main.ov.set_status.call_args.kwargs.get("retryable"))

    def test_a_broken_frame_is_shown_in_plain_words_and_logged_in_full(self):
        # worker 报上来的是一句人话 + 原始 traceback。状态行只放人话，
        # traceback 进 data/app.log——摆到界面上没人看得懂，还盖掉采集状态。
        main = load_main()
        main.log_error = Mock()
        main.q.put(("status", "这一帧没读出来，正在重试",
                    'Traceback (most recent call last): File "worker.py", line 123'))
        main.drain()
        main.ov.set_status.assert_called_once_with("这一帧没读出来，正在重试", "warning")
        main.log_error.assert_called_once()
        self.assertIn("Traceback", main.log_error.call_args.kwargs.get("detail", ""))

    def test_a_short_status_message_still_works_without_a_traceback(self):
        # worker 的「消息区认不出来（窗口太小？）」是 2 元组：没有第三位也要正常显示
        main = load_main()
        main.log_error = Mock()
        main.q.put(("status", "消息区认不出来（窗口太小？）"))
        main.drain()
        main.ov.set_status.assert_called_once_with("消息区认不出来（窗口太小？）", "warning")
        main.log_error.assert_not_called()

    def test_drain_stops_at_the_budget_and_leaves_the_rest(self):
        main = load_main()
        area = (0, 0, 10, 10, None, 0, 10, 10)
        for _ in range(5):
            main.q.put(("area", area))
        main.drain(budget=2)
        self.assertEqual(main.q.qsize(), 3)
        main.drain()
        self.assertEqual(main.q.qsize(), 0)


class FillClipboardTests(unittest.TestCase):
    """填入会借用户的剪贴板：还回去之前必须先看一眼现在里面是什么。"""

    def setUp(self):
        app = ModuleType("app")
        app.profiles = profiles
        spec = importlib.util.spec_from_file_location("_windows_fill_under_test",
                                                      ROOT / "app/fill.py")
        self.fill = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"app": app}):
            spec.loader.exec_module(self.fill)

    def test_restores_only_while_the_clipboard_still_holds_our_candidate(self):
        # 剪贴板还停在我们写进去的那句 → 还回用户原来复制的东西
        self.assertTrue(self.fill._should_restore("周六见", "用户的旧内容", "周六见"))

    def test_leaves_a_new_copy_alone(self):
        # 用户在这 1.2 秒里自己复制了别的东西：一个字都不能碰
        self.assertFalse(self.fill._should_restore("刚查到的地址", "用户的旧内容", "周六见"))

    def test_legacy_call_without_own_keeps_the_old_rule(self):
        self.assertFalse(self.fill._should_restore("用户的旧内容", "用户的旧内容"))
        self.assertTrue(self.fill._should_restore("别的", "用户的旧内容"))

    def test_whitespace_does_not_confuse_the_comparison(self):
        self.assertTrue(self.fill._should_restore("  周六见\n", "旧", "周六见"))


if __name__ == "__main__":
    unittest.main()
