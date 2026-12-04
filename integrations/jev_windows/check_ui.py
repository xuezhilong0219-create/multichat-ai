# -*- coding: utf-8 -*-
"""Headless construction smoke test for the packaged Qt views."""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

import main as windows_main  # smoke-import the actual Windows capture/fill orchestration
from app import diagnostics, settings, verify
from app.overlay import Overlay
from app.review import ReviewDialog
from app.replyedit import ReplyEditDialog

# 冒烟测试不能取决于「本机有没有配好密钥」：CI 上是干净环境，开发机上往往
# 已经填过 key，空态文案会分成两套（「先设置，再开始」/ 会话状态文案）。
# 这里固定成已配置，让断言在任何机器上走同一条路径。
settings.has_key = lambda: True


def main():
    overlay = Overlay(on_fill=lambda _text: None, result_of=lambda _title: None)
    overlay.open_settings()
    # 诊断包：不联网，只验证拼装与剪贴板这一跳
    overlay._check_rows = [diagnostics.Check(diagnostics.OK, "起草密钥已填写", "来源：DeepSeek")]
    overlay._copy_report()
    copied = overlay.app.clipboard().text()
    assert copied.startswith("MultiChat AI"), copied[:40]
    assert "[自检]" in copied and "[配置]" in copied and "[最近的错误]" in copied
    assert "目标应用：" in copied
    overlay._back_home()
    overlay.show({"candidates": ["好，周六见", "行，周六见"], "best_index": 0,
                  "scores": [.6, .4], "goutou": {"intent": "可能愿意继续聊",
                  "action": "先承接", "facts": ["对方说周六见"]}})
    # 填不进去不该是死路：候选进剪贴板，用户自己粘一下
    def _boom(_text):
        raise RuntimeError("会话已切换")

    overlay.on_fill = _boom
    overlay._fill(0)
    assert overlay.app.clipboard().text() == "好，周六见", overlay.app.clipboard().text()
    assert "粘贴" in overlay.status.text(), overlay.status.text()
    overlay.on_fill = lambda _text: None
    # 边界命中：零候选是刻意不生成，不能显示成「暂时没有可用的回复」
    overlay.show({"candidates": [], "best_index": None, "scores": [],
                  "boundary": "explicit_refusal",
                  "goutou": {"intent": "明确拒绝继续联系", "action": "尊重对方停止联系的要求",
                             "facts": ["对方说别再联系我了"]}})
    assert overlay._boundary == "explicit_refusal"
    assert "没有调用模型" in overlay.strategyInfo.text()
    assert "说到这儿" in overlay.emptyTitle.text(), overlay.emptyTitle.text()
    assert "刻意不生成回复" in overlay.status.text()
    overlay.set_chat("测试会话")
    overlay.log_message("her", "仅属于上一应用", chat="测试会话")
    overlay.reset_chat_state()
    assert not overlay.current_chat() and not overlay.feeds and not overlay.cands
    overlay.set_session_mode("phone_only", "薄雾漫漫", "TT语音")
    assert overlay.analyzeButton.text() == "从手机粘贴并分析"
    assert "电脑端没有正文" in overlay.emptyTitle.text()
    assert not overlay.rescanButton.isHidden()
    empty_review = ReviewDialog("薄雾漫漫", [], overlay.win,
                                history_of=lambda: [],
                                revision_of=lambda: 0, app_name="TT语音")
    assert empty_review.windowTitle().startswith("补充聊天记录")
    empty_review.editor.setPlainText("[2026/11/2 14:53] 对方: 明天有空吗？")
    empty_review._normalize()
    assert empty_review.editor.toPlainText() == "对方：明天有空吗？"
    empty_review._confirm()
    assert empty_review.messages == [("her", "明天有空吗？")]
    empty_review.close()
    overlay.set_session_mode("ready", "测试会话", "微信")
    source = [("me", "在吗"), ("her", "在")]
    snapshot = {"rows": source, "revision": 1}
    review = ReviewDialog("测试会话", source, overlay.win,
                          history_of=lambda: snapshot["rows"],
                          revision_of=lambda: snapshot["revision"])
    assert review.editor.toPlainText().count("：") == 2
    review.editor.setPlainText("我：在吗\n对方：在的")
    snapshot.update(rows=source + [("her", "下午见")], revision=2)
    review._accumulate()
    assert review.reviewed_revision == 2
    assert review.editor.toPlainText() == "我：在吗\n对方：在的\n对方：下午见"
    review._confirm()
    assert review.messages == [("me", "在吗"), ("her", "在的"), ("her", "下午见")]
    # 改一下再填：改过的字必须原样出来，且「只复制」不能顺手碰聊天框
    edit = ReplyEditDialog("周六见", overlay.win)
    assert edit.text() == "周六见"
    edit.editor.setPlainText("  周六下午两点见  ")
    assert edit.text() == "周六下午两点见"
    edit._accept_copy()
    assert edit.copy_only is True and edit.result() == 1
    edit2 = ReplyEditDialog("", overlay.win)
    edit2._accept_fill()  # 空内容不该被接受成「填一句空白」
    assert edit2.result() == 0
    edit2.editor.setPlainText("在的")
    edit2._accept_fill()
    assert edit2.copy_only is False and edit2.text() == "在的"
    edit.close()
    edit2.close()
    # 填入待确认：粘贴执行了但输入框没变化时，界面要说「先看一眼再按发送」，不能报成已填入
    overlay.on_fill = lambda text: (_ for _ in ()).throw(verify.Unconfirmed("输入框没有变化"))
    overlay._fill_text("周六见")
    assert "先看一眼再按发送" in overlay.status.text(), overlay.status.text()
    overlay.on_fill = lambda text: (_ for _ in ()).throw(RuntimeError("窗口没了"))
    overlay._fill_text("周六见")
    assert "没能填进聊天框" in overlay.status.text(), overlay.status.text()
    # 翻着别的会话的记录分析出来的候选：不是失败，是「不属于当前会话」，要说是哪一条
    overlay.on_fill = lambda text: (_ for _ in ()).throw(verify.NotLive("薄雾漫漫", "TT语音"))
    overlay._fill_text("周六见")
    assert "薄雾漫漫" in overlay.status.text() and "不是当前" in overlay.status.text(), overlay.status.text()
    assert overlay.app.clipboard().text() == "周六见"
    browsed = ReviewDialog("薄雾漫漫", [("her", "在吗")], overlay.win,
                           history_of=lambda: [], revision_of=lambda: 0, browsing=True)
    texts = [w.text() for w in browsed.findChildren(QLabel)]
    assert any("不是当前正在采集的会话" in t for t in texts), texts
    browsed.close()
    review.close()
    overlay.set_chat("测试会话")
    overlay.feeds["测试会话"] = ["对方：旧记录"]
    overlay.counts["测试会话"] = 1
    overlay.clear_chat("测试会话")
    assert "测试会话" not in overlay.feeds and "测试会话" not in overlay.counts
    # 专注时段：按钮文案与托盘提示必须跟着状态走，不能停在「暂停 30 分钟」
    overlay.set_pause(True, time.time() + 600)
    assert overlay.pauseButton.text().startswith("恢复分析"), overlay.pauseButton.text()
    assert "10 分钟" in overlay.pauseButton.text(), overlay.pauseButton.text()
    overlay.set_pause(True, None)
    assert overlay.pauseButton.text() == "恢复分析"
    overlay.set_pause(False, None)
    assert overlay.pauseButton.text() == "暂停 30 分钟"
    # 采集停着有三种原因，用户要做的事完全不同，界面不能都写「采集已暂停」：
    # 他自己关的（拨回去）、在等目标应用（等它出现）、专注时段（等倒计时）。
    overlay.set_capture(True)
    assert overlay.emptyTitle.text() == "等待对方的新消息", overlay.emptyTitle.text()
    overlay.set_capture(False)
    assert overlay.emptyTitle.text() == "采集已暂停", overlay.emptyTitle.text()
    assert "打开标题栏的开关" in overlay.emptyHint.text(), overlay.emptyHint.text()
    # 启动时没找到微信：set_capture 报原因，arm_revive 再把「在等它出现」标出来
    overlay.set_capture(False, "未找到微信窗口，打开后再开启采集")
    overlay.waiting_for_app("未找到微信窗口")
    assert overlay.emptyTitle.text() == "还没找到微信窗口", overlay.emptyTitle.text()
    assert "不用再拨开关" in overlay.emptyHint.text(), overlay.emptyHint.text()
    assert overlay.captureSwitch.offText() == "等应用", overlay.captureSwitch.offText()
    # 这条路径会被「重新读一遍会话 / 存一次设置」反复调到，不能把卡片刷回默认空态
    overlay._empty_text()
    assert overlay.emptyTitle.text() == "还没找到微信窗口", overlay.emptyTitle.text()
    # 专注压过「等应用」：暂停是用户主动要安静，先说他自己的事
    overlay.set_pause(True, None)
    assert overlay.emptyTitle.text() == "正在专注", overlay.emptyTitle.text()
    overlay.set_pause(False, None)
    assert overlay.emptyTitle.text() == "还没找到微信窗口", overlay.emptyTitle.text()
    # 接上了：状态清干净，别让卡片停在「在等它出现」
    overlay.clear_waiting_app()
    overlay.set_capture(True)
    assert overlay.emptyTitle.text() == "等待对方的新消息", overlay.emptyTitle.text()
    assert overlay.captureSwitch.onText() == "采集中", overlay.captureSwitch.onText()
    # 缺配置导致的失败：空态卡要说清去哪一栏改，按钮要直接落到那一栏；
    # 采集停着/等应用的说明优先级更高，不能被它盖掉。
    overlay.show_setup_needed(2)
    assert overlay.emptyTitle.text() == "还差一步设置", overlay.emptyTitle.text()
    assert "「模型」栏" in overlay.emptyHint.text(), overlay.emptyHint.text()
    assert overlay.setupButton.isVisible() and "模型" in overlay.setupButton.text(), overlay.setupButton.text()
    overlay._empty_text()  # 重新读一遍会话时不能把这张卡刷回「等待新消息」
    assert overlay.emptyTitle.text() == "还差一步设置", overlay.emptyTitle.text()
    overlay.show_setup_needed(0)
    assert "「回复」栏" in overlay.emptyHint.text(), overlay.emptyHint.text()
    # 按钮点下去要落到刚说的那一栏，而不是永远跳「模型」
    jumped = []
    overlay.open_settings = lambda section=0: jumped.append(section)
    overlay.setupButton.click()
    assert jumped == [0], jumped
    overlay.show_setup_needed(3)
    overlay.setupButton.click()
    assert jumped == [0, 3], jumped
    # 分栏用的是 QTabBar：可访问性层把它报成 tab（以前那排可勾选按钮被报成 checkbox，
    # 自动化工具只翻 checked、不发 clicked，点了只有标签亮、内容不换）。
    for index in (1, 2, 3, 4, 0):
        overlay._settingsTabs.setCurrentIndex(index)
        assert overlay.settingsSections.currentIndex() == index, (
            index, overlay.settingsSections.currentIndex())
    # 反方向：代码里直接切页时，标签也要跟着走（保存校验失败会这么跳）
    overlay._show_section(2)
    assert overlay._settingsTabs.currentIndex() == 2, overlay._settingsTabs.currentIndex()
    overlay._show_section(0)
    # 真的拿到结果就不再提示缺设置
    overlay.show({"candidates": ["在的"], "scores": [1], "best_index": 0,
                  "candidate_notes": [{"reason": "顺着问", "tradeoff": "略平淡"}],
                  "boundary": "", "goutou": {}, "strategy_decision": {},
                  "multichat_core": {}, "original": []})
    assert not overlay.setupButton.isVisible(), "有结果时不该还挂着「前往设置」"
    overlay.cands = []
    overlay._empty_text()
    assert overlay.emptyTitle.text() != "还差一步设置", overlay.emptyTitle.text()
    # 托盘提醒：窗口不在眼前时记「未读」，回到眼前就清掉
    overlay.notify_ready(3)
    assert overlay._unread == 3, overlay._unread
    overlay.reveal()
    assert overlay._unread == 0
    # 调试视图：worker 送的是 (who, text) 两元组，这里喂一帧真的过去解包。
    # 以前写成三元组（who, name, text），一开调试视图、采集一出帧就 ValueError，
    # Qt 槽里抛的异常被吞掉，界面从此不再更新——冒烟测试必须走一遍这条路径。
    from app.debugwin import DebugWindow
    debug = DebugWindow()
    debug.show_packet({"w": 4, "h": 4, "rgb": bytes(4 * 4 * 3), "scale": 1,
                       "area": (0, 0, 4, 4), "pane_top": 0, "title": "薄雾漫漫",
                       "boxes": [(0, 0, 2, 2, "me", "在吗"), (2, 2, 4, 4, "notice", "手机端查看")],
                       "lines": [("me", "在吗"), ("her", "刚到家")], "ocr_ms": 12, "ts": 0})
    info = debug.info.toPlainText()
    assert "我：在吗" in info and "对方：刚到家" in info, info
    assert "平台提示 1" in info, info  # 未知分类不能只剩英文 kind
    debug.close()
    # 自检栏：本机配置摘要要真的读设置，不能是写死的空壳；
    # 「关于」是上游 NOTICE 要求的出处声明，必须能在本地弹出来。
    overlay.open_settings(4)
    overlay._load_settings()
    facts = overlay.checkFacts.text()
    for must in ("版本：v", "目标应用：", "起草模型：", "同意上传对话：", "单次请求超时："):
        assert must in facts, (must, facts)
    from PySide6.QtCore import QTimer
    shot = {}

    def grab_about():
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            return
        text = " ".join(w.text() for w in dialog.findChildren(QLabel))
        shot["text"] = text
        dialog.accept()

    QTimer.singleShot(150, grab_about)
    overlay._show_about()
    about = shot.get("text", "")
    assert "MultiChat AI" in about, about
    assert "MIT" in about and "LGPL-3.0" in about, about
    assert "jev-chat-windows" in about, about  # 上游出处：NOTICE 的硬要求
    assert "github.com" in about, about
    # 对话框尺寸跟主窗走：助手常年是个窄条，写死 620 的对话框会把「关闭」推出屏幕。
    for width, expect in ((320, 320), (420, 420), (640, 460)):
        overlay.win.resize(width, 720)
        QApplication.processEvents()
        seen = {}

        def grab_shortcuts():
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                return
            seen["size"] = (dialog.width(), dialog.height())
            # 正文每行一个标签：整段塞进一个换行标签，窗口一窄就切掉最后一行。
            lines = [w.text() for w in dialog.findChildren(QLabel)]
            seen["lines"] = lines
            dialog.accept()

        QTimer.singleShot(150, grab_shortcuts)
        overlay._show_shortcuts()
        assert seen.get("size") is not None, (width, "快捷键对话框没弹出来")
        assert seen["size"][0] == expect, (width, seen["size"])
        assert any("Ctrl+R" in line for line in seen["lines"]), seen["lines"]
        assert any("F1" in line for line in seen["lines"]), seen["lines"]
    overlay.win.resize(420, 720)
    QApplication.processEvents()
    # 空态那行小字不能挂 tooltip：UI Automation 会把空标签的 tooltip 当成它的名字，
    # 屏幕阅读器就会在没有建议时念一句「这一屏建议的生成时间」，像是真有内容。
    overlay.show_cached(None)
    assert overlay.updated.text() == "", overlay.updated.text()
    assert overlay.updated.toolTip() == "", overlay.updated.toolTip()
    overlay.show({"candidates": ["在的"], "scores": [1], "best_index": 0})
    assert overlay.updated.toolTip(), "有建议时这行小字该有说明"
    assert overlay.updated.text().endswith("更新"), overlay.updated.text()
    overlay.win.close()
    print("windows ui ok")


if __name__ == "__main__":
    main()
