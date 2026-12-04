# -*- coding: utf-8 -*-
"""改一下再填：候选按「一句话」生成，真实场景里常常只差半句、一个称呼或语气词。

没有这个入口时，用户只能「复制 → 切窗口 → 粘贴 → 改 → 发送」，
一旦改了还想再换一条候选，前面改的字就白费了。这里给一个和核对页同款的小窗：
先在助手里把话改成自己的，再决定「填入草稿」还是「只复制」。

产品红线照旧：这个窗只产出文字，填入的仍然是输入框草稿，发不发由用户自己按。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout
from app.ui import Icons as FIF
from app.ui import PlainTextEdit, PrimaryPushButton, PushButton, setCustomStyleSheet

from app.overlay import _MUTED, _Surface, _TitleBar, _fit_wrapped, _label, _tool

MAX_CHARS = 800  # 聊天框里一屏能看住的长度；超过通常是误粘了整段记录


class ReplyEditDialog(QDialog):
    def __init__(self, text: str = "", parent=None, hint: str = ""):
        super().__init__(parent)
        self.copy_only = False  # 用户点的是「只复制」而不是「填入草稿」
        self.setWindowTitle("改一下再填")
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setStyleSheet(
            "QDialog { background: #f5f7f6; border: 1px solid #dce3de; border-radius: 14px; }"
        )
        width = max(300, parent.width() if parent is not None else 440)
        self.resize(width, 420)
        if parent is not None:
            geo = parent.geometry()
            self.move(geo.x() + max(0, (geo.width() - self.width()) // 2), geo.y() + 64)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        header = _TitleBar(self)
        head = QHBoxLayout(header)
        head.setContentsMargins(18, 12, 10, 8)
        head.addWidget(_label("改一下再填", 18, "#24382d", True), 1)
        head.addWidget(_tool(FIF.CLOSE, "关闭", self.reject, header))
        outer.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(20, 4, 20, 16)
        body.setSpacing(10)
        body.addWidget(_label(
            hint or "改成你自己的说法。填入的只是输入框草稿，发送仍然由你自己按。", 12, _MUTED))

        card = _Surface()
        card_box = QVBoxLayout(card)
        card_box.setContentsMargins(14, 12, 14, 12)
        self.editor = PlainTextEdit()
        self.editor.setPlainText(str(text or ""))
        self.editor.setPlaceholderText("这一句还空着，直接写也行。")
        self.editor.setStyleSheet("PlainTextEdit { background: transparent; border: none; }")
        self.editor.textChanged.connect(self._update_count)
        card_box.addWidget(self.editor)
        body.addWidget(card, 1)

        self.countLabel = _label("", 11, _MUTED)
        self.countLabel.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        body.addWidget(self.countLabel)
        self._update_count()

        actions = QVBoxLayout()
        actions.setSpacing(8)
        self.fillButton = PrimaryPushButton("填入草稿")
        self.fillButton.setToolTip("替换或追加到聊天输入框；不会自己发送")
        self.fillButton.clicked.connect(self._accept_fill)
        self.copyButton = PushButton("只复制不填入")
        self.copyButton.setToolTip("这句只放到剪贴板，不碰聊天窗口")
        self.copyButton.clicked.connect(self._accept_copy)
        cancel = PushButton("取消")
        cancel.clicked.connect(self.reject)
        for button in (self.fillButton, self.copyButton, cancel):
            button.setMinimumWidth(0)
            actions.addWidget(button)
        body.addLayout(actions)
        outer.addLayout(body, 1)

        self.editor.setFocus()
        cursor = self.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        # Ctrl+Enter 直接填入：改完顺手回车，比挪去点按钮快一步
        QShortcut(QKeySequence("Ctrl+Return"), self, self._accept_fill)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self._accept_fill)

    def showEvent(self, event):
        super().showEvent(event)
        _fit_wrapped(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        _fit_wrapped(self)

    def _update_count(self):
        """实时报字数：太短太长的句子自己就能看出来，不用等填进去才发现。"""
        text = self.text()
        if not text:
            self.countLabel.setText("还没有内容")
            return
        over = len(text) > MAX_CHARS
        self.countLabel.setText(f"{len(text)} 字" + ("（太长了，聊天框可能显示不全）" if over else ""))
        color = "#b44832" if over else _MUTED
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(self.countLabel, qss, qss)

    def text(self) -> str:
        return self.editor.toPlainText().strip()

    def _accept_fill(self):
        if not self.text():
            self.editor.setFocus()
            return
        self.copy_only = False
        self.accept()

    def _accept_copy(self):
        if not self.text():
            self.editor.setFocus()
            return
        self.copy_only = True
        self.accept()
