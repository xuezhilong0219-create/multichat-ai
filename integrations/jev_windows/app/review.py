# -*- coding: utf-8 -*-
"""核对本轮对话：和主界面同一套外观（暖白底、白卡片、深绿字、无边框圆角），
底部可以「累计聊天记录」——把采集到的最新记录并进列表（不覆盖你改过的行），累计之后再分析。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QVBoxLayout
from app.ui import Icons as FIF
from app.ui import PlainTextEdit, PrimaryPushButton, PushButton, setCustomStyleSheet

from app.overlay import _MUTED, _Surface, _TitleBar, _fit_wrapped, _label, _tool
from core.transcript import (as_peer_message, format_review_rows,
                             merge_reviewed_transcript, merge_transcript,
                             normalize_pasted_rows, parse_review_rows)


class ReviewDialog(QDialog):
    def __init__(self, title: str, messages: list, parent=None, history_of=None, revision_of=None,
                 app_name: str = "", browsing: bool = False):
        super().__init__(parent)
        self._history_of = history_of  # 取该会话最新累计记录的可调用对象 → [(who, text)]
        self._revision_of = revision_of
        self._app_name = app_name or "聊天应用"
        self.reviewed_revision = revision_of() if revision_of else None
        self._source_rows = list(messages)
        self.setWindowTitle(("补充聊天记录 · " if not messages else "核对本轮对话 · ") + title)  # 无障碍/任务栏标题保留
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setStyleSheet(
            "QDialog { background: #f5f7f6; border: 1px solid #dce3de; border-radius: 14px; }"
        )
        width = parent.width() if parent is not None else 440  # 宽度跟主页面一致
        width = max(300, width)
        self.resize(width, 600)
        if parent is not None:
            geo = parent.geometry()
            self.move(geo.x() + max(0, (geo.width() - self.width()) // 2), geo.y() + 40)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        header = _TitleBar(self)
        head = QHBoxLayout(header)
        head.setContentsMargins(18, 12, 10, 8)
        head.addWidget(_label("补充聊天记录" if not messages else "核对本轮对话", 18, "#24382d", True), 1)
        head.addWidget(_tool(FIF.CLOSE, "关闭", self.reject, header))
        outer.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(20, 4, 20, 16)
        body.setSpacing(10)
        body.addWidget(_label(f"会话：{title}", 13, "#304c3c", True))
        if browsing:
            # 提前说清楚，别让用户分析完才发现「填入」按不动：复制永远可用，填入只对当前会话成立。
            body.addWidget(_label(
                "这不是当前正在采集的会话（你在翻另一段记录）。分析照常，结果可以复制；"
                "要直接填入聊天框，先把目标应用切回这个会话再看一次。", 12, _MUTED))
        if messages:
            body.addWidget(_label(
                "每行以「我：」或「对方：」开头；OCR 可能认错字、错分边或漏行，改好再分析。\n"
                "上滑翻看旧消息后，点「累计聊天记录」将新采集内容并入本页，再核对并确认。", 12, _MUTED))
        else:
            body.addWidget(_label(
                f"已经连着「{title}」，但{self._app_name}电脑端没有可读正文。\n"
                "这不是窗口没打开。把手机里的聊天记录复制到下面即可继续；只分析，不会发送。\n"
                "每行一句，建议用「我：」「对方：」开头；只复制到对方一句话时，直接粘贴后点「作为对方一句」。", 12, _MUTED))

        # 三个工具按钮够宽排一行；主窗口窄到 320 时竖排。
        # 横排时布局最小宽度是 96+82+110+间距 = 346，320 的窗口里会把对话框顶出屏幕。
        tools = QHBoxLayout() if width >= 380 else QVBoxLayout()
        tools.setSpacing(8)
        self.clipboardButton = PushButton("粘贴剪贴板")
        self.clipboardButton.setToolTip("把你刚刚复制到系统剪贴板的聊天内容追加到下面；只在点击时读取")
        self.clipboardButton.clicked.connect(self._paste_clipboard)
        self.normalizeButton = PushButton("整理格式")
        self.normalizeButton.setToolTip("去掉时间前缀，把「我:」「对方:」统一成全角格式；没有说话人的行会原样保留")
        self.normalizeButton.clicked.connect(self._normalize)
        self.singleButton = PushButton("作为对方一句")
        self.singleButton.setToolTip("把当前文本当成对方刚说的一句话；适合只复制到一条消息时")
        self.singleButton.clicked.connect(self._as_single_peer)
        for button in (self.clipboardButton, self.normalizeButton, self.singleButton):
            button.setMinimumWidth(0)
            tools.addWidget(button)
        body.addLayout(tools)
        self.countLabel = _label("", 11, _MUTED)
        self.countLabel.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        body.addWidget(self.countLabel)

        editor_card = _Surface()
        card_box = QVBoxLayout(editor_card)
        card_box.setContentsMargins(14, 12, 14, 12)
        self.editor = PlainTextEdit()
        self.editor.setPlainText("\n".join(format_review_rows(messages)))
        if not messages:
            self.editor.setPlaceholderText(
                "把手机里的聊天记录粘贴到这里。\n"
                "例如：\n"
                "我：刚看到消息\n"
                "对方：明天有空吗？\n"
                "或者直接粘贴对方最后一句话，再点上方「作为对方一句」。"
            )
        self.editor.setStyleSheet("PlainTextEdit { background: transparent; border: none; }")
        self.editor.textChanged.connect(self._update_count)
        card_box.addWidget(self.editor)
        body.addWidget(editor_card, 1)
        self._update_count()

        self.feedback = _label("", 12, _MUTED)
        if not messages:
            self._feedback("没有自动读到消息；可从手机复制粘贴到上面的文本框，确认后只分析、不发送。")
        body.addWidget(self.feedback)

        actions = QVBoxLayout()
        actions.setSpacing(8)
        self.accumulateButton = PushButton("累计聊天记录")
        self.accumulateButton.setToolTip("按对话顺序合并最新采集记录，保留已核对的文字；合并后请再次核对")
        self.accumulateButton.clicked.connect(self._accumulate)
        confirm = PrimaryPushButton("确认并分析")
        confirm.clicked.connect(self._confirm)
        cancel = PushButton("取消")
        cancel.clicked.connect(self.reject)
        for button in (self.accumulateButton, confirm, cancel):  # 全部按钮按主页面宽度整行铺满
            button.setMinimumWidth(0)
            actions.addWidget(button)
        body.addLayout(actions)
        outer.addLayout(body, 1)

        self.messages = []

    def showEvent(self, event):
        super().showEvent(event)
        # 窗口窄下来以后换行变多，标签要按新宽度重新量一遍高度，否则最后一行被切掉。
        _fit_wrapped(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        _fit_wrapped(self)

    def _feedback(self, text, error=False):
        color = "#b44832" if error else "#18794e"
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(self.feedback, qss, qss)
        self.feedback.setText(text)

    def _update_count(self):
        """实时告诉用户有多少行已经能识别成对话，不让问题拖到点确认才暴露。"""
        rows = parse_review_rows(self.editor.toPlainText().splitlines())
        known = [row for row in rows if row[0] in ("me", "her")]
        unknown = len(rows) - len(known)
        text = f"已识别 {len(known)} 条"
        if unknown:
            text += f" · {unknown} 行待标注"
        self.countLabel.setText(text)

    def _paste_clipboard(self):
        """系统剪贴板只在这个按钮被点时读取；追加而不是覆盖，避免冲掉 OCR 已填的原文。"""
        text = QApplication.clipboard().text()
        if not text.strip():
            self._feedback("剪贴板里没有文字。先在手机或聊天窗口复制，再点这个按钮。", error=True)
            return
        current = self.editor.toPlainText().strip()
        self.editor.setPlainText((current + "\n" if current else "") + text.strip())
        self._feedback("已从剪贴板追加；点「整理格式」或手动补说话人后再分析。")

    def _normalize(self):
        """手机复制文本常带时间/半角冒号：只整理明确标了说话人的行，其余原样保留。"""
        rows, unknown = normalize_pasted_rows(self.editor.toPlainText())
        if not rows:
            self._feedback("先粘贴聊天记录，再点「整理格式」。", error=True)
            return
        self.editor.setPlainText("\n".join(rows))
        if unknown:
            self._feedback(f"已整理明确标了说话人的行；还有 {unknown} 行没有说话人，"
                           "请补「我：」或「对方：」后再分析。", error=True)
        else:
            self._feedback(f"格式已整理，共 {len(rows)} 条；确认无误后点「确认并分析」。")

    def _as_single_peer(self):
        """只复制到一句话时，不必教用户加前缀：直接当成对方最新一句。"""
        row = as_peer_message(self.editor.toPlainText())
        if not row:
            self._feedback("先粘贴对方刚说的那一句，再点这个按钮。", error=True)
            return
        self.editor.setPlainText(row)
        self._feedback("已作为对方的一条消息；如果这是多句连在一起，请改用「整理格式」逐行分开。")

    def _accumulate(self):
        if not self._history_of:
            return
        latest = self._history_of()
        if not latest:
            self._feedback("还没有可累计的记录：先回主界面，在聊天窗口开着时点一次「采集」开关。", error=True)
            return
        current = parse_review_rows(self.editor.toPlainText().splitlines())
        merged = merge_reviewed_transcript(current, self._source_rows, latest)
        self._source_rows = merge_transcript(self._source_rows, latest, unmatched="newer")
        added = len(merged) - len(current)
        self.editor.setPlainText("\n".join(format_review_rows(merged)))
        if self._revision_of:
            self.reviewed_revision = self._revision_of()
        if added > 0:
            self._feedback(f"已累计：新增 {added} 条，共 {len(merged)} 条。")
        else:
            self._feedback("没有新的记录（列表已是最新）。")

    def _confirm(self):
        rows = parse_review_rows(self.editor.toPlainText().splitlines())
        parsed = []
        for who, content in rows:
            if who not in ("me", "her"):
                self._feedback("每行须以「我：」或「对方：」开头（不需要的行直接删掉）。", error=True)
                return
            if not content:
                self._feedback("请删除空消息，或补上正文。", error=True)
                return
            parsed.append((who, content))
        if not parsed or len(parsed) > 60:
            self._feedback("请保留 1 到 60 条相关消息。", error=True)
            return
        self.messages = parsed
        self.accept()
