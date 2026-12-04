# -*- coding: utf-8 -*-
"""纯 PySide6 的轻量控件层，用来顶掉 GPLv3 的 PySide6-Fluent-Widgets。

只依赖 PySide6（LGPL，动态链接），没有任何第三方 UI 依赖：图标是内联 SVG 现画的，
外观走一份全局 QSS + 少量自绘。

这里的类名刻意和原来的 Fluent 控件库保持一致，原因有两个：
1. 上层只改一行 import；
2. 仓库里那些 "BodyLabel { ... }" / "PlainTextEdit { ... }" 的 QSS 选择器是按类名匹配的，
   一改名就静默失效。
"""
from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox, QToolButton,
                               QWidget)

__all__ = [
    "BodyLabel", "CardWidget", "CheckBox", "ComboBox", "EditableComboBox", "LineEdit",
    "PasswordLineEdit", "PlainTextEdit", "PrimaryPushButton", "PushButton", "ScrollArea",
    "SpinBox", "SwitchButton", "TransparentToolButton", "IndeterminateProgressBar",
    "HyperlinkButton", "Theme", "Icons", "apply_theme", "setCustomStyleSheet", "setFont",
    "setTheme", "setThemeColor",
]

# 全仓共用的几个色，改一处就够
INK = "#24382d"
MUTED = "#68776f"
GREEN = "#18794e"
BORDER = "#e3e9e5"


class Theme:
    """占位：老代码里有 setTheme(Theme.LIGHT)，这里只保留名字。"""
    LIGHT = "light"
    DARK = "dark"
    AUTO = "auto"


# —— 字体 ——

def setFont(widget, size, weight=QFont.Normal):
    """按像素字号设字体（和原来那套控件的口径一致，换回点值会让整体字号缩水）。"""
    font = QFont(widget.font())
    font.setPixelSize(max(1, int(size)))
    font.setWeight(weight)
    widget.setFont(font)


def setCustomStyleSheet(widget, qss, qss_dark=None):
    """原来是「浅色一套、深色一套」分别登记，这里只有浅色，深色那份直接丢掉。"""
    if qss:
        widget.setStyleSheet(qss)


def setTheme(theme=None):
    """没有主题切换了，留个空壳让调用点不用改。"""


def setThemeColor(color=None, save=False):
    """主色固定在 QSS 里（#18794e），这里不再真的改主题。"""


# —— 控件 ——

class BodyLabel(QLabel):
    def __init__(self, text="", parent=None):
        super().__init__(str(text or ""), parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)


class CardWidget(QFrame):
    """白底圆角卡片：自己画，省得依赖任何主题引擎。

    子类可以重写 _normalBackgroundColor() 换底色（_Surface 用它区分强调卡）。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._radius = 12
        self.setFrameShape(QFrame.NoFrame)
        self.setAttribute(Qt.WA_StyledBackground, False)

    def setBorderRadius(self, radius):
        self._radius = max(0, int(radius))
        self.update()

    def borderRadius(self):
        return self._radius

    def _normalBackgroundColor(self):
        return QColor("#ffffff")

    def _borderColor(self):
        return QColor(BORDER)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = float(self._radius)
        painter.setPen(QPen(self._borderColor(), 1))
        painter.setBrush(self._normalBackgroundColor())
        painter.drawRoundedRect(rect, radius, radius)
        super().paintEvent(event)


class CheckBox(QCheckBox):
    """原生 QCheckBox 的勾选逻辑，但方框自己画：QSS 里没法内联勾号图片。"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setText(str(text or ""))
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(22)

    def sizeHint(self):
        metrics = self.fontMetrics()
        return QSize(18 + 9 + metrics.horizontalAdvance(self.text()) + 6,
                     max(22, metrics.height() + 6))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        box = QRectF(1.0, (self.height() - 18) / 2.0, 18.0, 18.0)
        enabled = self.isEnabled()
        if self.isChecked():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(GREEN if enabled else "#9dc4b0"))
            painter.drawRoundedRect(box, 5, 5)
            pen = QPen(QColor("#ffffff"), 2.0)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            path = QPainterPath()
            path.moveTo(box.left() + 4.6, box.center().y() + 0.2)
            path.lineTo(box.left() + 7.6, box.center().y() + 3.2)
            path.lineTo(box.left() + 13.0, box.center().y() - 3.4)
            painter.drawPath(path)
        else:
            painter.setPen(QPen(QColor("#c6d0ca" if enabled else "#e0e6e2"), 1))
            painter.setBrush(QColor("#ffffff"))
            painter.drawRoundedRect(box, 5, 5)
        text = self.text()
        if text:
            painter.setPen(QColor(INK if enabled else "#a9b4ae"))
            painter.drawText(QRectF(28.0, 0.0, self.width() - 28.0, float(self.height())),
                             Qt.AlignLeft | Qt.AlignVCenter, text)



class ComboBox(QComboBox):
    """不可编辑的下拉框。

    边框和箭头自己画（要跟卡片同一套圆角），条目还是 QComboBox 的原生 popup。
    setText() 只改「显示出来的字」，不动条目——上层用它显示被省略号截断的来源名。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._display = ""
        self._placeholder = ""
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMaxVisibleItems(12)

    # —— 兼容旧控件库的那几个方法 ——

    def setText(self, text):
        self._display = str(text or "")
        self.update()

    def text(self):
        return self._display or self.currentText()

    def setPlaceholderText(self, text):
        self._placeholder = str(text or "")
        self.update()

    def placeholderText(self):
        return self._placeholder

    def setCurrentIndex(self, index):
        super().setCurrentIndex(index)
        self._display = ""
        self.update()

    def sizeHint(self):
        hint = super().sizeHint()
        return QSize(max(hint.width(), 120), max(34, hint.height()))

    def minimumSizeHint(self):
        # QComboBox 默认按「最宽的条目」报最小宽度，一条长来源名就能把整页顶出横向滚动条。
        # 这里的字是自己画的、超宽会省略号截断，所以最小宽度不必跟着条目走。
        return QSize(120, self.minimumHeight())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        focused = self.hasFocus()
        painter.setPen(QPen(QColor(GREEN if focused else BORDER), 1))
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(rect, 8, 8)

        text = self._display or self.currentText()
        metrics = self.fontMetrics()
        width = int(rect.width()) - 34
        painter.setPen(QColor(INK if text else "#9aa6a0"))
        painter.drawText(QRectF(11.0, rect.top(), float(width), rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         metrics.elidedText(text or self._placeholder, Qt.ElideRight, width))

        cx = rect.right() - 15
        cy = rect.center().y() + 1
        pen = QPen(QColor(MUTED), 1.4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(cx - 3.6, cy - 1.8)
        path.lineTo(cx, cy + 2.0)
        path.lineTo(cx + 3.6, cy - 1.8)
        painter.drawPath(path)


class EditableComboBox(QComboBox):
    """可编辑下拉框：模型 id 既能从列表里选，也能直接手打。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMaxVisibleItems(12)
        edit = self.lineEdit()
        if edit is not None:
            edit.setStyleSheet("QLineEdit { background: transparent; border: none; padding: 0; }")

    def text(self):
        return self.currentText()

    def setText(self, text):
        self.setEditText(str(text or ""))

    def clear(self):
        super().clear()
        self.setEditText("")

    def sizeHint(self):
        hint = super().sizeHint()
        return QSize(max(hint.width(), 160), max(34, hint.height()))


class LineEdit(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(34)


class PasswordLineEdit(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEchoMode(QLineEdit.Password)
        self.setMinimumHeight(34)


class PlainTextEdit(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)


def _button_args(args):
    """兼容这几种构造：(text) / (text, parent) / (icon, text) / (icon, text, parent)。"""
    icon, text, parent = None, "", None
    for arg in args:
        if isinstance(arg, QIcon):
            icon = arg
        elif isinstance(arg, QWidget):
            parent = arg
        elif arg is not None:
            text = str(arg)
    return icon, text, parent


class _BaseButton(QPushButton):
    def __init__(self, *args):
        icon, text, parent = _button_args(args)
        super().__init__(parent)
        if icon is not None and not icon.isNull():
            self.setIcon(icon)
            self.setIconSize(QSize(16, 16))
        self.setText(text)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(34)


class PushButton(_BaseButton):
    pass


class PrimaryPushButton(_BaseButton):
    def __init__(self, *args):
        super().__init__(*args)
        self.setProperty("variant", "primary")
        self.style().unpolish(self)
        self.style().polish(self)


class TransparentToolButton(QToolButton):
    def __init__(self, icon=None, parent=None):
        super().__init__(parent)
        if isinstance(icon, QIcon) and not icon.isNull():
            self.setIcon(icon)
        self.setIconSize(QSize(16, 16))
        self.setFixedSize(32, 32)
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoRaise(True)
        self.setProperty("variant", "transparent")


class _ScrollIndicator(QWidget):
    """浮在滚动区右上的一小条滚动位置指示（不吃鼠标）。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._rect = QRectF()

    def set_handle(self, rect):
        if rect != self._rect:
            self._rect = rect
            self.update()

    def paintEvent(self, event):
        if self._rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(190, 203, 195, 210))
        radius = self._rect.width() / 2.0
        painter.drawRoundedRect(self._rect, radius, radius)
        painter.end()


class ScrollArea(QScrollArea):
    """滚动区。

    竖滚动条不占布局宽度（原来的 Fluent 控件也是浮在内容上的细条）：滚动条本身
    始终隐藏但照常工作，位置改成在视口上浮一个 4px 的指示条。
    """

    _BAR_W = 4
    _BAR_MARGIN = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self._indicator = _ScrollIndicator(self)
        self._indicator.resize(self._BAR_W, 0)
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self._sync_indicator)
        bar.rangeChanged.connect(self._sync_indicator)

    def _sync_indicator(self, *_):
        bar = self.verticalScrollBar()
        span = bar.maximum() - bar.minimum()
        track_h = self.viewport().height() - 2 * self._BAR_MARGIN
        if span <= 0 or track_h <= 0:
            self._indicator.hide()
            return
        page = max(1, self.viewport().height())
        handle = max(28, int(track_h * page / float(page + span)))
        travel = track_h - handle
        pos = int(travel * (bar.value() - bar.minimum()) / float(span))
        self._indicator.setGeometry(self.width() - self._BAR_W - self._BAR_MARGIN,
                                    self._BAR_MARGIN + pos, self._BAR_W, handle)
        self._indicator.set_handle(QRectF(0, 0, self._BAR_W, handle))
        self._indicator.show()
        self._indicator.raise_()

    def wheelEvent(self, event):
        super().wheelEvent(event)
        self._sync_indicator()

    def _settle_layout(self):
        """让内容按 heightForWidth 撑到真实高度。

        QScrollArea 在 widgetResizable 下只会把内容拉到 viewport 高度，它不看
        heightForWidth：内容里全是换行标签时，第一帧就会把卡片压扁。这里按当前
        宽度算出应有高度，补到内容的最小高度上；宽度变化时会重算。
        """
        content = self.widget()
        if content is None:
            return
        layout = content.layout()
        if layout is not None:
            layout.activate()
        content.updateGeometry()
        # 内容比 viewport 宽时（设置页会横向溢出），按内容自己的宽度算高度才对
        width = max(self.viewport().width(), content.width())
        if width <= 0 or not content.hasHeightForWidth():
            content.setMinimumHeight(0)
            return
        needed = content.heightForWidth(width)
        needed = needed if needed > 0 else 0
        if needed != content.minimumHeight():
            content.setMinimumHeight(needed)
        # 滚动范围要等布局跑完才更新，所以下一轮事件循环再摆一次指示条
        self._sync_indicator()
        QTimer.singleShot(0, self._sync_indicator)

    def setWidget(self, widget):
        """内容换进来就盯着它的 LayoutRequest。

        换行标签的应有高度只有在「布局真的重排过一次」之后才算得准，而候选卡片是
        结果回来时才加进去的——那时候既没有 showEvent 也没有 resizeEvent，内容高度
        就停在旧值上，卡片会被拦腰截断。这里用事件过滤把「内容布局变了」接住。
        """
        old = self.widget()
        if old is not None:
            old.removeEventFilter(self)
        super().setWidget(widget)
        if widget is not None:
            widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.widget() and event.type() == QEvent.LayoutRequest:
            QTimer.singleShot(0, self._settle_layout)
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        self._settle_layout()
        QTimer.singleShot(0, self._settle_layout)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._settle_layout()


class SpinBox(QSpinBox):
    """数字输入框。

    上下箭头改成自绘：Qt 样式表里只要给 QSpinBox 加了圆角 + 内边距，原生箭头就会被
    内容矩形裁掉，只剩一条竖线。这里关掉原生按钮，自己画两个小箭头并接管点击。
    """

    _ARROW_W = 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(34)
        self.setButtonSymbols(QSpinBox.NoButtons)
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setStyleSheet("QSpinBox { padding: 0 %dpx 0 10px; }" % self._ARROW_W)
        self._hover = 0          # 0 无 / 1 上 / 2 下

    # 箭头区域
    def _arrow_rect(self, up):
        rect = self.rect().adjusted(0, 1, -1, -1)
        half = rect.height() // 2
        top = rect.top() if up else rect.top() + half
        return QRectF(rect.right() - self._ARROW_W, top, self._ARROW_W, half)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for up in (True, False):
            area = self._arrow_rect(up)
            hot = (self._hover == 1) if up else (self._hover == 2)
            color = QColor(GREEN if hot else MUTED)
            if not self.isEnabled():
                color = QColor("#b9c3bd")
            cx = area.center().x()
            cy = area.center().y()
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            path = QPainterPath()
            if up:
                path.moveTo(cx - 4, cy + 2)
                path.lineTo(cx + 4, cy + 2)
                path.lineTo(cx, cy - 3)
            else:
                path.moveTo(cx - 4, cy - 2)
                path.lineTo(cx + 4, cy - 2)
                path.lineTo(cx, cy + 3)
            path.closeSubpath()
            painter.drawPath(path)
        painter.end()

    def _hit(self, pos):
        if self._arrow_rect(True).contains(pos):
            return 1
        if self._arrow_rect(False).contains(pos):
            return 2
        return 0

    def mousePressEvent(self, event):
        hit = self._hit(event.position())
        if hit and event.button() == Qt.LeftButton:
            self.setValue(self.value() + (self.singleStep() if hit == 1 else -self.singleStep()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        hit = self._hit(event.position())
        if hit != self._hover:
            self._hover = hit
            self.setCursor(Qt.PointingHandCursor if hit else Qt.IBeamCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover:
            self._hover = 0
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        # 滚轮仍然按原生语义步进
        super().wheelEvent(event)


class SwitchButton(QCheckBox):
    """胶囊开关。

    checkedChanged 就是 toggled 的别名（blockSignals 一样能压住）；
    setOnText / setOffText 的文字画在开关右边，空字符串就只剩胶囊。
    """

    checkedChanged = Signal(bool)

    _TRACK_W = 42
    _TRACK_H = 22

    def __init__(self, *args):
        parent = None
        for arg in args:
            if isinstance(arg, QWidget):
                parent = arg
        super().__init__(parent)
        self._on_text = "开"
        self._off_text = "关"
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(self._TRACK_H)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.toggled.connect(self.checkedChanged.emit)

    def setOnText(self, text):
        self._on_text = str(text or "")
        self.updateGeometry()
        self.update()

    def setOffText(self, text):
        self._off_text = str(text or "")
        self.updateGeometry()
        self.update()

    def onText(self):
        return self._on_text

    def offText(self):
        return self._off_text

    def isChecked(self):
        return super().isChecked()

    def _label(self):
        return self._on_text if self.isChecked() else self._off_text

    def sizeHint(self):
        text = self._label()
        width = self._TRACK_W + 2
        if text:
            width += 8 + self.fontMetrics().horizontalAdvance(text)
        return QSize(width, self._TRACK_H)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        enabled = self.isEnabled()
        checked = self.isChecked()
        top = (self.height() - self._TRACK_H) / 2.0
        track = QRectF(1.0, top, float(self._TRACK_W), float(self._TRACK_H))
        if checked:
            color = QColor(GREEN if enabled else "#9dc4b0")
        else:
            color = QColor("#d7dfda" if enabled else "#e8edea")
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(track, self._TRACK_H / 2.0, self._TRACK_H / 2.0)

        diameter = 14.0
        x = track.right() - diameter - 4.0 if checked else track.left() + 4.0
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(x, track.top() + 4.0, diameter, diameter))

        text = self._label()
        if text:
            painter.setPen(QColor(INK if enabled else "#a9b4ae"))
            painter.drawText(QRectF(track.right() + 8.0, 0.0, self.width() - track.right() - 8.0,
                                    float(self.height())),
                             Qt.AlignLeft | Qt.AlignVCenter, text)


class IndeterminateProgressBar(QWidget):
    """细长的不确定进度条：一条来回跑的绿块。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(3)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.hide()

    def _tick(self):
        self._phase = (self._phase + 0.012) % 1.0
        self.update()

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        self._timer.stop()
        self._phase = 0.0
        self.update()

    def isRunning(self):
        return self._timer.isActive()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        radius = self.height() / 2.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#e6efe9"))
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        width = float(self.width())
        chunk = max(48.0, width * 0.32)
        x = -chunk + self._phase * (width + chunk)
        painter.setBrush(QColor(GREEN))
        painter.drawRoundedRect(QRectF(x, 0.0, chunk, float(self.height())), radius, radius)


class HyperlinkButton(QPushButton):
    """扁平的链接按钮：文字 + 可选图标，点了用系统浏览器打开 setUrl() 记下的地址。"""

    def __init__(self, icon=None, text="", parent=None):
        if isinstance(icon, QWidget) and parent is None:
            parent, icon = icon, None
        super().__init__(str(text or ""), parent)
        self._url = ""
        if isinstance(icon, QIcon) and not icon.isNull():
            self.setIcon(icon)
            self.setIconSize(QSize(14, 14))
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setProperty("variant", "link")
        self.clicked.connect(self._open)

    def setUrl(self, url):
        self._url = str(url or "")

    def url(self):
        return self._url

    def _open(self):
        if self._url:
            QDesktopServices.openUrl(QUrl(self._url))


# —— 图标：内联 SVG 现画，不依赖任何图标字体或资源包 ——

_SVG = {
    "EDIT": '<path d="M11.2 2.9 13.1 4.8 6.3 11.6 4 12l.4-2.3z" fill="{c}" stroke="{c}" '
            'stroke-width="1.1" stroke-linejoin="round"/>'
            '<path d="M3 13.6h10" fill="none" stroke="{c}" stroke-width="1.2" stroke-linecap="round"/>',
    "COPY": '<rect x="5.4" y="5.4" width="7.6" height="8.2" rx="1.6" fill="none" stroke="{c}" '
            'stroke-width="1.2"/>'
            '<path d="M3.6 10.4V4.4c0-.9.7-1.6 1.6-1.6h5.2" fill="none" stroke="{c}" '
            'stroke-width="1.2" stroke-linecap="round"/>',
    # 齿轮：24 格画好再缩到 16，齿形比拿放射线凑的更像齿轮
    "SETTING": '<g transform="scale(0.6667)" fill="none" stroke="{c}" stroke-width="2.0" '
               'stroke-linecap="round" stroke-linejoin="round">'
               '<circle cx="12" cy="12" r="3"/>'
               '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0'
               'l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2'
               'v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 '
               '0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 '
               '2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 '
               '2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 '
               '2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 '
               '0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1 '
               '-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></g>',
    "REMOVE": '<path d="M3.4 8h9.2" fill="none" stroke="{c}" stroke-width="1.5" '
              'stroke-linecap="round"/>',
    "MORE": '<circle cx="3.4" cy="8" r="1.15" fill="{c}"/><circle cx="8" cy="8" r="1.15" fill="{c}"/>'
            '<circle cx="12.6" cy="8" r="1.15" fill="{c}"/>',
    "CLOSE": '<path d="M4.2 4.2l7.6 7.6M11.8 4.2l-7.6 7.6" fill="none" stroke="{c}" '
             'stroke-width="1.4" stroke-linecap="round"/>',
    "HISTORY": '<path d="M8 4.2V8l2.6 1.6" fill="none" stroke="{c}" stroke-width="1.3" '
               'stroke-linecap="round" stroke-linejoin="round"/>'
               '<path d="M3.2 5.6A5.4 5.4 0 1 1 2.6 8" fill="none" stroke="{c}" '
               'stroke-width="1.3" stroke-linecap="round"/>'
               '<path d="M2.4 2.9v2.9h2.9" fill="none" stroke="{c}" stroke-width="1.3" '
               'stroke-linecap="round" stroke-linejoin="round"/>',
    "RETURN": '<path d="M6.6 3.6 3 7.2l3.6 3.6" fill="none" stroke="{c}" stroke-width="1.4" '
              'stroke-linecap="round" stroke-linejoin="round"/>'
              '<path d="M3.2 7.2h6.1c2.1 0 3.5 1.4 3.5 3.3v1.7" fill="none" stroke="{c}" '
              'stroke-width="1.4" stroke-linecap="round"/>',
}

_ICON_COLOR = "#4a5a52"
_ICON_SIZE = 16


def _svg_document(body, color):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">'
        + body.format(c=color)
        + "</svg>"
    )


def _render_icon(body, color, size=_ICON_SIZE):
    renderer = QSvgRenderer(QByteArray(_svg_document(body, color).encode("utf-8")))
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2.0)
    return pixmap


def _make_icon(name):
    """正常态用 #4a5a52；禁用态同形状但更淡，省得禁用按钮上的图标还是黑的。"""
    icon = QIcon()
    icon.addPixmap(_render_icon(_SVG[name], _ICON_COLOR), QIcon.Normal, QIcon.Off)
    icon.addPixmap(_render_icon(_SVG[name], _ICON_COLOR), QIcon.Active, QIcon.Off)
    icon.addPixmap(_render_icon(_SVG[name], "#b4bfb9"), QIcon.Disabled, QIcon.Off)
    return icon


class _IconsMeta(type):
    def __getattr__(cls, name):
        if name in _SVG:
            icon = cls.__dict__.get("_cache", {}).get(name)
            if icon is None:
                icon = _make_icon(name)
                cls._cache[name] = icon
            return icon
        raise AttributeError(name)


class Icons(metaclass=_IconsMeta):
    """顶掉原来的 FluentIcon：只留项目真正用到的八个。"""

    _cache = {}


# —— 全局样式：一次性 setStyleSheet 到 QApplication ——

_GLOBAL_QSS = """
QWidget {
    color: #24382d;
}
QLabel {
    background: transparent;
    color: #24382d;
}
QToolTip {
    background: #ffffff;
    color: #24382d;
    border: 1px solid #e3e9e5;
    border-radius: 6px;
    padding: 4px 8px;
}
QPushButton {
    background: #ffffff;
    color: #24382d;
    border: 1px solid #dfe6e1;
    border-radius: 8px;
    padding: 6px 12px;
}
QPushButton:hover {
    background: #f2f7f4;
}
QPushButton:pressed {
    background: #e9f2ec;
}
QPushButton:disabled {
    color: #a9b4ae;
    background: #f6f8f7;
    border-color: #e8ede9;
}
QPushButton[variant="primary"] {
    background: #18794e;
    color: #ffffff;
    border: 1px solid #18794e;
}
QPushButton[variant="primary"]:hover {
    background: #1a8757;
    border-color: #1a8757;
}
QPushButton[variant="primary"]:pressed {
    background: #146343;
    border-color: #146343;
}
QPushButton[variant="primary"]:disabled {
    background: #9dc4b0;
    border-color: #9dc4b0;
    color: #f3f8f5;
}
/* 分段按钮（设置页那一排「回复 / 采集 / 模型 / 记忆 / 自检」）：
   未选中是透明底，选中是绿底白字；不用 QTabBar，省一套自绘。 */
QPushButton[variant="seg"] {
    background: transparent;
    border: none;
    border-radius: 7px;
    padding: 2px 6px;
    color: #4b5c53;
    font-weight: 500;
}
QPushButton[variant="seg"]:hover {
    background: #e3ebe6;
    color: #24382d;
}
QPushButton[variant="seg"]:checked {
    background: #ffffff;
    color: #18794e;
    font-weight: 600;
}
QPushButton[variant="seg"]:checked:hover {
    background: #ffffff;
}
QPushButton[variant="link"] {
    background: transparent;
    border: none;
    color: #18794e;
    padding: 2px 4px;
}
QPushButton[variant="link"]:hover {
    color: #1a8757;
}
QToolButton {
    background: transparent;
    border: none;
    border-radius: 8px;
}
QToolButton:hover {
    background: #eef4f0;
}
QToolButton:pressed {
    background: #e4ece7;
}
QLineEdit {
    background: #ffffff;
    color: #24382d;
    border: 1px solid #e3e9e5;
    border-radius: 8px;
    padding: 0 10px;
    selection-background-color: #18794e;
    selection-color: #ffffff;
}
/* 圆角 + 内边距会把原生箭头裁掉，所以 SpinBox 关掉原生按钮、自己画箭头并留出右侧位置 */
QSpinBox {
    background: #ffffff;
    color: #24382d;
    border: 1px solid #e3e9e5;
    border-radius: 8px;
    padding: 0 22px 0 10px;
    selection-background-color: #18794e;
    selection-color: #ffffff;
}
QLineEdit:focus, QSpinBox:focus {
    border-color: #18794e;
}
QLineEdit:disabled, QSpinBox:disabled {
    color: #a9b4ae;
    background: #f6f8f7;
}
QPlainTextEdit {
    background: #ffffff;
    color: #24382d;
    border: 1px solid #e3e9e5;
    border-radius: 8px;
    padding: 4px 6px;
    selection-background-color: #18794e;
    selection-color: #ffffff;
}
QPlainTextEdit:focus {
    border-color: #18794e;
}
QComboBox {
    background: transparent;
    border: none;
    padding: 0;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    color: #24382d;
    border: 1px solid #e3e9e5;
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: #edf7f0;
    selection-color: #18794e;
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px 2px 2px 0;
}
QScrollBar::handle:vertical {
    background: #d5ded8;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #bcc9c2;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
}
QScrollBar::handle:horizontal {
    background: #d5ded8;
    border-radius: 4px;
    min-width: 28px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QMenu {
    background: #ffffff;
    border: 1px solid #e3e9e5;
    border-radius: 8px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 22px 6px 14px;
    border-radius: 6px;
}
QMenu::item:selected {
    background: #edf7f0;
    color: #18794e;
}
"""

_APPLIED = []


def apply_theme(app=None):
    """把全局样式和默认字体装到 QApplication 上（重复调用只生效一次）。"""
    from PySide6.QtWidgets import QApplication

    app = app or QApplication.instance()
    if app is None:
        return
    font = QFont(app.font())
    font.setFamilies(["Segoe UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC"])
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(_GLOBAL_QSS)
    if app not in _APPLIED:
        _APPLIED.append(app)
