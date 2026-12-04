# -*- coding: utf-8 -*-
"""浅色置顶回复助手：回复建议和独立设置页。发送始终由用户在聊天窗口里确认。"""
import json
import os
import platform
import threading
import time
from datetime import datetime
from types import SimpleNamespace

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QMenu, QMessageBox,
    QPlainTextEdit,
    QSizeGrip, QSizePolicy, QStackedWidget, QSystemTrayIcon, QTabBar, QVBoxLayout, QWidget,
)
from app.ui import (
    BodyLabel, CardWidget, ComboBox, EditableComboBox, IndeterminateProgressBar, LineEdit,
    PasswordLineEdit, PrimaryPushButton, PushButton, ScrollArea, SpinBox, SwitchButton,
    TransparentToolButton, apply_theme, setCustomStyleSheet, setFont,
)
from app.ui import Icons as FIF
from app.ui import PlainTextEdit as RichTextEdit

from app import (capture, device, diagnostics, drafts, focus, hotkey, icon, logbook, profiles,
                 settings, single, startup, verify)
from app.version import VERSION
from core import model_list, providers

_LOG_LINES = 300
_MUTED = "#68776f"
_GREEN = "#18794e"
_REPO_URL = "https://github.com/xuezhilong0219-create/multichat-ai"
# 自检栏的「常见问题」：都是这一版真会遇到、且本地能自己解决的四种。
# 不写「请联系客服」——没有客服，也没有服务端；能查的只有这台机器。
_TROUBLES = (
    ("它一直说找不到聊天窗口",
     "先确认聊天窗口没有最小化。微信要开着主窗口（QQ 是 QQNT 主面板内嵌的聊天，"
     "TT语音要 PC 主窗口的右侧聊天面板）；独立弹出的聊天窗口暂不支持。"
     "窗口开着还找不到，去「采集」栏把目标聊天应用选对，再点一次「检查一遍」。"),
    ("有回复，但「填入草稿」点不动",
     "填入需要目标应用当前正开着那个会话。你在助手顶部的会话下拉里翻了别的记录时，"
     "按钮会变灰——这是防止把话填进另一个人的输入框。切回目标应用的那个会话就能填。"),
    ("填进去了，但位置偏了",
     "「采集」栏的「填入位置」按 100% 缩放标定。系统缩放改成 125% / 150%，"
     "或者聊天软件自己调过界面大小，就要重新校准一次：点「用鼠标位置校准」，"
     "3 秒内把鼠标移到输入框的文字区。"),
    ("接口报 401 / 402 / 404",
     "401 是密钥被拒（复制时多带了空格，或者这把 key 不属于这个来源）；"
     "402 是余额；404 是接口地址或模型 id 写错。改完点「检查一遍」，"
     "「接口连通」那行会真的去要一次模型名单。"),
)
_RELATIONSHIPS = [
    ("恋人", "romantic partners"), ("朋友", "friends"), ("同事", "colleagues"),
    ("家人", "family"), ("自定义", None),
]


def _fit_wrapped(widget):
    """按当前宽度把自动换行的标签撑到它真正需要的高度。

    Qt 的布局对 heightForWidth 只按 sizeHint 宽度算一次；窗口变窄后换行变多，
    布局不会回头补高度，最后一行就被切掉（320px 的核对页实测少 10px）。
    对话框没有 ScrollArea 兜底，得在 resize 时自己量一遍。
    """
    for label in widget.findChildren(BodyLabel):
        if not label.wordWrap() or not label.isVisibleTo(widget):
            continue
        need = label.heightForWidth(label.width())
        if need > 0 and label.minimumHeight() != need:
            label.setMinimumHeight(need)


class _FitDialog(QDialog):
    """对话框基类：宽度一变就把换行标签重新量一遍。

    对话框没有 ScrollArea 兜底，Qt 又只在 sizeHint 宽度上算一次 heightForWidth：
    窗口窄下来后换行变多，最后一行会被切掉（300px 的快捷键说明实测少 12px）。
    延后一拍再量——resizeEvent 里子控件还没拿到最终宽度。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fit_pending = False

    def _queue_fit(self):
        if self._fit_pending:
            return
        self._fit_pending = True
        QTimer.singleShot(0, self._run_fit)

    def _run_fit(self):
        self._fit_pending = False
        _fit_wrapped(self)

    def showEvent(self, event):
        super().showEvent(event)
        self._queue_fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._queue_fit()


def _dialog_size(win, width=460, height=520):
    """对话框开多大：宽度跟主窗走，高度不超过屏幕可用区域。

    助手常年是个 320~440 宽的窄条贴在聊天窗口边上，写死 600x650 的对话框在窄屏上
    比主窗宽一倍，边缘直接推出屏幕——用户看不到「关闭」，只能按 Esc 碰运气。
    """
    width = max(300, min(int(win.width()) if win is not None else width, width))
    screen = win.screen() if win is not None else QApplication.primaryScreen()
    avail = screen.availableGeometry() if screen is not None else None
    if avail is not None:
        height = min(height, max(240, avail.height() - 80))
    return width, height


def _settle_dialog(dialog, width, height):
    """先按算好的尺寸开，再按内容的真实最小高度兜底。

    窄窗口里同一段说明会多折几行，写死的高度装不下——Qt 不会因此报错，它只是把最后
    一段话压掉（320px 的「关于」实测底部两行被切）。这里量一遍最小高度，不够就撑高，
    但不超过屏幕可用区域，免得对话框高到看不见按钮。
    """
    dialog.resize(width, height)
    layout = dialog.layout()
    if layout is not None:
        layout.activate()
    need = dialog.minimumSizeHint().height()
    screen = dialog.screen() or QApplication.primaryScreen()
    avail = screen.availableGeometry().height() if screen is not None else height
    dialog.resize(width, max(height, min(need, max(240, avail - 80))))


def _dialog_body(dialog, spacing=10):
    """对话框统一的留白与间距：四个对话框以前各写一套，窄屏下边距还不一样。"""
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(18, 16, 18, 14)
    layout.setSpacing(spacing)
    return layout


def _label(text="", size=14, color=None, bold=False, parent=None):
    label = BodyLabel(text, parent)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    setFont(label, size, QFont.DemiBold if bold else QFont.Normal)
    if color:
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(label, qss, qss)
    return label


def _note(note):
    """把「理由 / 代价」拼成两行；缺哪行就不写哪行，都没就返回空串（退回问模型）。"""
    if not note:
        return ""
    parts = [f"{name} · {str(note.get(key) or '').strip()}"
             for key, name in (("reason", "理由"), ("tradeoff", "代价"))
             if str(note.get(key) or "").strip()]
    return "\n".join(parts)


def _tool(icon, title, callback, parent=None):
    button = TransparentToolButton(icon, parent)
    button.setFixedSize(32, 32)
    button.setToolTip(title)
    button.setAccessibleName(title)
    button.clicked.connect(callback)
    return button


class _Surface(CardWidget):
    def __init__(self, parent=None, accent=False):
        self.accent = accent
        super().__init__(parent)
        self.setBorderRadius(12)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def _normalBackgroundColor(self):
        return QColor("#edf7f0" if self.accent else "#ffffff")


class _Fetched(QObject):
    """取模型列表的后台线程 → 主线程：哪一组（SimpleNamespace）、取回来的模型 id、失败原因（成功是空串）。
    Qt 不让跨线程碰控件，信号是跨线程唯一干净的路。"""
    done = Signal(object, list, str)


class _Probed(QObject):
    """自检里那条要联网的检查，回到主线程再画。"""
    done = Signal(object)


class _TitleBar(QWidget):
    """只有标题栏可拖动，选择正文或按按钮不会意外移动窗口。"""
    def __init__(self, parent):
        super().__init__(parent)
        self._drag = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.window().pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag is not None and event.buttons() & Qt.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        super().mouseReleaseEvent(event)


class _MainWindow(QWidget):
    """窗口大小变了就叫 Overlay 重新排布；断点没跨过时 _relayout 自己不做事，这里不用防抖。

    关闭事件必须转交给 Overlay：现在点 × 只是「先别挡着我」，真正退出走托盘菜单。
    """
    def __init__(self, owner, relayout):
        super().__init__()
        self._owner = owner
        self._relayout = relayout

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout(event.size().width(), event.size().height())

    def closeEvent(self, event):
        if self._owner is not None and not self._owner.closeEvent():
            event.ignore()
            return
        super().closeEvent(event)


class _ReplyCard(_Surface):
    def __init__(self, owner, index, recommended=False, number=1, score=None, note=None):
        super().__init__(accent=recommended)
        box = QVBoxLayout(self)
        self.box = box
        box.setSpacing(10)
        top = QHBoxLayout()
        label = "推荐回复" if recommended else f"备选 {number}"
        if score is not None:
            label += f" · 相对权重 {round(score * 100)}%"
        top.addWidget(_label(label, 12, _GREEN if recommended else _MUTED, True))
        self.editButton = _tool(FIF.EDIT, "改一下再填", lambda: owner._edit(index), self)
        self.editButton.setFixedSize(24, 24)
        top.addWidget(self.editButton)
        self.copyButton = _tool(FIF.COPY, "复制这条回复", lambda: owner._copy(index), self)
        self.copyButton.setFixedSize(24, 24)
        top.addWidget(self.copyButton)
        box.addLayout(top)
        self.text = _label(owner.cands[index], 15)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.text)
        # 模型在生成候选时已经说明过理由和代价，直接摊开就行；没有才回头问一次模型。
        self._note_text = _note(note)
        self._note_open = False
        self.noteLabel = _label("", 12, _MUTED)
        self.noteLabel.hide()
        box.addWidget(self.noteLabel)
        bottom = QHBoxLayout()
        self.reasonButton = PushButton("为什么这样回", self)
        self.reasonButton.clicked.connect(lambda: self._toggle_note(owner, index))
        bottom.addWidget(self.reasonButton)
        bottom.addStretch(1)
        self.fillButton = (PrimaryPushButton if recommended else PushButton)("填入草稿", self)
        self.fillButton.setAccessibleName(f"把{'推荐回复' if recommended else f'备选 {number}'}填进聊天输入框")
        self.fillButton.clicked.connect(lambda: owner._fill(index))
        bottom.addWidget(self.fillButton)
        box.addLayout(bottom)
        self.set_compact(owner._compact)

    def _toggle_note(self, owner, index):
        if not self._note_text:
            owner._explain(index)
            return
        self._note_open = not self._note_open
        self.noteLabel.setText(self._note_text)
        self.noteLabel.setVisible(self._note_open)
        self.reasonButton.setText("收起理由" if self._note_open else "为什么这样回")

    def set_available(self, enabled):
        self.fillButton.setEnabled(enabled)
        self.copyButton.setEnabled(enabled)
        self.editButton.setEnabled(enabled)
        self.reasonButton.setEnabled(enabled)

    def set_compact(self, compact):
        self.box.setContentsMargins(12, 8, 12, 8) if compact else self.box.setContentsMargins(16, 12, 16, 12)
        self.fillButton.setMinimumWidth(80 if compact else 100)


class Overlay:
    def __init__(self, on_fill, on_toggle_capture=None, result_of=None,
                 on_toggle_debug=None, on_manual_analyze=None, on_details=None, on_rewrite=None,
                 on_settings_saved=None, on_explain=None, on_retry=None, on_rescan=None,
                 on_clear_chat=None, on_quit=None, on_cancel=None, probes=None,
                 on_pause=None, on_resume=None, on_calibrate=None):
        """result_of(会话名) → 那个会话上次的结果或 None；切着看别的会话时用它把旧结果放回来。
        on_toggle_debug(开不开) → 开关调试视图那个独立窗口。
        on_quit() → 真正退出（收采集子进程）；不给就退化成直接关窗口。
        on_calibrate(app) → 读当前鼠标位置换算成 (side, drop)；只有 main.py 拿得到窗口和消息区。"""
        self.app = QApplication.instance() or QApplication([])
        apply_theme(self.app)
        self.on_fill = on_fill
        self.on_toggle_capture = on_toggle_capture
        self.on_toggle_debug = on_toggle_debug
        self.on_manual_analyze = on_manual_analyze
        self.on_details = on_details
        self.on_rewrite = on_rewrite
        self.on_settings_saved = on_settings_saved
        self.on_explain = on_explain
        self.on_retry = on_retry
        self.on_rescan = on_rescan
        self.on_clear_chat = on_clear_chat
        self.on_cancel = on_cancel
        self.on_quit = on_quit
        # on_pause(分钟) / on_resume() → 专注时段；0 分钟 = 直到手动恢复。
        # 采集与模型调用都在父进程手里，这里只负责发号施令和显示状态。
        self.on_pause = on_pause
        self.on_resume = on_resume
        self.on_calibrate = on_calibrate
        self._paused = False
        self._pause_until = None
        self._pause_text = ""
        # 采集停着但不是用户关的：目标应用没开，父进程正在等它出现。
        # 和 _paused 分开记，因为两者要用户做的事完全不同（一个等应用，一个等倒计时）。
        self._waiting_app = ""
        # 「前往设置」按钮该落到哪一栏（0 回复 / 1 采集 / 2 模型 / 3 记忆 / 4 自检）。
        # 分析因为缺配置失败时由 show_setup_needed() 改，保存成功或拿到结果后清掉。
        self._setup_section = 2
        self._setup_needed = None  # 非 None = 空态卡正在说「还差一步设置」，值是栏位
        self._unread = 0  # 托盘上「有几条还没看」的角标信息，只看内存
        self.probes = probes  # 自检要用：采集窗口在不在、子进程在不在跑、本机 OCR 依赖装没装
        self._check_rows = []
        self._probed = _Probed()
        self._probed.done.connect(self._checks_done)
        self._tray = None
        self._force_quit = False  # 只有托盘菜单/标题栏下拉里的「退出」才把它置真
        self._hotkey = None
        self._hotkey_error = ""
        self._drafts = drafts.DraftBook()  # 每个会话上次填的草稿，只放内存
        self._busy_started = None
        self._stage = "正在整理回复"
        self._session_mode = "idle"  # idle / ready / phone_only / empty / media
        self._session_title = ""
        self._session_modes = {}  # {会话名: 该会话最后一次采集状态}，浏览旧会话时不能串状态
        # 统一核心判定「对方已明确拒绝」时会给零候选；这不是失败，得让用户看出来。
        self._boundary = ""
        self.result_of = result_of
        self.cands = []
        self.cards = []
        self._busy = False
        self._current = False
        self._reviewed = False  # 这一屏有没有「已核对过原话」的结果；详细分析/改写要靠它
        self._compact = None  # 断点模式：None 保证 _relayout 第一次调用必定生效
        self._pageLayouts = []
        self._hintLabels = []
        self._buttonRows = []  # [(QBoxLayout, 按钮们)]：窄宽度下要改横排/竖排
        self._switchRows = []  # [(QBoxLayout, 说明标签, 开关)]：窄宽度下改成上下两行
        self._fieldRows = []  # [(QBoxLayout, 输入框, 按钮)]：窄宽度下按钮换到下一行
        self.feeds = {}  # {会话名: [排好版的记录]}
        self.counts = {}  # {会话名: 消息条数}
        self.hers = {}  # {会话名: 对方最近一句}
        self._chat = ""  # 目标应用当前开着的会话
        self._shown = ""  # 界面上正在看的会话（浏览时和上面不一样）
        self.win = _MainWindow(self, self._relayout)
        self.win.setObjectName("assistantWindow")
        self.win.setWindowTitle("MultiChat AI · Windows")
        self.win.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        # 打包后不设图标，任务栏和 Alt+Tab 上就是一个默认空白页；托盘和 exe 复用同一份
        self._app_icon = QIcon(icon.path()) if icon.path() else QIcon()
        if not self._app_icon.isNull():
            self.win.setWindowIcon(self._app_icon)
            self.app.setWindowIcon(self._app_icon)
        self.win.setStyleSheet(
            "QWidget#assistantWindow { background: #f5f7f6; border: 1px solid #dce3de; border-radius: 14px; }"
        )
        self.win.setMinimumWidth(320)
        self.win.setMaximumWidth(640)
        outer = QVBoxLayout(self.win)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        header = _TitleBar(self.win)
        title = QHBoxLayout(header)
        title.setContentsMargins(18, 12, 10, 10)
        title.setSpacing(6)
        self._titleLayout = title
        self._nameLabel = _label("MultiChat", 20, "#233c2f", True)
        self._nameLabel.setFixedWidth(96)
        self._nameLabel.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(self._nameLabel)
        self.subtitle = _label("AI", 12, _MUTED)
        self.subtitle.setAttribute(Qt.WA_TransparentForMouseEvents)
        title.addWidget(self.subtitle, 1)
        self.captureSwitch = SwitchButton(header)
        self.captureSwitch.setOnText("采集中")
        self.captureSwitch.setOffText("已暂停")
        self.captureSwitch.setToolTip("开启或暂停采集（目标应用在设置里选）")
        self.captureSwitch.setAccessibleName("开启或暂停采集")
        self.captureSwitch.setChecked(True)
        self.captureSwitch.checkedChanged.connect(self._capture_toggled)
        title.addWidget(self.captureSwitch)
        self.settingsButton = _tool(FIF.SETTING, "设置", self.open_settings, header)
        title.addWidget(self.settingsButton)
        title.addWidget(_tool(FIF.REMOVE, "最小化", self.win.showMinimized, header))
        # 关闭不再等于退出：用户点 × 通常是「先别挡着我」，不是「我要卸载你」。
        # 真正的退出放在托盘菜单和这个下拉里，两处都能找到，不会变成关不掉的后台进程。
        self.moreButton = _tool(FIF.MORE, "更多（隐藏到托盘 / 退出）", self._show_more_menu, header)
        self.moreButton.setToolTip("更多：隐藏到托盘，或退出程序")
        title.addWidget(self.moreButton)
        title.addWidget(_tool(FIF.CLOSE, "隐藏到托盘（右键托盘图标可退出）", self.hide_to_tray, header))
        outer.addWidget(header)
        self.pages = QStackedWidget(self.win)
        outer.addWidget(self.pages, 1)
        self._build_home()
        self._build_settings()
        self._elapsed_timer = QTimer(self.win)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)
        self._elapsed_timer.start()
        footer = QHBoxLayout()
        footer.setContentsMargins(20, 9, 8, 8)
        footer.addWidget(_label(f"仅填入输入框 · 发送由你确认 · v{VERSION}", 11, _MUTED), 1)
        grip = QSizeGrip(self.win)
        grip.setFixedSize(16, 16)
        footer.addWidget(grip, 0, Qt.AlignBottom)
        outer.addLayout(footer)
        areas = self._screen_areas()
        primary = self._primary_index()
        main = areas[primary] if areas else (0, 0, 1280, 800)
        saved = settings.window_rect()
        # 落点跟主屏走；保存过的位置只要还能看见就沿用，看不见就收回到可见范围里。
        x, y, w, h = device.place(areas, (min(440, main[2] - 32), min(820, main[3] - 48)),
                                  saved=saved, primary=primary)
        self.win.setMinimumHeight(min(device.MIN_H, main[3] - 32))
        self.win.resize(w, h)
        self.win.move(x, y)
        self._relayout(self.win.width(), self.win.height())  # resizeEvent 补不到构造时这一次
        self._remember_rect()
        self._install_tray()
        self._install_hotkey()
        self._install_shortcuts()
        # 第二次双击图标时，新进程会把唤醒消息发过来，这里接住并把窗口亮出来
        self._wake = single.watch(self.app, self.reveal)
        self.win.setStatusTip("")  # 无边框窗口不需要状态栏提示，省掉一次无谓的布局
        self.set_status("等待新消息" if settings.has_key() else "需要配置模型",
                        "idle" if settings.has_key() else "warning")
        self.win.show()

    # ---- 屏幕、托盘、热键 ----------------------------------------------------

    def _screen_areas(self):
        """所有屏幕的可用区域（去掉任务栏），转成 (x, y, w, h) 元组交给 device 算落点。

        只用 primaryScreen 是老代码的坑：用户在副屏聊天时，助手会弹到主屏去，
        副屏上反而什么都没有。
        """
        rows = []
        for screen in self.app.screens():
            geo = screen.availableGeometry()
            rows.append((geo.x(), geo.y(), geo.width(), geo.height()))
        return rows or [(0, 0, 1280, 800)]

    def _screen_names(self):
        """和 _screen_areas 一一对应的设备名（`\\\\.\\DISPLAY1`）；顺序必须同源。"""
        return [screen.name() for screen in self.app.screens()]

    def _primary_index(self):
        primary = self.app.primaryScreen()
        if primary is None:
            return 0
        geo = primary.availableGeometry()
        for index, row in enumerate(self._screen_areas()):
            if row[:2] == (geo.x(), geo.y()):
                return index
        return 0

    def _remember_rect(self):
        """记住窗口位置；只在这次真的移动过之后写，避免拖一下写一次文件。"""
        geo = self.win.frameGeometry()
        rect = (geo.x(), geo.y(), geo.width(), geo.height())
        if rect != getattr(self, "_last_rect", None):
            self._last_rect = rect
            settings.remember_window_rect(rect)

    def place_near_target(self, rect=None, hwnd=None):
        """采集进程读到了目标应用窗口的位置：把助手挪到同一块屏幕上。

        只在「聊天窗口换到另一块屏」时才动。同一块屏上用户自己拖好的位置必须保住，
        否则每挪一次聊天窗口，助手就跳回右上角，比不跟随更烦人。

        定位优先用「窗口在哪块显示器」这个事实（MonitorFromWindow → 设备名 → QScreen），
        而不是拿物理像素猜缩放：混合缩放时各屏倍率和原点都不同，猜倍率会在某些摆位上
        把窗口送到另一块屏。设备名查不到时才退回坐标折算（单屏、老系统、远程会话）。
        rect 是采集子进程给的**物理像素边界**（左、上、右、下）。
        """
        areas = self._screen_areas()
        if not areas:
            return
        box = None
        there = None
        if hwnd:
            try:
                there = device.index_by_name(self._screen_names(), capture.monitor_name(hwnd))
            except Exception:
                there = None
        if there is None:
            box = device.fit_target(areas, rect)
            if box is None:
                return
            there = device.screen_of(areas, (box[0] + box[2] // 2, box[1] + box[3] // 2))
            if there is None:
                there = device.nearest(areas, box)
        here = device.screen_of(areas, (self.win.x() + self.win.width() // 2,
                                        self.win.y() + self.win.height() // 2))
        if here is not None and here == there:
            return  # 已经在一块屏上，不打扰
        x, y, w, h = device.place(areas, (self.win.width(), self.win.height()),
                                  anchor=box, primary=there)
        if (x, y) != (self.win.x(), self.win.y()):
            self.win.move(x, y)
        if (w, h) != (self.win.width(), self.win.height()):
            self.win.resize(w, h)
        self._remember_rect()

    def _tray_icon(self) -> QIcon:
        """优先用 assets/icon.ico（和 exe、任务栏同一张）；文件缺失时现画一个，不让托盘空着。"""
        if not self._app_icon.isNull():
            return self._app_icon
        pixmap = QPixmap(64, 64)
        pixmap.fill(QColor(0, 0, 0, 0))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(_GREEN))
        painter.setPen(QColor(0, 0, 0, 0))
        painter.drawRoundedRect(4, 4, 56, 56, 18, 18)
        painter.setPen(QColor("#ffffff"))
        font = QFont()
        font.setPixelSize(34)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignCenter, "M")
        painter.end()
        return QIcon(pixmap)

    def _install_tray(self):
        """托盘图标：关闭 = 隐藏到托盘，右键能退出。系统没有托盘时安静地退化成「关闭 = 退出」。"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            return  # 离屏测试、远程会话、精简桌面都会走到这里，此时不留后台进程
        tray = QSystemTrayIcon(self._tray_icon(), self.win)
        tray.setToolTip("MultiChat AI · 点一下显示/隐藏")
        menu = QMenu(self.win)
        # 每次弹出前重建：暂停剩多久、有没有新建议这类信息必须当场算，
        # 建一次就定死的话，用户看到的永远是几分钟前的状态。
        menu.aboutToShow.connect(self._fill_tray_menu)
        self._tray_menu = menu
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.show()
        self._tray = tray
        self._update_tray_tip()

    def _fill_tray_menu(self):
        """托盘右键菜单：显示/隐藏、暂停分析、呼出方式、诊断、退出。

        暂停放在这里而不是只放设置页：用户想安静一会儿的时候，右键托盘是最短的那条路。
        """
        menu = getattr(self, "_tray_menu", None)
        if menu is None:
            return
        menu.clear()
        menu.addAction("显示/隐藏", self.toggle_window)
        menu.addSeparator()
        if self._paused:
            resume = menu.addAction(focus.button_text(True, time.time(), self._pause_until),
                                    self._resume_clicked)
            resume.setToolTip("立刻恢复采集和自动生成")
        else:
            pause = menu.addMenu("暂停分析")
            pause.setToolTip("暂停期间不采集、不调模型；到点自动接上")
            pause.addAction("30 分钟", lambda: self._pause_clicked(30))
            pause.addAction("1 小时", lambda: self._pause_clicked(60))
            pause.addAction("直到我手动恢复", lambda: self._pause_clicked(0))
        menu.addSeparator()
        hotkey_text = settings.hotkey_spec() if settings.hotkey_enabled() else ""
        hint = menu.addAction(f"呼出快捷键：{hotkey_text}" if hotkey_text else "呼出快捷键：未启用")
        hint.setEnabled(False)
        menu.addSeparator()
        menu.addAction("诊断信息…", self._show_diagnostics)
        menu.addAction("关于 MultiChat AI…", self._show_about)
        menu.addSeparator()
        quit_action = menu.addAction("退出 MultiChat AI")
        quit_action.triggered.connect(self.quit_app)

    def _pause_clicked(self, minutes):
        if self.on_pause:
            self.on_pause(minutes)

    def _resume_clicked(self):
        if self.on_resume:
            self.on_resume()

    def _pause_toggle(self):
        """设置页那个按钮：没暂停就开始 30 分钟，暂停中就是立刻恢复。"""
        if self._paused:
            self._resume_clicked()
        else:
            self._pause_clicked(30)

    def _show_message(self, title, body):
        """托盘气泡。没有托盘就什么都不做：宁可不提醒，也不要弹一个抢焦点的自绘窗。"""
        if self._tray is None:
            return
        self._tray.showMessage(title, body, QSystemTrayIcon.Information, 5000)

    def notify_ready(self, count, chat=""):
        """候选生成好了，但用户可能正在别处打字。

        规则：只在「窗口没在眼前」时打扰（隐藏、最小化、或焦点不在助手）；
        窗口开着且是当前窗口时不弹，用户自己就看得到卡片。
        气泡里只写「哪个会话、几条候选」，不写候选原文——系统通知会进通知中心，
        把聊天内容带出这台机器，和「不落盘完整聊天」的承诺冲突。
        """
        count = int(count or 0)
        if self._foreground():
            return  # 就在眼前，用户自己看得见，不该留一个假的「未读」角标
        if count > 0:
            self._unread = max(self._unread, count)
            self._update_tray_tip()
        if not settings.notify_ready():
            return
        where = f"「{chat}」" if chat and chat != self._shown else ""
        body = (f"{where}的候选已生成 {count} 条，点托盘图标查看。" if count
                else f"{where}这一轮刻意没生成回复，点托盘图标看看原因。")
        self._show_message("新回复建议", body)
        if self.win.isVisible():
            # 窗口看得见但没焦点：闪任务栏按钮，用户回来时它自己停
            self.app.alert(self.win, 0)

    def notify_failure(self, text):
        """这一轮失败了。窗口在眼前时状态栏已经写着，不用再弹一次。"""
        if not settings.notify_ready() or self._foreground():
            return
        self._show_message("这一轮没成功", str(text or "").strip()[:90] or "打开助手看看原因")

    def _foreground(self):
        """助手此刻是否就在用户眼前（可见且是当前窗口）。"""
        try:
            return self.win.isVisible() and self.win.isActiveWindow() and not self.win.isMinimized()
        except (RuntimeError, AttributeError):
            return False

    def set_pause(self, paused, until=None):
        """父进程告诉我们「进入/退出专注时段」。只改显示，不动采集（那是父进程的事）。"""
        self._paused = bool(paused)
        self._pause_until = until
        self._refresh_pause_ui()
        # 暂停按钮变了，空态卡片也得跟着换：专注时开关可能还拨在「采集中」（暂停是另一层），
        # 卡片却停在暂停前那句话上，就成了三处各说各的。只有空态可见时才值得重排。
        if not self.cands and not self._busy:
            self._capture_text(self.captureSwitch.isChecked(), self._waiting_app)

    def set_pause_remaining(self, now):
        """倒计时刷新：只在文案真的变了的时候重画，避免每秒改一次按钮宽度。"""
        if not self._paused:
            return
        self._refresh_pause_ui(now)

    def _refresh_pause_ui(self, now=None):
        now = time.time() if now is None else now
        text = focus.button_text(self._paused, now, self._pause_until)
        if text != self._pause_text:
            self._pause_text = text
            self.pauseButton.setText(text)
            self.pauseButton.setToolTip(focus.summary(now, self._pause_until) if self._paused
                                        else "暂停期间不采集、不调模型；到点自动接上")
            # 只在文案真的变了的时候刷托盘提示：这行会被每秒调用，别把工具提示当重绘用
            self._update_tray_tip()

    def _update_tray_tip(self):
        """托盘悬停提示：一眼看出「在看哪个会话 / 有没有新建议 / 是不是暂停了」。"""
        if self._tray is None:
            return
        parts = ["MultiChat AI"]
        if self._shown:
            parts.append(self._shown)
        if self._paused:
            parts.append("已暂停")
        if self._unread:
            parts.append(f"{self._unread} 条新建议")
        self._tray.setToolTip(" · ".join(parts))

    def _tray_activated(self, reason):
        """单击/双击托盘图标切换显示；右键只弹菜单。"""
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.toggle_window()

    def _show_more_menu(self):
        """标题栏「更多」：和托盘菜单同义，防止托盘图标被系统折叠后用户找不到退出。"""
        menu = QMenu(self.win)
        menu.addAction("隐藏到托盘" if self._tray else "隐藏窗口", self.hide_to_tray)
        spec = settings.hotkey_spec() if settings.hotkey_enabled() else ""
        hint = menu.addAction(f"呼出快捷键：{spec}" if spec else "呼出快捷键：未启用")
        hint.setEnabled(False)
        menu.addAction("键盘快捷键…", self._show_shortcuts)
        menu.addSeparator()
        # 暂停也要能从标题栏进：托盘图标被系统折叠时，这是唯一看得见的入口
        if self._paused:
            menu.addAction(focus.button_text(True, time.time(), self._pause_until),
                           self._resume_clicked)
        else:
            pause = menu.addMenu("暂停分析")
            pause.addAction("30 分钟", lambda: self._pause_clicked(30))
            pause.addAction("1 小时", lambda: self._pause_clicked(60))
            pause.addAction("直到我手动恢复", lambda: self._pause_clicked(0))
        menu.addSeparator()
        menu.addAction("诊断信息…", self._show_diagnostics)
        menu.addAction("关于 MultiChat AI…", self._show_about)
        menu.addSeparator()
        menu.addAction("退出 MultiChat AI", self.quit_app)
        menu.exec(self.moreButton.mapToGlobal(self.moreButton.rect().bottomLeft()))

    # —— 键盘：不碰鼠标也能看完一轮 ——
    SHORTCUTS = (
        ("Esc", "在设置页返回；在首页收起窗口（进托盘）"),
        ("Ctrl+1 / Ctrl+2 / Ctrl+3", "把第 N 条回复填进聊天输入框"),
        ("Alt+1 / Alt+2 / Alt+3", "复制第 N 条回复"),
        ("Ctrl+R", "重新核对原文并分析"),
        ("Ctrl+D", "打开详细分析"),
        ("F1", "看这份快捷键说明"),
    )

    def _install_shortcuts(self):
        """整窗快捷键。设置页里只留 Esc（返回），免得打字时被数字键抢掉。"""
        self._shortcuts = []
        binding = (("Esc", self._shortcut_escape),
                   ("Ctrl+R", self._shortcut_analyze),
                   ("Ctrl+D", self._shortcut_details),
                   ("F1", self._show_shortcuts))
        for index in range(3):
            binding += ((f"Ctrl+{index + 1}", lambda i=index: self._shortcut_fill(i)),
                        (f"Alt+{index + 1}", lambda i=index: self._shortcut_copy(i)))
        for keys, slot in binding:
            shortcut = QShortcut(QKeySequence(keys), self.win)
            shortcut.setContext(Qt.WindowShortcut)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    def _on_home(self):
        """只在首页响应；有模态窗（核对、详细分析、确认框）时一律让路。"""
        if not self.pages.currentWidget() is self.home:
            return False
        return QApplication.activeModalWidget() is None

    def _shortcut_escape(self):
        if not self._on_home():
            self._back_home()
            return
        self.hide_to_tray()

    def _shortcut_fill(self, index):
        if self._on_home():
            self._fill(index)

    def _shortcut_copy(self, index):
        if self._on_home():
            self._copy(index)

    def _shortcut_analyze(self):
        if self._on_home() and self.on_manual_analyze:
            self.on_manual_analyze()

    def _shortcut_details(self):
        if self._on_home() and self.on_details:
            self.on_details()

    def _show_shortcuts(self):
        """快捷键表。每行一个标签：整段塞进一个换行标签，窗口一窄就切掉最后一行。"""
        dialog = _FitDialog(self.win)
        dialog.setWindowTitle("键盘快捷键")
        box = _dialog_body(dialog, 8)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        for row, (keys, what) in enumerate(self.SHORTCUTS):
            # 键名一列右对齐、说明一列左对齐：以前是「Ctrl+1 / Ctrl+2 / Ctrl+3」后面跟空格，
            # 长键名把说明顶到不等宽的位置，读起来像断开的句子。
            grid.addWidget(_label(keys, 12, "#24382d", True), row, 0, Qt.AlignRight | Qt.AlignTop)
            grid.addWidget(_label(what, 13, "#42574a"), row, 1)
        box.addLayout(grid)
        note = _label("快捷键只在助手窗口是当前窗口时生效；切到聊天软件后还能用全局呼出键把它叫回来。",
                      12, _MUTED)
        box.addWidget(note)
        box.addStretch(1)
        close = PrimaryPushButton("知道了")
        close.clicked.connect(dialog.accept)
        box.addWidget(close)
        _settle_dialog(dialog, *_dialog_size(self.win, 460, 320))
        dialog.exec()

    def _install_hotkey(self):
        """注册全局热键；失败不弹窗（弹窗只在用户按了才出现），只把原因记下来给设置页看。"""
        if self._hotkey is not None:
            self._hotkey.stop()
            self._hotkey = None
        if not settings.hotkey_enabled():
            self._hotkey_error = ""
            return
        spec = settings.hotkey_spec()
        try:
            hotkey.parse(spec)
        except ValueError as exc:
            self._hotkey_error = str(exc)
            return
        self._hotkey = hotkey.install(self.app, spec, self.toggle_window)
        self._hotkey_error = "" if self._hotkey else "这个组合已被其他程序占用，换一个试试"

    def _hotkey_hint(self):
        """设置页底部那行小字：注册失败时换成原因，用户不用去猜为什么按不动。"""
        if hasattr(self, "hotkeyHint") and self.hotkeyHint is not None:
            if self._hotkey_error:
                self.hotkeyHint.setText(f"呼出快捷键没生效：{self._hotkey_error}")
            else:
                self.hotkeyHint.setText(
                    "在聊天窗口里按一下就显示/隐藏助手，不用去任务栏找。"
                    "格式像 Ctrl+Alt+G，至少要带一个修饰键。"
                )

    def toggle_window(self):
        """热键/托盘单击：看得见就藏起来，藏起来了就叫到前面来。"""
        if self.win.isVisible() and not self.win.isMinimized():
            self.win.hide()
            return
        self.reveal()

    def reveal(self):
        """把窗口叫到前面，并重新算一次落点（屏幕配置可能刚变过）。"""
        if self.win.isMinimized():
            self.win.showNormal()
        areas = self._screen_areas()
        x, y, w, h = device.place(areas, (self.win.width(), self.win.height()),
                                  saved=settings.window_rect(), primary=self._primary_index())
        self.win.move(x, y)
        self.win.show()
        self.win.raise_()
        self.win.activateWindow()
        self._unread = 0  # 窗口已经在眼前了，托盘上那个「N 条新建议」就该消失
        self.app.alert(self.win, 0)  # 停止任务栏闪烁
        self._update_tray_tip()

    def hide_to_tray(self):
        """× 和「隐藏到托盘」都走这里。没有托盘就直接退出，绝不留下看不见的进程。"""
        if self._tray is None:
            self.quit_app()
            return
        self._remember_rect()
        self.win.hide()
        if not getattr(self, "_tray_hinted", False):
            self._tray_hinted = True
            self._tray.showMessage("MultiChat AI 仍在运行", "点托盘图标可以叫回来；右键选「退出」才真正结束。",
                                   QSystemTrayIcon.Information, 4000)

    def quit_app(self):
        """唯一的退出路径：先让父进程收掉采集子进程，再关窗口结束事件循环。"""
        self._force_quit = True
        self._remember_rect()
        if self._hotkey is not None:
            self._hotkey.stop()
            self._hotkey = None
        if self._tray is not None:
            self._tray.hide()
        if self.on_quit:
            self.on_quit()
        self.win.close()

    def closeEvent(self) -> bool:  # 由 _MainWindow 转发过来
        if self._force_quit or self._tray is None:
            return True
        self.hide_to_tray()
        return False

    def _scroll_page(self, host=None):
        """造一页可滚内容；默认进主 QStackedWidget，设置页的分栏各自指定宿主。"""
        scroll = ScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        content = QWidget()
        content.setObjectName("pageContent")
        content.setStyleSheet("QWidget#pageContent { background: transparent; }")
        # 竖向必须是 Minimum：默认的 Preferred 允许 QScrollArea 把内容压到视口高度，
        # 而带自动换行的标签在「窄 + 高不够」时按布局算出来的最小高度并不准，
        # 结果就是候选回复被拦腰截断（320px 宽时三张卡片全中）。
        # 定了 Minimum，内容只会撑高、交给滚动条，不会被压扁。
        content.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 8, 20, 12)
        layout.setSpacing(14)
        scroll.setWidget(content)
        (host if host is not None else self.pages).addWidget(scroll)
        self._pageLayouts.append(layout)
        return scroll, layout

    def _relayout(self, w, h):
        """宽度跨过断点才重新摆布局（省事）；高度每次都重算，反正只是设个定高。"""
        self._fit_header(w)
        self._flow_rows(w)
        compact = w < 400
        if compact != self._compact:
            self._compact = compact
            self._apply_compact(compact)
        self.feed.setFixedHeight(max(100, min(240, int(h * 0.25))))

    # 标题栏的四档，从宽到窄依次试，第一个塞得下的就是这档。
    # 「MultiChat」+ 采集开关 + 四个图标在 320px 上本来就差十几个像素，
    # 靠写死断点迟早会撞上某个字体/缩放下量出来的宽度，所以直接量。
    # 顺序是「先舍装饰、后舍状态」：宁可不要那个「AI」，也先留着「采集中」。
    _HEADER_TIERS = (
        ((18, 12, 10, 10), 8, True, True),    # 边距、间距、开关带文字、副标题
        ((14, 12, 8, 10), 6, True, False),
        ((14, 12, 8, 10), 6, False, True),
        ((12, 12, 8, 10), 5, False, False),
    )

    def _fit_header(self, w):
        """按可用宽度收标题栏：先收边距和间距，再收掉「采集中」三个字，最后收掉副标题。"""
        # 关着的时候不一定是用户关的：目标应用没开时写「已暂停」会让人以为要自己拨回来。
        off = "等应用" if self._waiting_app and not self._paused else "已暂停"
        for margins, spacing, switch_text, subtitle in self._HEADER_TIERS:
            self._titleLayout.setContentsMargins(*margins)
            self._titleLayout.setSpacing(spacing)
            self.captureSwitch.setOnText("采集中" if switch_text else "")
            self.captureSwitch.setOffText(off if switch_text else "")
            self.subtitle.setVisible(subtitle)
            self._titleLayout.invalidate()
            if self._titleLayout.minimumSize().width() <= w - 2:
                return

    def _apply_compact(self, compact):
        """紧凑/常规两套间距和可见性；断点没变时不会被调用。"""
        for label in self._hintLabels:
            label.setVisible(not compact)
        self.referenceNote.setVisible(bool(self.cands) and not compact)
        self._sync_model_fields()
        margins = (12, 8, 12, 12) if compact else (20, 8, 20, 12)
        for layout in self._pageLayouts:
            layout.setContentsMargins(*margins)
        # 设置页的标题行、分段条、底部反馈行是固定在外面的，也要跟着收边距。
        # 它们在 _build_settings 里才存在，而 _relayout 可能更早跑，所以要 getattr 探一下。
        side = 12 if compact else 20
        head = getattr(self, "_settingsHead", None)
        if head is not None:
            head.setContentsMargins(side, 6 if compact else 10, 12 if compact else 16,
                                    4 if compact else 6)
        for name, top, bottom in (("_settingsTabWrap", 0, 6 if compact else 8),
                                  ("_settingsFoot", 4, 8 if compact else 10)):
            layout = getattr(self, name, None)
            if layout is not None:
                layout.setContentsMargins(side, top, side, bottom)
        for card in self.cards:
            card.set_compact(compact)

    def _build_home(self):
        self.home, body = self._scroll_page()
        # 标题栏已经写着「MultiChat AI」，首页再来一行 23px 的大标题只是把首屏往下压。
        # 首页第一眼要回答的是「我在跟谁聊、助手认没认对」，所以直接从会话行开始；
        # 结果的生成时间挪到状态行右边，跟「建议已更新」那句话贴在一起。
        chat_row = QHBoxLayout()
        chat_row.setSpacing(8)
        prefix = _label("当前会话", 12, _MUTED)
        prefix.setFixedWidth(56)
        chat_row.addWidget(prefix)
        self.chatBox = ComboBox()
        self.chatBox.setMinimumWidth(0)  # 别让会话名的长度撑开整行，宽度交给 stretch
        self.chatBox.setPlaceholderText("尚未识别到会话")
        self.chatBox.setAccessibleName("当前会话")
        self.chatBox.setToolTip("目标应用切到哪个会话，这里就跟到哪个；也可以自己选一个，只看它的记录和建议")
        self.chatBox.currentIndexChanged.connect(self._on_chat_selected)
        chat_row.addWidget(self.chatBox, 1)
        self.chatFollow = _label("", 11, _MUTED)
        self.chatFollow.setFixedWidth(52)
        self.chatFollow.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        chat_row.addWidget(self.chatFollow)
        body.addLayout(chat_row)
        auto_row = QHBoxLayout()
        auto_row.addWidget(_label("收到新消息自动生成", 12, _MUTED), 1)
        self.autoQuick = SwitchButton()
        self.autoQuick.setOnText("开")
        self.autoQuick.setOffText("关")
        self.autoQuick.setChecked(settings.auto_analyze())
        self.autoQuick.setAccessibleName("收到新消息自动生成")
        self.autoQuick.setToolTip("开：对方发来消息就直接出候选；关：仍需点「核对原文并分析」")
        self.autoQuick.checkedChanged.connect(self._toggle_auto_quick)
        auto_row.addWidget(self.autoQuick)
        body.addLayout(auto_row)
        self.status = _label("", 12, _MUTED)
        self.status.setWordWrap(True)
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        status_row.addWidget(self.status, 1)
        # 这一屏建议是什么时候出来的：贴在状态行右边，比顶上一行大标题有用。
        # 三种值——「05:23 更新」（新结果）、「上次建议」（结果还在但已经过期）、空（没有结果）。
        self.updated = _label("", 11, _MUTED)
        self.updated.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        status_row.addWidget(self.updated)
        self.retryButton = PushButton("重试")
        self.retryButton.setFixedWidth(62)
        self.retryButton.setToolTip("用当前聊天记录重跑一次；不用等对方再发消息")
        self.retryButton.clicked.connect(lambda: self.on_retry and self.on_retry())
        self.retryButton.hide()
        status_row.addWidget(self.retryButton)
        self.rescanButton = PushButton("重新读取")
        self.rescanButton.setFixedWidth(76)
        self.rescanButton.setToolTip("让采集器重新读取当前窗口；不会清空已累计的聊天记录")
        self.rescanButton.clicked.connect(lambda: self.on_rescan and self.on_rescan())
        self.rescanButton.hide()
        status_row.addWidget(self.rescanButton)
        # 长请求（默认 90 秒，慢网关 180 秒）不给出口的话，用户只能干等或者杀进程。
        self.cancelButton = PushButton("停止")
        self.cancelButton.setFixedWidth(62)
        self.cancelButton.setToolTip("不再等这一轮结果；已经发出去的请求收不回来，但结果不会再用")
        self.cancelButton.clicked.connect(lambda: self.on_cancel and self.on_cancel())
        self.cancelButton.hide()
        status_row.addWidget(self.cancelButton)
        body.addLayout(status_row)
        self.analyzeButton = PrimaryPushButton("核对原文并分析")
        self.analyzeButton.clicked.connect(lambda: self.on_manual_analyze and self.on_manual_analyze())
        body.addWidget(self.analyzeButton)
        self.progress = IndeterminateProgressBar()
        self.progress.setFixedHeight(3)
        self.progress.hide()
        body.addWidget(self.progress)
        self.context = QWidget()
        context_box = QVBoxLayout(self.context)
        context_box.setContentsMargins(0, 0, 0, 0)
        context_box.setSpacing(5)
        context_box.addWidget(_label("对方最近说", 11, _MUTED))
        self.latest = _label("", 14, "#42574a")
        self.latest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        context_box.addWidget(self.latest)
        self.context.hide()
        body.addWidget(self.context)

        self.insight = _Surface()
        insight_box = QVBoxLayout(self.insight)
        insight_box.setContentsMargins(14, 12, 14, 12)
        insight_box.setSpacing(7)
        row = QHBoxLayout()
        self.insightTitle = _label("对话参考", 12, _MUTED)
        row.addWidget(self.insightTitle, 1)
        insight_box.addLayout(row)
        self.summary = _label("", 14, "#304c3c", True)
        insight_box.addWidget(self.summary)
        self.strategyInfo = _label("", 12, _MUTED)
        insight_box.addWidget(self.strategyInfo)
        self.intent = _label("", 12, _MUTED)
        insight_box.addWidget(self.intent)
        self.evidence = _label("", 12, _MUTED)
        self.evidence.setTextInteractionFlags(Qt.TextSelectableByMouse)
        insight_box.addWidget(self.evidence)
        self.nextStep = _label("", 12, _MUTED)
        insight_box.addWidget(self.nextStep)
        self.insight.setToolTip("根据当前聊天片段推测，可能理解有偏差。")
        self.insight.hide()

        self.empty = _Surface()
        empty_box = QVBoxLayout(self.empty)
        empty_box.setContentsMargins(24, 36, 24, 36)
        empty_box.setSpacing(14)
        self.emptySymbol = _label("…", 30, _GREEN, True)
        self.emptySymbol.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptySymbol)
        self.emptyTitle = _label("等待对方的新消息", 17, "#304c3c", True)
        self.emptyTitle.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptyTitle)
        self.emptyHint = _label("保持聊天窗口打开（目标应用在设置里选）。\n收到新消息后，回复建议会出现在这里。", 13, _MUTED)
        self.emptyHint.setAlignment(Qt.AlignCenter)
        empty_box.addWidget(self.emptyHint)
        self.setupButton = PrimaryPushButton("前往设置")
        # 落到最近一次说清的那一栏；没出过配置错误时是「模型」（_setup_section 初值 2）
        self.setupButton.clicked.connect(lambda: self.open_settings(self._setup_section))
        self.setupButton.setVisible(not settings.has_key())
        empty_box.addWidget(self.setupButton, 0, Qt.AlignHCenter)
        if not settings.has_key():
            self.emptyTitle.setText("先设置，再开始")
            self.emptyHint.setText("配置模型和关系背景，\n让建议更贴近你们的对话。")
        body.addWidget(self.empty)
        self.replyBox = QVBoxLayout()
        self.replyBox.setSpacing(10)
        body.addLayout(self.replyBox)
        # 回复卡片在参考卡上面：这是一台「回复助手」，第一眼该看见的是能发出去的话。
        # 之前「对话参考」占了 380px，把候选挤到折叠线以下，用户得先滚一屏才看到建议。
        body.addWidget(self.insight)

        # 上次填进输入框的那句还留着（只在内存里）。以前只写进聊天记录面板，
        # 想拿回来只能自己去日志里抄——这里给它一个正经的取回入口。
        self.draftBar = _Surface()
        self.draftBar.setObjectName("draftBar")
        draftBox = QVBoxLayout(self.draftBar)
        draftBox.setContentsMargins(14, 10, 14, 10)
        draftBox.setSpacing(7)
        draftHead = QHBoxLayout()
        self.draftTitle = _label("上次填入", 12, _MUTED)
        draftHead.addWidget(self.draftTitle, 1)
        self.draftAge = _label("", 11, _MUTED)
        self.draftAge.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        draftHead.addWidget(self.draftAge)
        draftBox.addLayout(draftHead)
        self.draftText = _label("", 13, "#42574a")
        self.draftText.setTextInteractionFlags(Qt.TextSelectableByMouse)
        draftBox.addWidget(self.draftText)
        draftActions = QHBoxLayout()
        draftActions.setSpacing(8)
        self.draftAgainButton = PushButton("填回去")
        self.draftAgainButton.setAccessibleName("把上次填入的草稿重新填进聊天输入框")
        self.draftAgainButton.setToolTip("直接再填一次；不会发送，发送始终由你确认")
        self.draftAgainButton.clicked.connect(self._use_draft)
        draftActions.addWidget(self.draftAgainButton)
        self.draftCopyButton = PushButton("复制")
        self.draftCopyButton.setAccessibleName("复制上次填入的草稿")
        self.draftCopyButton.clicked.connect(self._copy_draft)
        draftActions.addWidget(self.draftCopyButton)
        draftActions.addStretch(1)
        self.draftForgetButton = PushButton("忘掉")
        self.draftForgetButton.setAccessibleName("不再记住这条草稿")
        self.draftForgetButton.clicked.connect(self._forget_draft)
        draftActions.addWidget(self.draftForgetButton)
        draftBox.addLayout(draftActions)
        self.draftBar.hide()
        body.addWidget(self.draftBar)

        self.referenceNote = _label("AI 建议仅供参考，按你的语气调整后再发送。", 11, _MUTED)
        self.referenceNote.hide()
        body.addWidget(self.referenceNote)
        actions = QHBoxLayout()
        self.detailsButton = PushButton("详细分析")
        self.detailsButton.clicked.connect(lambda: self.on_details and self.on_details())
        actions.addWidget(self.detailsButton)
        self.rewriteButton = PushButton("更像我一点")
        self.rewriteButton.clicked.connect(lambda: self.on_rewrite and self.on_rewrite())
        actions.addWidget(self.rewriteButton)
        self._sync_extra_buttons()  # 空态下这两个按钮点了只会弹一句提示，先灰掉
        body.addLayout(actions)

        self.historyButton = PushButton(FIF.HISTORY, "聊天记录")
        self.historyButton.clicked.connect(self._toggle_history)
        self.historyButton.setAccessibleName("展开或收起聊天记录")
        body.addWidget(self.historyButton)
        self.feed = RichTextEdit()
        self.feed.setReadOnly(True)
        self.feed.setPlaceholderText("识别到的聊天内容会显示在这里")
        self.feed.setMaximumBlockCount(_LOG_LINES)
        self.feed.setFixedHeight(160)
        self.feed.hide()
        body.addWidget(self.feed)
        self._history_title()
        body.addStretch(1)

    # 设置项一屏放不下：17 个字段平铺成一条三千像素的长卷轴时，
    # 用户既找不到「保存」，也找不到埋在中间的「同意上传」。
    # 分五栏后每栏一屏左右，标题行和保存按钮固定，只有中间那块滚。
    _SETTINGS_TABS = ("回复", "采集", "模型", "记忆", "自检")

    def _build_settings(self):
        self.settingsPage = QWidget()
        self.pages.addWidget(self.settingsPage)  # 首页由 _scroll_page 加进去了，这页得自己加
        page = QVBoxLayout(self.settingsPage)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(20, 10, 16, 6)
        head.setSpacing(8)
        head.addWidget(_tool(FIF.RETURN, "返回回复建议", self._back_home))
        head.addWidget(_label("设置", 23, "#24382d", True), 1)
        self.saveButton = PrimaryPushButton("保存设置")
        self.saveButton.setAccessibleName("保存设置")
        self.saveButton.setToolTip("保存这一页所有开关和字段，用于下一次生成")
        self.saveButton.clicked.connect(self._save)
        head.addWidget(self.saveButton)
        self._settingsHead = head
        page.addLayout(head)

        # 分栏用 QTabBar，不用一排可勾选的 QPushButton。
        # 以前那排按钮在 Windows UI Automation 里被报成「checkbox」，屏幕阅读器会念
        # 「设置 · 模型，复选框，未选中」；更糟的是自动化工具走的 DoDefaultAction
        # 只把 checked 翻过来、不发 Qt 的 clicked，于是按钮亮了、内容还是上一栏
        # （真实 exe 实测复现）。QTabBar 对可访问性层是真正的 tab，选中动作会走
        # setCurrentIndex，两边都一致；键盘左右键也能直接换栏。
        tabbar = QWidget()
        tabbar.setObjectName("settingsTabs")
        tabbar.setStyleSheet("QWidget#settingsTabs { background: #eef2f0; border-radius: 10px; }")
        tabs = QHBoxLayout(tabbar)
        tabs.setContentsMargins(4, 4, 4, 4)
        self._settingsTabs = QTabBar(tabbar)
        self._settingsTabs.setObjectName("settingsTabBar")
        self._settingsTabs.setExpanding(True)  # 五栏均分宽度，窄窗口里也不会挤成一条
        self._settingsTabs.setDrawBase(False)
        self._settingsTabs.setUsesScrollButtons(False)  # 320px 也放得下，别退化成左右箭头
        self._settingsTabs.setElideMode(Qt.ElideNone)
        self._settingsTabs.setFocusPolicy(Qt.StrongFocus)
        self._settingsTabs.setAccessibleName("设置分栏")
        for index, name in enumerate(self._SETTINGS_TABS):
            self._settingsTabs.addTab(name)
            self._settingsTabs.setTabToolTip(index, f"设置 · {name}")
        self._settingsTabs.currentChanged.connect(self._show_section)
        tabs.addWidget(self._settingsTabs)
        tabwrap = QHBoxLayout()
        tabwrap.setContentsMargins(20, 0, 20, 8)
        tabwrap.addWidget(tabbar)
        self._settingsTabWrap = tabwrap
        page.addLayout(tabwrap)

        self.settingsSections = QStackedWidget()
        page.addWidget(self.settingsSections, 1)

        foot = QHBoxLayout()
        foot.setContentsMargins(20, 4, 20, 10)
        self.settingsFeedback = _label("", 12, _GREEN)
        self.settingsFeedback.setMinimumHeight(18)
        foot.addWidget(self.settingsFeedback, 1)
        self._settingsFoot = foot
        page.addLayout(foot)

        self._build_settings_reply()
        self._build_settings_capture()
        self._build_settings_models()
        self._build_settings_memory()
        self._build_settings_check()
        self._settingsTabs.setCurrentIndex(0)
        self._load_settings()

    def _show_section(self, index):
        """切栏；tab 和页面一起翻，别出现「标签亮着、内容还是上一栏」。"""
        index = max(0, min(len(self._SETTINGS_TABS) - 1, int(index)))
        self.settingsSections.setCurrentIndex(index)
        if self._settingsTabs.currentIndex() != index:
            self._settingsTabs.blockSignals(True)  # 避免 currentChanged 再回环一次
            self._settingsTabs.setCurrentIndex(index)
            self._settingsTabs.blockSignals(False)

    def _settings_card(self, body, title=""):
        """一栏里的一张卡片：白底圆角，标题可选。"""
        card = _Surface()
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 16, 16, 18)
        box.setSpacing(12)
        if title:
            box.addWidget(_label(title, 16, "#304c3c", True))
        body.addWidget(card)
        return box

    def _switch_row(self, box, text, accessible=None, on="开", off="关"):
        """「左边一句说明 + 右边一个开关」这一整行；重复了十几次，收成一个函数。

        窄窗口下说明文字会被开关挤到换行（320px 的「同意把对话发给我配置的模型」要 169px，
        只分到 156px，最后一个「型」字掉到第二行）。所以整行也记下来，交给 _flow_rows
        在放不下时改成上下两行——开关在下面靠右，说明还是完整一句。
        """
        row = QBoxLayout(QBoxLayout.LeftToRight)
        label = _label(text, 13)
        row.addWidget(label, 1)
        switch = SwitchButton()
        switch.setOnText(on)
        switch.setOffText(off)
        switch.setAccessibleName(accessible or text)
        row.addWidget(switch, 0, Qt.AlignRight)
        box.addLayout(row)
        self._switchRows.append((row, label, switch))
        return switch

    def _button_row(self, box, *buttons):
        """按钮自己占一行：320px 宽时跟标签挤同一行会把标签压成两行。

        一行放不下就竖着排——QPushButton 的最小宽度由文字撑开，挤不动也缩不了，
        硬排会把整张卡片顶宽、让设置页长出横向滚动条（320px 实测溢出 36px）。
        能不能排下要等窗口宽度出来才知道，所以记下来，交给 _relayout 判。
        """
        row = QBoxLayout(QBoxLayout.LeftToRight)
        row.setSpacing(8)
        for button in buttons:
            row.addWidget(button)
        row.addStretch(1)
        box.addLayout(row)
        self._buttonRows.append((row, buttons))
        return row

    def _flow_rows(self, w):
        """按当前宽度决定每排控件是横着还是竖着。

        卡片左右内边距 16+16、页面 12+12，合计 56px 是量出来的内容宽。
        QPushButton 和 QLabel 的最小宽度都由文字撑开，挤不动也缩不了：
        硬排会让卡片比视口还宽，长出横向滚动条（320px 的记忆页实测溢出 36px）。
        """
        inner = max(0, w - 56)
        for row, buttons in self._buttonRows:
            need = sum(b.minimumSizeHint().width() for b in buttons) + row.spacing() * (len(buttons) - 1)
            row.setDirection(QBoxLayout.TopToBottom if need > inner else QBoxLayout.LeftToRight)
        for row, label, switch in self._switchRows:
            need = label.fontMetrics().horizontalAdvance(label.text()) + switch.sizeHint().width() + 12
            vertical = need > inner
            row.setDirection(QBoxLayout.TopToBottom if vertical else QBoxLayout.LeftToRight)
            # 竖排时别让说明文字把多出来的高度全吃掉，否则开关被顶到卡片外面。
            row.setStretch(0, 0 if vertical else 1)
        for row, field, button in self._fieldRows:
            # 一个常见模型 id（deepseek-v4.1-flash-1017）连下拉箭头要 190px 才不被切，
            # 再窄就宁可让按钮换行，也不要显示成 "eepseek-…"。
            need = 190 + button.minimumSizeHint().width() + row.spacing()
            row.setDirection(QBoxLayout.TopToBottom if need > inner else QBoxLayout.LeftToRight)

    def _build_settings_reply(self):
        _, body = self._scroll_page(host=self.settingsSections)
        box = self._settings_card(body, "你们的关系与语气")
        relation_label = _label("你们的关系", 13)
        box.addWidget(relation_label)
        self.relationshipBox = ComboBox()
        self.relationshipBox.setMinimumWidth(0)
        self.relationshipBox.addItems([name for name, value in _RELATIONSHIPS])
        self.relationshipBox.setAccessibleName("你们的关系")
        relation_label.setBuddy(self.relationshipBox)
        box.addWidget(self.relationshipBox)
        self.relEdit = LineEdit()
        self.relEdit.setPlaceholderText("例如：刚认识的朋友，正在慢慢熟悉")
        self.relEdit.setAccessibleName("自定义关系背景")
        box.addWidget(self.relEdit)
        self.relationshipBox.currentIndexChanged.connect(
            lambda index: self.relEdit.setVisible(_RELATIONSHIPS[index][1] is None))
        box.addWidget(self._hint("帮助助手把握称呼、语气和回应分寸。"))
        style_label = _label("说话风格（可选）", 13)
        box.addWidget(style_label)
        self.styleEdit = LineEdit()
        self.styleEdit.setPlaceholderText("例如：话少、不用标点、偶尔用 doge、不说客套话")
        self.styleEdit.setAccessibleName("说话风格")
        style_label.setBuddy(self.styleEdit)
        box.addWidget(self.styleEdit)
        box.addWidget(self._hint("候选本来就照着你最近发的消息模仿；这里可以再补一句你自己的口吻。"))
        context_label = _label("参考上下文", 13)
        box.addWidget(context_label)
        self.contextBox = SpinBox()
        self.contextBox.setRange(3, 30)
        self.contextBox.setAccessibleName("参考的最近消息条数")
        context_label.setBuddy(self.contextBox)
        box.addWidget(self.contextBox)
        box.addWidget(self._hint(
            "生成和判断时看最近这么多条消息。太少会丢上下文，太多会稀释重点，建议 6–12。"))

        box = self._settings_card(body, "候选长什么样")
        count_row = QHBoxLayout()
        count_row.addWidget(_label("每轮候选条数", 13), 1)
        self.countBox = SpinBox()
        self.countBox.setRange(1, 3)
        self.countBox.setAccessibleName("每轮生成几条候选")
        self.countBox.setFixedWidth(110)
        count_row.addWidget(self.countBox)
        box.addLayout(count_row)
        chars_row = QHBoxLayout()
        chars_row.addWidget(_label("单句字数上限", 13), 1)
        self.charsBox = SpinBox()
        self.charsBox.setRange(20, 100)
        self.charsBox.setSingleStep(10)
        self.charsBox.setSuffix(" 字")
        self.charsBox.setAccessibleName("单句候选的字数上限")
        self.charsBox.setFixedWidth(110)
        chars_row.addWidget(self.charsBox)
        box.addLayout(chars_row)
        box.addWidget(self._hint(
            "条数少一点更好挑；字数上限按你平时一句话的长度设，超出的候选会被丢掉而不是截断。"))
        self.autoSwitch = self._switch_row(box, "自动生成推荐回复（无需核对）", "自动生成推荐回复")
        box.addWidget(self._hint(
            "默认关闭。打开后对方每发一条新消息，程序直接分析并生成候选，不再弹核对页；"
            "OCR 噪声会一起送入模型，发现回复跑偏时先关掉它，用核对页改完再分析。"
        ))
        self.fillReplaceSwitch = self._switch_row(
            box, "填入时替换已有草稿", "填入时替换已有草稿", on="替换", off="追加")
        box.addWidget(self._hint(
            "关：候选接在输入框现有文字后面，绝不覆盖你手打的内容；"
            "开：先全选再粘贴，适合反复比较候选，但会覆盖当前草稿。"
        ))
        body.addStretch(1)

    def _build_settings_capture(self):
        _, body = self._scroll_page(host=self.settingsSections)
        box = self._settings_card(body, "读哪个窗口")
        app_label = _label("目标聊天应用", 13)
        box.addWidget(app_label)
        self.targetAppBox = ComboBox()
        self.targetAppBox.setMinimumWidth(0)
        self.targetAppBox.addItems(["微信", "QQ", "TT语音"])
        self.targetAppBox.setAccessibleName("目标聊天应用")
        app_label.setBuddy(self.targetAppBox)
        box.addWidget(self.targetAppBox)
        box.addWidget(self._hint(
            "盯哪个应用的聊天窗口：微信、QQ（QQNT 主面板内嵌形态），或 TT语音（PC 主窗口的右侧聊天面板）。"
            "切换后采集自动重启；QQ 的独立聊天窗口、TT语音未打开的会话面板暂不支持。"
        ))

        box = self._settings_card(body, "填入位置")
        # 这行是状态（默认位置 / 已校准），不是解释，紧凑模式也要留着。
        self.fillHint = _label("", 12, _MUTED)
        self.fillHint.setWordWrap(True)
        box.addWidget(self.fillHint)
        calibrate = PushButton("用鼠标位置校准")
        calibrate.setToolTip("3 秒内把鼠标移到聊天输入框的文字区；窗口会先藏起来，别挡住你看")
        calibrate.clicked.connect(self._start_fill_calibration)
        reset_fill = PushButton("恢复默认")
        reset_fill.setToolTip("回到内置的默认偏移（按 100% 缩放标定）")
        reset_fill.clicked.connect(self._reset_fill_offset)
        self._button_row(box, calibrate, reset_fill)
        box.addWidget(self._hint(
            "候选只是填进输入框当草稿，发送永远由你按。位置不对就校准一次；"
            "缩放比例变了（比如从 100% 调到 125%）要重新校准。"))

        box = self._settings_card(body, "呼出与提醒")
        self.hotkeySwitch = self._switch_row(box, "全局呼出快捷键", "全局呼出快捷键")
        self.hotkeyEdit = LineEdit()
        self.hotkeyEdit.setPlaceholderText(hotkey.DEFAULT)
        self.hotkeyEdit.setAccessibleName("呼出快捷键组合")
        box.addWidget(self.hotkeyEdit)
        self.hotkeyHint = self._hint(
            "在聊天窗口里按一下就显示/隐藏助手，不用去任务栏找。"
            "格式像 Ctrl+Alt+G，至少要带一个修饰键。"
        )
        box.addWidget(self.hotkeyHint)
        self.notifySwitch = self._switch_row(box, "后台提醒", "候选生成后弹托盘提醒")
        self.notifySwitch.setToolTip("只在助手不在眼前时提醒；气泡里只有条数，不含候选原文")
        box.addWidget(self._hint(
            "窗口没在眼前（收进托盘、最小化、或正在别的程序里打字）时，"
            "候选生成好用托盘气泡说一声，并闪一下任务栏。窗口开着就不打扰。"
            "气泡里只写「几条候选」，不写原文——系统通知会留在通知中心。"
        ))
        pause_row = QHBoxLayout()
        pause_row.addWidget(_label("专注时段", 13), 1)
        self.pauseButton = PushButton("暂停 30 分钟")
        self.pauseButton.setAccessibleName("暂停分析一段时间")
        self.pauseButton.setToolTip("暂停期间不采集、不调模型；到点自动接上")
        self.pauseButton.clicked.connect(self._pause_toggle)
        pause_row.addWidget(self.pauseButton)
        box.addLayout(pause_row)
        box.addWidget(self._hint(
            "开会、演示、专心写东西时按一下：不再截图、不再调用模型，"
            "到点自己接上并重新读一遍当前会话。也可以右键托盘图标暂停或立刻恢复；"
            "想更久就在托盘里选「直到我手动恢复」。"
        ))
        box.addWidget(self._hint("点关闭只是把助手收进托盘，采集继续跑；真正退出在托盘右键菜单里。"))

        box = self._settings_card(body, "启动与调试")
        self.startSwitch = self._switch_row(box, "开机时自动启动", "开机时自动启动")
        self.startSwitch.checkedChanged.connect(self._startup_toggled)  # 立刻写注册表，不等「保存设置」
        self.startupHint = self._hint(
            "只往当前用户的注册表加一条启动项，不装服务、不要管理员权限；关掉就把那条删干净。"
            "开机后助手会静默待在托盘里，不弹窗、不抢焦点。"
        )
        box.addWidget(self.startupHint)
        self.debugSwitch = self._switch_row(box, "调试视图", "调试视图")
        self.debugSwitch.checkedChanged.connect(self._debug_toggled)  # 这个开关立刻生效，不等「保存设置」
        box.addWidget(self._hint(
            "另开一个窗口实时显示截到的画面和识别框：绿 = 我、蓝 = 对方、灰 = 过滤掉的灰字、"
            "红 = 当成图片丢掉、黄 = 小字丢掉。只在内存里画，不存图。"
        ))
        body.addStretch(1)

    def _build_settings_models(self):
        _, body = self._scroll_page(host=self.settingsSections)
        # 上传同意放在模型这一栏：它管的正是「这份对话要不要发给下面填的那家服务」。
        consent = _Surface(accent=True)
        consent_box = QVBoxLayout(consent)
        consent_box.setContentsMargins(16, 16, 16, 18)
        consent_box.setSpacing(12)
        self.consentSwitch = self._switch_row(
            consent_box, "同意把对话发给我配置的模型", "同意把对话发给我配置的模型",
            on="已同意", off="未同意")
        self.consentSwitch.checkedChanged.connect(self._consent_toggled)
        # 这段话是授权本身的一部分，不跟着紧凑模式收起来。
        consent_note = _label(
            "关着的时候，程序只读屏幕、不联网：一个字节都不会离开这台电脑。"
            "打开才表示你同意把当前会话的可见原文发给下面填的那个模型服务，只用于生成这一轮回复；"
            "没有服务端中转，请求直接从你这里发出去。随时可以关回来。", 12, _MUTED)
        consent_note.setWordWrap(True)
        consent_box.addWidget(consent_note)
        body.addWidget(consent)

        box = self._settings_card(body, "开源策略判断")
        box.addWidget(self._hint(
            "策略判断和候选起草共用同一个 OpenAI 兼容网关，默认 DeepSeek-V4.1-Flash（MIT 开放权重）。"
            "它先分事实、未知和可能意图，再定七种主动作；不再需要第二套闭源订阅。"
            "要完全本地运行，可把下方来源改成“自定义 · OpenAI 兼容”，指向本机 vLLM/Ollama 的 /v1 地址。"
        ))
        self.strategyModelLabel = _label("策略模型", 13)
        box.addWidget(self.strategyModelLabel)
        self.strategyModelEdit = LineEdit()
        self.strategyModelEdit.setPlaceholderText("策略模型，例如 deepseek-v4.1-flash-1017")
        self.strategyModelEdit.setAccessibleName("开源策略模型")
        box.addWidget(self.strategyModelEdit)
        self.strategyKeyLabel = _label("策略密钥（可留空）", 13)
        box.addWidget(self.strategyKeyLabel)
        self.strategyKeyEdit = PasswordLineEdit()
        self.strategyKeyEdit.setPlaceholderText("留空 = 复用下方回复密钥")
        self.strategyKeyEdit.setAccessibleName("开源策略模型密钥")
        box.addWidget(self.strategyKeyEdit)

        box = self._settings_card(body, "起草 · 语言模型")
        self._fetched = _Fetched()
        self._fetched.done.connect(self._models_fetched)
        self.draft = self._model_group(box, "来源与密钥", "draft", providers.DRAFT_PROVIDERS)
        box.addWidget(self._hint(
            "写那几条候选。OpenAI / Anthropic / Gemini 三种协议都由程序自己用标准库 HTTP 直连，"
            "不装各家 SDK，也不经过任何中转。默认 DeepSeek 官网直连；"
            "自定义来源可接本机或远程的 OpenAI 兼容服务。"
        ))
        self.thinkingSwitch = self._switch_row(box, "起草时开启思考模式", "起草时开启思考模式")
        box.addWidget(self._hint(
            "关：只写候选，速度更快、成本更低；开：模型先想再写，更斟酌但慢好几倍。"
            "DeepSeek / OpenRouter 官方和自定义 OpenAI 兼容网关认这个开关；"
            "Anthropic / Gemini 使用各自接口默认。策略判断始终保留完整思考，关掉的只是起草阶段。"
        ))

        box = self._settings_card(body, "请求")
        timeout_row = QHBoxLayout()
        timeout_row.addWidget(_label("单次请求超时", 13), 1)
        self.timeoutBox = SpinBox()
        self.timeoutBox.setRange(30, 180)
        self.timeoutBox.setSingleStep(10)
        self.timeoutBox.setSuffix(" 秒")
        self.timeoutBox.setAccessibleName("单次请求超时秒数")
        self.timeoutBox.setFixedWidth(110)
        timeout_row.addWidget(self.timeoutBox)
        box.addLayout(timeout_row)
        box.addWidget(self._hint(
            "策略判断和起草各自最多等这么久。默认 90 秒；慢速网关或开了思考模式可以调到 120–180。"
        ))
        body.addStretch(1)

    def _build_settings_memory(self):
        _, body = self._scroll_page(host=self.settingsSections)
        box = self._settings_card(body, "长期记忆")
        self.memorySwitch = self._switch_row(box, "长期记忆", "长期记忆")
        self.memorySwitch.checkedChanged.connect(self._memory_toggled)
        # 记忆授权说明也常驻：紧凑模式下藏起来，等于把「授权范围」藏起来。
        self.pipelineMemoryHint = _label(
            "开：把关系档案和你在「记住这件事」里确认的内容存在本机 data/memory.db"
            "（字段用 Windows DPAPI 加密，只有当前账户读得出来），分析同一会话时作为参考资料一起送给模型；"
            "关：完全不读不写。第一次打开会让你确认一次，那是记忆自己的授权，和模型那一栏的上传同意是两件事。",
            12, _MUTED)
        self.pipelineMemoryHint.setWordWrap(True)
        box.addWidget(self.pipelineMemoryHint)
        self.memoryStateLabel = _label("", 11, _MUTED)
        box.addWidget(self.memoryStateLabel)

        box = self._settings_card(body, "当前会话 · 关系档案（可选）")
        self.profileTitle = _label("请先识别会话", 12, _MUTED)
        box.addWidget(self.profileTitle)
        box.addWidget(_label("关系阶段", 13))
        self.profileStage = ComboBox()
        self.profileStage.addItems(list(settings.STAGES))
        box.addWidget(self.profileStage)
        box.addWidget(_label("本轮目标", 13))
        self.profileGoal = ComboBox()
        self.profileGoal.addItems(list(settings.GOALS))
        box.addWidget(self.profileGoal)
        self.profileBackground = RichTextEdit()
        self.profileBackground.setPlaceholderText("补充已知背景，最多 200 字；不确定可以留空")
        self.profileBackground.setFixedHeight(80)
        box.addWidget(self.profileBackground)
        save_profile = PushButton("保存当前会话档案")
        save_profile.clicked.connect(self._save_profile)
        clear_history = PushButton("清除本会话识别记录")
        clear_history.setToolTip("只删除本次运行内存里的识别原文和候选；不会删除聊天软件里的消息，也不影响关系档案")
        clear_history.clicked.connect(self._clear_chat_history)
        self._button_row(box, save_profile, clear_history)
        box.addWidget(_label("只在主动保存后记录对象称呼、阶段、目标和补充背景；不保存完整聊天。", 11, _MUTED))

        box = self._settings_card(body, "记住的事 · 只记你确认过的")
        box.addWidget(self._hint(
            "把「她不吃香菜」「这周六考试」这类长期有效的事实记下来，之后分析同一个会话时会作为参考资料一起送给模型，"
            "不必每次重说。原文不落盘：库里只有这一句话，字段用 Windows DPAPI 加密。"
        ))
        memory_row = QHBoxLayout()
        self.memoryEdit = LineEdit()
        self.memoryEdit.setPlaceholderText("一句话，例如：她胃不好，别约辣的")
        self.memoryEdit.setAccessibleName("要记住的事")
        self.memoryEdit.returnPressed.connect(self._remember_memory)
        memory_row.addWidget(self.memoryEdit, 1)
        self.rememberButton = PushButton("记住")
        self.rememberButton.setFixedWidth(72)
        self.rememberButton.clicked.connect(self._remember_memory)
        memory_row.addWidget(self.rememberButton)
        box.addLayout(memory_row)
        self.memoryList = RichTextEdit()
        self.memoryList.setReadOnly(True)
        self.memoryList.setFixedHeight(76)
        self.memoryList.setPlaceholderText("还没有记住任何事")
        self.memoryList.setAccessibleName("已记住的事")
        box.addWidget(self.memoryList)
        # 按钮分两行放：这一列最窄可以到 320px，一行塞四个按钮会横向溢出、被截掉半个字。
        refresh_memory = PushButton("刷新")
        refresh_memory.setFixedWidth(72)
        refresh_memory.clicked.connect(self._load_memories)
        clear_memory = PushButton("清空本会话记忆")
        clear_memory.clicked.connect(self._clear_memories)
        self._button_row(box, refresh_memory, clear_memory)
        forget_row = QHBoxLayout()
        forget_row.addWidget(_label("编号", 12, _MUTED))
        self.forgetBox = SpinBox()
        self.forgetBox.setRange(1, 9999)
        self.forgetBox.setAccessibleName("要删除的记忆编号")
        self.forgetBox.setFixedWidth(80)
        forget_row.addWidget(self.forgetBox)
        forget_button = PushButton("删除这条")
        forget_button.setFixedWidth(88)
        forget_button.clicked.connect(self._forget_memory)
        forget_row.addWidget(forget_button)
        forget_row.addStretch(1)
        box.addLayout(forget_row)
        export_memory = PushButton("导出全部记忆")
        export_memory.setToolTip("存成一份 JSON，里面有每条记忆的原文和来源；不含聊天记录")
        export_memory.clicked.connect(self._export_memories)
        clear_all = PushButton("删除全部记忆")
        clear_all.setToolTip("删除本机所有会话的记忆，不只是当前会话；删除后不可恢复")
        clear_all.clicked.connect(self._clear_all_memories)
        self._button_row(box, export_memory, clear_all)
        revoke_memory = PushButton("撤销记忆授权")
        revoke_memory.setToolTip("撤销后不再读写记忆；已经存下的内容还在，要清掉请点「删除全部记忆」")
        revoke_memory.clicked.connect(self._revoke_memory)
        self._button_row(box, revoke_memory)
        self.memoryHint = self._hint("记忆只在本地；换会话各存各的。关掉「长期记忆」开关就完全不读不写。")
        box.addWidget(self.memoryHint)
        body.addStretch(1)

    def _build_settings_check(self):
        _, body = self._scroll_page(host=self.settingsSections)
        # 用户最常卡的不是"模型不聪明"，而是密钥没填、模型 id 打错、窗口没开。
        # 这些本地就能判；只有"密钥到底有没有效"要真问一次接口——用列模型代替发对话，不烧 token。
        box = self._settings_card(body, "上手自检")
        self.checkButton = PushButton("检查一遍")
        self.checkButton.setAccessibleName("检查密钥、模型、采集窗口是否就绪")
        self.checkButton.clicked.connect(self._self_check)
        self.reportButton = PushButton("复制诊断信息")
        self.reportButton.setAccessibleName("把自检结论、配置摘要和最近错误复制到剪贴板")
        self.reportButton.setToolTip("一整段文本，可以直接粘给别人看；不含密钥，也不含聊天原文")
        self.reportButton.clicked.connect(self._copy_report)
        self._button_row(box, self.checkButton, self.reportButton)
        self.checkSummary = _label("", 12, _MUTED)
        box.addWidget(self.checkSummary)
        self.checkList = _label("", 12, "#42574a")
        self.checkList.setWordWrap(True)
        self.checkList.hide()
        box.addWidget(self.checkList)
        box.addWidget(self._hint(
            "检查本地配置是免费的；「接口连通」那一项会真的请求一次模型列表——"
            "只读名单、不生成内容，不产生对话费用，但会用到你的密钥。"))
        # 自检之前先把「这台机器上现在到底配成了什么样」摊开：检查项告诉你哪坏了，
        # 摘要告诉你现在是什么。报障时这两段一起复制出去，对方不用再问一遍。
        box = self._settings_card(body, "本机配置")
        self.checkFacts = _label("", 12, "#42574a")
        self.checkFacts.setWordWrap(True)
        self.checkFacts.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.checkFacts)
        log_button = PushButton("打开日志文件夹")
        log_button.setToolTip("报障时对方最常要的就是日志；这里直接打开 data 目录")
        log_button.clicked.connect(self._open_log_folder)
        about_button = PushButton("关于…")
        about_button.setToolTip("版本、许可、上游出处与第三方组件")
        about_button.clicked.connect(self._show_about)
        self._button_row(box, log_button, about_button)

        box = self._settings_card(body, "常见问题")
        for question, answer in _TROUBLES:
            box.addWidget(_label(question, 13, "#304c3c", True))
            box.addWidget(_label(answer, 12, _MUTED))
        body.addStretch(1)

    def _refresh_check_facts(self):
        """把自检栏那面「现在是什么样」的镜子重画一遍：切了会话、存了设置都要跟着变。"""
        target = profiles.app_name(settings.target_app())
        rows = (
            ("版本", f"v{VERSION}"),
            ("目标应用", target),
            ("起草来源", providers.DRAFT_PROVIDERS[settings.draft_provider()].name
             if settings.draft_provider() in providers.DRAFT_PROVIDERS else settings.draft_provider()),
            ("起草模型", settings.draft_model()),
            ("策略模型", settings.strategy_model()),
            ("密钥", "起草和策略都已填写" if settings.llm_key() and settings.strategy_key()
             else ("只填了起草密钥（策略复用同一把）" if settings.llm_key() else "还没填")),
            ("同意上传对话", "已同意（只发当前会话的可见原文）" if settings.consent()
             else "没同意（只读屏幕，不联网）"),
            ("长期记忆", "已授权" if settings.multichat_memory() else "未授权"),
            ("参考上下文", f"{settings.context()} 条"),
            ("单次请求超时", f"{int(round(settings.request_timeout()))} 秒"),
        )
        self.checkFacts.setText("\n".join(f"{name}：{value}" for name, value in rows))

    def _hint(self, text):
        """设置页字段下面的灰字说明：记下来，紧凑模式一起隐藏。"""
        label = _label(text, 12, _MUTED)
        self._hintLabels.append(label)
        return label

    def _model_group(self, box, title, kind, table):
        """一组「来源 / 密钥 / 模型」控件；现在只有起草一组。"""
        group = SimpleNamespace(kind=kind, table=table, ids=list(table),
                                keyTitle="起草", stored_key=settings.llm_key)
        group.container = QWidget()
        inner = QVBoxLayout(group.container)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)
        heading = QHBoxLayout()
        heading.addWidget(_label(title, 14, "#304c3c", True), 1)
        group.keyState = _label("", 12, _GREEN)
        group.keyState.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        heading.addWidget(group.keyState)
        inner.addLayout(heading)
        source_label = _label("来源", 13)
        inner.addWidget(source_label)
        group.providerBox = ComboBox()
        group.providerBox.setMinimumWidth(0)  # 选项文字长短不一，别让它撑开设置页
        group.providerBox.addItems([table[i].name for i in group.ids])
        group.providerBox.setAccessibleName(f"{title} 来源")
        source_label.setBuddy(group.providerBox)
        inner.addWidget(group.providerBox)
        if kind == "draft":  # 只有两个「自定义」来源要自己填地址，别的来源这一行藏着
            self.baseLabel = _label("Base URL", 13)
            inner.addWidget(self.baseLabel)
            self.baseEdit = LineEdit()
            self.baseEdit.setPlaceholderText("https://你的服务/v1")
            self.baseEdit.setAccessibleName("自定义来源 Base URL")
            self.baseLabel.setBuddy(self.baseEdit)
            inner.addWidget(self.baseEdit)
        key_label = _label("密钥", 13)
        inner.addWidget(key_label)
        group.keyEdit = PasswordLineEdit()
        group.keyEdit.setAccessibleName(f"{title} API 密钥")
        key_label.setBuddy(group.keyEdit)
        group.keyEdit.returnPressed.connect(self._save)
        inner.addWidget(group.keyEdit)
        inner.addWidget(self._hint("上面选哪家就填哪家的 key；换来源重填一次，只存这一把。"))
        model_label = _label("模型", 13)
        inner.addWidget(model_label)
        row = QBoxLayout(QBoxLayout.LeftToRight)
        row.setSpacing(8)
        group.modelBox = EditableComboBox()  # 能选也能手打，接口新出的模型不用等我改代码
        group.modelBox.setMinimumWidth(0)
        group.modelBox.setAccessibleName(f"{title} 模型")
        model_label.setBuddy(group.modelBox)
        row.addWidget(group.modelBox, 1)
        group.fetchButton = PushButton("获取模型")
        group.fetchButton.setAccessibleName(f"获取{title}的可用模型列表")
        group.fetchButton.clicked.connect(lambda: self._fetch_models(group))
        row.addWidget(group.fetchButton)
        inner.addLayout(row)
        # 窄窗口下模型名会被挤掉开头几个字（320px 实测 "deepseek-…" 显示成 "eepseek-…"），
        # 放不下就让按钮换到下一行，输入框占满整行。
        self._fieldRows.append((row, group.modelBox, group.fetchButton))
        group.status = _label("", 12, _MUTED)
        inner.addWidget(group.status)
        group.providerBox.currentIndexChanged.connect(lambda _: self._provider_changed(group))
        box.addWidget(group.container)
        return group

    @staticmethod
    def _provider_of(group):
        return group.ids[max(0, group.providerBox.currentIndex())]

    def _provider_changed(self, group):
        """换来源：模型框回到这家该有的值（存的就是这家才用存的，否则用它的默认），状态清掉。"""
        provider = self._provider_of(group)
        saved = settings.draft_provider()
        stored = settings.draft_model()
        group.modelBox.clear()
        group.modelBox.setText(stored if provider == saved else group.table[provider].default)
        group.status.setText("")
        self._sync_model_fields()

    def _sync_model_fields(self):
        """密钥已配置/未配置、占位文案、自定义 Base URL 行的显隐，
        外加紧凑模式下把来源按钮上的文字省略——ComboBox 是 QPushButton，
        minimumSizeHint 按整段文字算，不会自动换行/省略，长名字会把设置页撑宽。"""
        group = self.draft
        provider = self._provider_of(group)
        name = group.table[provider].name
        configured = bool(group.stored_key())
        group.keyState.setText("已配置" if configured else "未配置")
        group.keyEdit.setPlaceholderText(
            "已配置，留空保留" if configured else f"输入 {name} API 密钥")
        if self._compact:
            name = group.providerBox.fontMetrics().elidedText(name, Qt.ElideRight, 180)
        group.providerBox.setText(name)
        custom = self._provider_of(self.draft) in providers.CUSTOM
        self.baseLabel.setVisible(custom)
        self.baseEdit.setVisible(custom)

    def _fetch_models(self, group):
        """「获取模型」：拿填的 key（没填就拿存的）去问接口，网络调用丢后台线程。"""
        provider = self._provider_of(group)
        custom = group.kind == "draft" and provider in providers.CUSTOM
        base = self.baseEdit.text().strip() if custom else None
        key = group.keyEdit.text().strip() or group.stored_key()
        if not key:
            group.status.setText("先填密钥")
            return
        if custom and not base:
            group.status.setText("先填 Base URL")
            return
        group.status.setText("获取中…")
        group.fetchButton.setEnabled(False)
        threading.Thread(target=lambda: self._list_models(group, provider, key, base),
                         daemon=True).start()

    def _list_models(self, group, provider, key, base):
        """后台线程：按协议走 llm 列模型；失败把原因一起送回主线程。"""
        try:
            spec = providers.DRAFT_PROVIDERS[provider]
            models = model_list.list_models(spec.protocol, base or spec.base, key)
            reason = "" if models else "这个来源没返回任何模型"
        except Exception as exc:  # 线程里漏异常会静默吞掉，按钮就永远停在禁用态
            models, reason = [], str(exc)[:120]
        self._fetched.done.emit(group, models, reason)

    def _models_fetched(self, group, models, reason):
        """回到主线程：填进下拉框，原来选中的还在列表里就留着。"""
        group.fetchButton.setEnabled(True)
        if not models:
            group.status.setText(reason or "获取失败，检查密钥、网络或 Base URL")
            return
        current = group.modelBox.text().strip()
        group.modelBox.clear()
        group.modelBox.addItems(models)
        if current in models:
            group.modelBox.setCurrentIndex(models.index(current))
        else:
            group.modelBox.setText(current)  # 手打的没在列表里也不清掉
        group.status.setText(f"共 {len(models)} 个")

    def _set_group(self, group, provider, model):
        """把存下来的来源和模型放回一组控件里；填充不算用户操作，别触发换来源的重置。"""
        group.providerBox.blockSignals(True)
        group.providerBox.setCurrentIndex(group.ids.index(provider))
        group.providerBox.blockSignals(False)
        group.keyEdit.clear()
        group.modelBox.clear()
        group.modelBox.setText(model)
        group.status.setText("")

    def _load_settings(self):
        relationship = settings.relationship()
        index = next((i for i, (_, value) in enumerate(_RELATIONSHIPS) if value == relationship),
                     len(_RELATIONSHIPS) - 1)
        self.relationshipBox.setCurrentIndex(index)
        self.targetAppBox.setCurrentIndex({profiles.WECHAT: 0, profiles.QQ: 1, profiles.TT: 2}.get(
            settings.target_app(), 0))
        self.relEdit.setText(relationship if _RELATIONSHIPS[index][1] is None else "")
        self.relEdit.setVisible(_RELATIONSHIPS[index][1] is None)
        self.styleEdit.setText(settings.style())
        self.contextBox.setValue(settings.context())
        self.countBox.setValue(settings.reply_count())
        self.charsBox.setValue(settings.reply_chars())
        self.hotkeySwitch.blockSignals(True)
        self.hotkeySwitch.setChecked(settings.hotkey_enabled())
        self.hotkeySwitch.blockSignals(False)
        self.hotkeyEdit.setText(settings.hotkey_spec())
        self.notifySwitch.setChecked(settings.notify_ready())
        self.autoSwitch.setChecked(settings.auto_analyze())
        self.fillReplaceSwitch.setChecked(settings.fill_replace())
        self._set_group(self.draft, settings.draft_provider(), settings.draft_model())
        self.strategyModelEdit.setText(settings.strategy_model())
        self.strategyKeyEdit.clear()
        self.strategyKeyEdit.setPlaceholderText(
            "已配置，留空保留" if settings.own_strategy_key() else "留空 = 复用下方回复密钥")
        self._set_group(self.draft, settings.draft_provider(), settings.draft_model())
        self.baseEdit.setText(settings.draft_base_url())
        self.thinkingSwitch.setChecked(settings.thinking())
        startup.repair()  # 换过目录/换过解释器的话，顺手把旧启动项改成现在这条
        self.startSwitch.blockSignals(True)
        self.startSwitch.setChecked(startup.enabled())
        self.startSwitch.blockSignals(False)
        self.startupHint.setText(
            f"启动命令：{startup.command()}" if startup.enabled() else
            "只用当前用户的注册表启动项，不装服务、不要管理员权限；关掉就删干净。")
        self.set_debug_switch(settings.debug_view())  # 屏蔽信号地拨，别在加载时开关一遍窗口
        self.consentSwitch.blockSignals(True)
        self.consentSwitch.setChecked(settings.consent())
        self.consentSwitch.blockSignals(False)
        self.memorySwitch.blockSignals(True)
        self.memorySwitch.setChecked(settings.multichat_memory())
        self.memorySwitch.blockSignals(False)
        self.memoryEdit.setEnabled(self.memorySwitch.isChecked())
        self.rememberButton.setEnabled(self.memorySwitch.isChecked())
        self._refresh_memory_state()
        self.timeoutBox.setValue(int(round(settings.request_timeout())))
        self._sync_model_fields()  # 上面屏蔽了信号，这里补一次
        title = self._shown or self._chat
        self.profileTitle.setText(f"当前会话：{title}" if title else "请先识别并选择会话")
        current = settings.profile_of(title)
        self.profileStage.setCurrentIndex(settings.STAGES.index(current["stage"])
                                          if current["stage"] in settings.STAGES else 0)
        self.profileGoal.setCurrentIndex(settings.GOALS.index(current["goal"])
                                         if current["goal"] in settings.GOALS else 0)
        self.profileBackground.setPlainText(str(current["background"]))
        self._refresh_fill_hint()
        self._load_memories()  # 切了会话或刚开关记忆，列表都得跟着重读
        self._refresh_check_facts()
        # 反馈行常驻，只清文字：hide() 会让整页高度跳一下。
        self.settingsFeedback.setText("")

    def _save_profile(self):
        title = self._shown or self._chat
        try:
            settings.save_profile(title, settings.STAGES[self.profileStage.currentIndex()],
                                  settings.GOALS[self.profileGoal.currentIndex()],
                                  self.profileBackground.toPlainText().strip())
        except ValueError as exc:
            self._settings_feedback(str(exc), error=True)
            return
        self._settings_feedback("当前会话档案已保存；下轮分析生效。")

    def _clear_chat_history(self):
        """只清本次运行内存里的识别内容；磁盘上的 config.json 档案和聊天软件消息都不动。"""
        title = self._shown or self._chat
        if not title:
            self._settings_feedback("还没有识别到会话，没有可清除的记录。", error=True)
            return
        box = QMessageBox(self.win)
        box.setWindowTitle("清除本会话识别记录")
        box.setIcon(QMessageBox.Question)
        box.setText(f"将清除「{title}」的识别原文、候选和累计记录。\n"
                    "不会删除聊天软件里的消息，也不会删除关系档案。")
        clear = box.addButton("清除", QMessageBox.AcceptRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not clear:
            return
        if self.on_clear_chat:
            self.on_clear_chat(title)
        self._settings_feedback(f"已清除「{title}」的本次识别记录。")

    def _runtime(self):
        """惰性导入：核心模块出问题（缺依赖/打包漏文件）时，设置页其余部分照常能用。"""
        try:
            from core import windows_runtime
        except Exception:
            return None
        return windows_runtime

    def _memory_title(self) -> str:
        return self._shown or self._chat

    def _memory_ready(self) -> bool:
        if not self.memorySwitch.isChecked():
            self._settings_feedback("先打开上面的「长期记忆」开关，再记住这件事。", error=True)
            return False
        if not self._memory_title():
            self._settings_feedback("还没有识别到会话，先等采集到当前聊天窗口。", error=True)
            return False
        return True

    def _start_fill_calibration(self):
        """校准填入落点：先藏窗口，3 秒后读鼠标位置。

        为什么不是「点一下这里」的对话框：那个框自己会挡住聊天窗口，用户点到的永远是它。
        藏起来 + 倒计时，用户只需要把鼠标放到输入框文字区，剩下全自动。
        """
        app = settings.target_app()
        if self.on_calibrate is None:
            self._settings_feedback("校准需要主程序配合，重启一次再试。", error=True)
            return
        self._settings_feedback("3 秒后读取鼠标位置：请把鼠标移到聊天输入框的文字区。")
        self.win.hide()

        def read():
            try:
                side, drop = self.on_calibrate(app)
            except Exception as exc:
                side = drop = None
                message = str(exc)
            else:
                message = ""
            finally:
                self.win.show()
                self.win.raise_()
            if side is None:
                self._settings_feedback(message or "没读到可用的位置：确认聊天窗口开着、鼠标在输入框文字区。",
                                        error=True)
                return
            try:
                settings.save_fill_offset(app, side, drop)
            except Exception as exc:
                self._settings_feedback(f"校准没存下来：{exc}", error=True)
                return
            self._refresh_fill_hint()
            self._settings_feedback(f"已按 {profiles.app_name(app)} 校准：左偏 {side}px、下偏 {drop}px。")

        QTimer.singleShot(3000, read)

    def _reset_fill_offset(self):
        app = settings.target_app()
        try:
            settings.clear_fill_offset(app)
        except Exception as exc:
            self._settings_feedback(f"恢复默认失败：{exc}", error=True)
            return
        self._refresh_fill_hint()
        self._settings_feedback(f"「{profiles.app_name(app)}」已恢复默认填入位置。")

    def _refresh_fill_hint(self):
        app = settings.target_app()
        name = profiles.app_name(app)
        offset = settings.fill_offset(app)
        if offset is None:
            side, drop = profiles.default_offset(app)
            self.fillHint.setText(
                f"{name}：用的是内置默认位置（左偏 {side}px、下偏 {drop}px，按 100% 缩放标定）。"
                "如果填入总是点在输入框外面，点「用鼠标位置校准」。")
        else:
            self.fillHint.setText(
                f"{name}：已校准（左偏 {offset[0]}px、下偏 {offset[1]}px）。"
                "换分辨率或换了聊天软件皮肤后，重新校准一次。")

    def _refresh_memory_state(self):
        """把记忆库的真实状态写出来：授权了没有、加密了没有、能不能读。

        开关是界面上的意愿，授权是库里的事实，两者可能对不上（比如上次撤销过）。
        对不上时直接把话说清楚，别让用户以为记下来了其实一条都没存。
        """
        runtime = self._runtime()
        state = {} if runtime is None else runtime.memory_state()
        if not state.get("available", True):
            text = "记忆库打不开：" + str(state.get("message") or "未知原因")
        elif not self.memorySwitch.isChecked():
            text = "长期记忆关着，不读也不写。"
        elif not state.get("granted"):
            text = "还没有授权记忆：把「长期记忆」关掉再打开一次，会请你确认。"
        elif state.get("paused"):
            text = "记忆已暂停：恢复后才能读写。"
        else:
            text = "记忆已授权：" + str(state.get("protection") or "本地存储")
        self.memoryStateLabel.setText(text)

    def _load_memories(self):
        rows = []
        runtime = self._runtime()
        title = self._memory_title()
        if runtime is not None and title and self.memorySwitch.isChecked():
            try:
                rows = runtime.memories(title)
            except Exception:
                rows = []
        self.memoryList.setPlainText("\n".join(f"#{row.memory_id}  {row.text}" for row in rows))
        self.memoryList.setPlaceholderText("还没有记住任何事")
        enabled = bool(rows)
        self.forgetBox.setEnabled(enabled)
        if enabled:
            self.forgetBox.setValue(rows[0].memory_id)

    def _remember_memory(self):
        if not self._memory_ready():
            return
        text = self.memoryEdit.text().strip()
        if not text:
            self._settings_feedback("先写一句要记住的事。", error=True)
            self.memoryEdit.setFocus()
            return
        runtime = self._runtime()
        if runtime is None:
            self._settings_feedback("记忆模块没加载起来，重启一次再试。", error=True)
            return
        try:
            runtime.remember(self._memory_title(), text)
        except Exception as exc:
            self._settings_feedback(f"没记住：{exc}", error=True)
            return
        self.memoryEdit.clear()
        self._load_memories()
        self._settings_feedback("记下了；下次分析这个会话会带上它。")

    def _forget_memory(self):
        runtime = self._runtime()
        if runtime is None:
            self._settings_feedback("记忆模块没加载起来，重启一次再试。", error=True)
            return
        try:
            removed = runtime.forget(self.forgetBox.value())
        except Exception as exc:
            self._settings_feedback(f"删除失败：{exc}", error=True)
            return
        self._load_memories()
        self._settings_feedback("已删除这条记忆。" if removed else "没有这条编号的记忆。", error=not removed)

    def _clear_memories(self):
        title = self._memory_title()
        if not title:
            self._settings_feedback("还没有识别到会话。", error=True)
            return
        box = QMessageBox(self.win)
        box.setWindowTitle("清空本会话记忆")
        box.setIcon(QMessageBox.Question)
        box.setText(f"将删除「{title}」的全部长期记忆。\n这是本机数据，删除后不可恢复。")
        clear = box.addButton("清空", QMessageBox.AcceptRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not clear:
            return
        runtime = self._runtime()
        count = 0 if runtime is None else runtime.clear_memories(title)
        self._load_memories()
        self._settings_feedback(f"已清空 {count} 条记忆。" if count else "本来就没有记忆。")

    def _export_memories(self):
        """把记忆导成一份 JSON：用户要换机、要留档、要自己看一眼存了什么，都用得着。"""
        runtime = self._runtime()
        if runtime is None:
            self._settings_feedback("记忆模块没加载起来，重启一次再试。", error=True)
            return
        try:
            data = runtime.export_memories()
        except Exception as exc:
            self._settings_feedback(f"导出失败：{exc}", error=True)
            return
        path, _ = QFileDialog.getSaveFileName(
            self.win, "导出记忆", f"multichat-memories-{datetime.now():%Y%m%d}.json",
            "JSON 文件 (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
        except OSError as exc:
            self._settings_feedback(f"写文件失败：{exc}", error=True)
            return
        count = len(data.get("memories") or [])
        self._settings_feedback(f"已导出 {count} 条记忆到 {os.path.basename(path)}。")

    def _clear_all_memories(self):
        """删掉所有会话的记忆。撤销授权不删数据，删数据也不再问一遍授权——删除永远允许。"""
        box = QMessageBox(self.win)
        box.setWindowTitle("删除全部记忆")
        box.setIcon(QMessageBox.Warning)
        box.setText("将删除本机所有会话的长期记忆，不只是当前会话。\n"
                    "这是本机数据，删除后不可恢复；聊天软件里的消息不受影响。")
        delete = box.addButton("全部删除", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not delete:
            return
        runtime = self._runtime()
        count = 0 if runtime is None else runtime.clear_all_memories()
        self._load_memories()
        self._settings_feedback(f"已删除 {count} 条记忆。" if count else "本来就没有记忆。")

    def _revoke_memory(self):
        box = QMessageBox(self.win)
        box.setWindowTitle("撤销记忆授权")
        box.setIcon(QMessageBox.Question)
        box.setText("撤销后程序不再读写长期记忆，直到你重新打开并确认一次。\n"
                    "已经存下的内容不会自动删除；要一起清掉，请再点「删除全部记忆」。")
        revoke = box.addButton("撤销授权", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not revoke:
            return
        runtime = self._runtime()
        ok = bool(runtime is not None and runtime.revoke_memory())
        if ok:
            self.memorySwitch.blockSignals(True)
            self.memorySwitch.setChecked(False)
            self.memorySwitch.blockSignals(False)
            self._persist_pipeline()
        self._refresh_memory_state()
        self._load_memories()
        self._settings_feedback("已撤销记忆授权。" if ok else "撤销失败，重启一次再试。", error=not ok)

    def _memory_toggled(self, on):
        """记忆开关拨一下就落盘并立刻生效：不用先点保存，也不会出现「以为开了其实没开」。

        打开时才是那次显式授权；关掉只表示不用，不撤销授权（撤销是单独的按钮），
        这样用户来回拨几次不用反复确认。
        """
        runtime = self._runtime()
        if on and runtime is not None:
            granted = bool(runtime.grant_memory())
            if not granted:
                self.memorySwitch.blockSignals(True)
                self.memorySwitch.setChecked(False)
                self.memorySwitch.blockSignals(False)
                self._settings_feedback("记忆库没建起来：检查 data 目录是否可写，然后重试。", error=True)
                self._refresh_memory_state()
                return
        self.memoryEdit.setEnabled(bool(on))
        self.rememberButton.setEnabled(bool(on))
        self._persist_pipeline()
        self._refresh_memory_state()
        self._load_memories()

    def _consent_toggled(self, on):
        """上传同意：拨一下就落盘。关掉时立刻停手，不会「这一轮已经发出去了」。"""
        self._persist_pipeline()
        if on:
            self._settings_feedback("已同意上传：只发当前会话的可见原文，用于生成这一轮回复。")
        else:
            self._settings_feedback("已关闭上传：现在只读屏幕，不联网。")

    def _persist_pipeline(self):
        """同意/记忆这类开关属于「管线配置」，保存按钮之外也要立刻写盘，免得被当成丢失。"""
        try:
            settings.save(consent_on=self.consentSwitch.isChecked(),
                          memory_on=self.memorySwitch.isChecked())
        except Exception as e:
            logbook.write(f"保存管线开关失败：{type(e).__name__}: {e}")
            self._settings_feedback("保存失败，请检查配置文件是否可写后重试。", error=True)

    def _save(self):
        relationship = _RELATIONSHIPS[self.relationshipBox.currentIndex()][1]
        relationship = relationship or self.relEdit.text().strip()
        draft_provider = self._provider_of(self.draft)
        base = self.baseEdit.text().strip()
        if not relationship:
            self._show_section(0)
            self._settings_feedback("请填写关系背景，或选择一个已有选项。", error=True)
            self.relEdit.setFocus()
            return
        if draft_provider in providers.CUSTOM and not base:
            self._show_section(2)
            self._settings_feedback("自定义来源要填 Base URL。", error=True)
            self.baseEdit.setFocus()
            return
        if draft_provider in providers.CUSTOM and not base.startswith(("http://", "https://")):
            self._show_section(2)
            self._settings_feedback("Base URL 必须是 http:// 或 https:// 地址。", error=True)
            self.baseEdit.setFocus()
            return
        if not self.strategyModelEdit.text().strip():
            self._show_section(2)
            self._settings_feedback("请填写开源策略模型。", error=True)
            return
        same_gateway_key = (draft_provider in ("deepseek", "custom_openai", "custom_anthropic")
                            and (self.draft.keyEdit.text().strip() or settings.llm_key()))
        if (not self.strategyKeyEdit.text().strip() and not settings.strategy_key()
                and not same_gateway_key):
            self._show_section(2)
            self._settings_feedback("请填写策略密钥，或让策略与回复使用同一来源。", error=True)
            return
        name = self.draft.table[draft_provider].name
        if not self.draft.keyEdit.text().strip() and not self.draft.stored_key():
            self._show_section(2)
            self._settings_feedback(f"请先填写 {self.draft.keyTitle} 的 API 密钥。", error=True)
            self.draft.keyEdit.setFocus()
            return
        if not self.draft.modelBox.text().strip():
            self._show_section(2)
            self._settings_feedback(f"{name} 请先获取并选择一个模型。", error=True)
            self.draft.modelBox.setFocus()
            return
        hotkey_spec = self.hotkeyEdit.text().strip() or hotkey.DEFAULT
        if self.hotkeySwitch.isChecked():
            try:
                hotkey_spec = hotkey.normalize(hotkey_spec)
            except ValueError as exc:
                # 写错了立刻说清楚错在哪，不要等保存完才发现热键按不动
                self._show_section(1)
                self._settings_feedback(f"呼出快捷键不对：{exc}", error=True)
                self.hotkeyEdit.setFocus()
                return
        try:
            settings.save(relationship, self.contextBox.value(),
                          draft_provider_text=draft_provider,
                          llm_key_text=self.draft.keyEdit.text().strip() or None,
                          draft_model_text=self.draft.modelBox.text().strip(),
                          draft_base_url_text=base,
                          auto_analyze_on=self.autoSwitch.isChecked(),
                          fill_replace_on=self.fillReplaceSwitch.isChecked(),
                          style_text=self.styleEdit.text().strip(),
                          thinking_on=self.thinkingSwitch.isChecked(),
                          strategy_model_text=self.strategyModelEdit.text().strip(),
                          strategy_key_text=self.strategyKeyEdit.text().strip() or None,
                          target_app_text={0: profiles.WECHAT, 1: profiles.QQ, 2: profiles.TT}.get(
                              self.targetAppBox.currentIndex(), profiles.WECHAT),
                          hotkey_text=hotkey_spec,
                          hotkey_on=self.hotkeySwitch.isChecked(),
                          notify_ready_on=self.notifySwitch.isChecked(),
                          request_timeout_n=self.timeoutBox.value(),
                          reply_count_n=self.countBox.value(),
                          reply_chars_n=self.charsBox.value(),
                          consent_on=self.consentSwitch.isChecked(),
                          memory_on=self.memorySwitch.isChecked())
        except Exception as e:
            logbook.write(f"保存设置失败：{type(e).__name__}: {e}")
            self._settings_feedback("保存失败，请检查配置文件是否可写后重试。", error=True)
            return
        self._load_settings()
        self.autoQuick.blockSignals(True)
        self.autoQuick.setChecked(settings.auto_analyze())
        self.autoQuick.blockSignals(False)
        self._install_hotkey()  # 立刻按新组合重新注册，不必重启
        if self.on_settings_saved:
            self.on_settings_saved()
        self._hotkey_hint()
        self._settings_feedback("设置已保存，将用于下一次回复。")
        self._setup_section = 2  # 改完了，下次再缺配置时从「模型」栏说起
        self._setup_needed = None
        self._sync_setup_button_text("")
        self.setupButton.hide()
        if not self.cands and not self._busy:
            self._empty_text()
            self.set_status("设置已就绪，等待新消息", "idle")

    def _startup_toggled(self, on):
        """开机自启也立刻生效：拨一下就把注册表改掉，失败就把开关拨回去。

        为什么不让它跟着「保存设置」走：用户拨了这个开关，系统里就已经多了一条启动项，
        这时候再点「取消」离开设置页，心里会以为没生效——不如当场改、当场算数。
        """
        if not startup.apply(bool(on)):
            self.startSwitch.blockSignals(True)
            self.startSwitch.setChecked(startup.enabled())
            self.startSwitch.blockSignals(False)
            self._settings_feedback("没能改开机启动项：注册表被策略锁住了，可以手动加一条启动快捷方式。",
                                    error=True)
            return
        self._settings_feedback("已开启：下次开机自动启动，静默待在托盘里。"
                                if on else "已关闭：不会再自动启动。")
        self.startupHint.setText(
            f"启动命令：{startup.command()}" if on else
            "只用当前用户的注册表启动项，不装服务、不要管理员权限；关掉就删干净。")

    def _debug_toggled(self, on):
        """调试视图独立于「保存设置」：拨一下就开窗/收窗，顺手落盘，重启还在。"""
        settings.save(debug_view_on=on)
        if self.on_toggle_debug:
            self.on_toggle_debug(on)

    def set_debug_switch(self, on):
        """调试窗被用户直接关掉时把开关拨回去；屏蔽信号，免得又回调一圈。"""
        self.debugSwitch.blockSignals(True)
        self.debugSwitch.setChecked(on)
        self.debugSwitch.blockSignals(False)

    def _settings_feedback(self, text, error=False):
        color = "#b44832" if error else _GREEN
        qss = f"BodyLabel {{ color: {color}; background: transparent; }}"
        setCustomStyleSheet(self.settingsFeedback, qss, qss)
        self.settingsFeedback.setText(text)

    _CHECK_COLOURS = {"ok": _GREEN, "warn": "#93611d", "bad": "#b44832"}

    def _self_check(self):
        """把「为什么没出候选」一次查清：本地能判的立刻判，要联网的丢后台。"""
        state = {}
        if self.probes is not None:  # 采集窗口/子进程/识别依赖只有 main.py 知道
            try:
                state = dict(self.probes() or {})
            except Exception:
                state = {}
        rows = diagnostics.local_checks(
            draft_key=settings.llm_key() or self.draft.keyEdit.text().strip(),
            strategy_key=settings.strategy_key() or self.strategyKeyEdit.text().strip(),
            draft_provider_name=providers.DRAFT_PROVIDERS[self._provider_of(self.draft)].name,
            draft_model=self.draft.modelBox.text().strip() or settings.draft_model(),
            strategy_model=self.strategyModelEdit.text().strip() or settings.strategy_model(),
            target_app_name=profiles.app_name(settings.target_app()),
            window_found=bool(state.get("window", False)),
            worker_running=bool(state.get("worker", False)),
            ocr_ready=bool(state.get("ocr", True)),
            timeout=self.timeoutBox.value())
        self.checkButton.setEnabled(False)
        self.checkSummary.setText("检查中…")
        self.checkList.hide()
        self._render_checks(rows, pending="接口连通")
        provider = self._provider_of(self.draft)
        spec = providers.DRAFT_PROVIDERS[provider]
        custom = provider in providers.CUSTOM
        base = self.baseEdit.text().strip() if custom else ""
        key = self.draft.keyEdit.text().strip() or settings.llm_key()
        model = self.draft.modelBox.text().strip() or settings.draft_model()
        threading.Thread(target=self._probe_models, args=(spec, base or spec.base, key, model),
                         daemon=True).start()

    def _probe_models(self, spec, base, key, model):
        row = diagnostics.model_probe(
            spec.protocol, base, key, model,
            lister=lambda protocol, url, api_key: model_list.list_models(protocol, url, api_key))
        self._probed.done.emit(row)

    def _checks_done(self, row):
        """后台探测回来了：只补最后一行，前面本地结论不动。"""
        self.checkButton.setEnabled(True)
        self._check_rows = [other for other in self._check_rows if other.title != "接口连通"] + [row]
        self._render_checks(self._check_rows)

    def _render_checks(self, rows, pending=""):
        self._check_rows = list(rows)
        lines = []
        for row in rows:
            mark = {"ok": "✓", "warn": "!", "bad": "×"}.get(row.level, "·")
            lines.append(f"{mark}  {row.title}" + (f"：{row.detail}" if row.detail else ""))
        if pending:
            lines.append(f"…  {pending}：正在问接口")
        self.checkList.setText("\n".join(lines))
        self.checkList.show()
        head = diagnostics.summary(rows)
        colour = self._CHECK_COLOURS.get(head.level, _MUTED)
        qss = f"BodyLabel {{ color: {colour}; background: transparent; }}"
        setCustomStyleSheet(self.checkSummary, qss, qss)
        self.checkSummary.setText(f"{head.title} · {head.detail}" if head.detail else head.title)

    def _report_facts(self):
        """诊断包里「配置」那一段。只写是/否、条数、秒数——不写密钥、不写聊天原文。

        为什么连模型名都不展开：这些东西贴出去的时候没人再检查一遍，
        少写一个字段比事后删一条泄露便宜太多。
        """
        provider = providers.DRAFT_PROVIDERS[self._provider_of(self.draft)]
        return (
            ("版本", f"v{VERSION}"),
            ("系统", f"{platform.system()} {platform.release()}"),
            ("目标应用", profiles.app_name(settings.target_app())),
            ("起草来源", provider.name),
            ("策略模型已填", "是" if settings.strategy_model() else "否"),
            ("条数与字数", f"{settings.reply_count()} 条 / 最多 {settings.reply_chars()} 字"),
            ("参考上下文", f"{settings.context()} 条"),
            ("单次超时", f"{int(round(settings.request_timeout()))} 秒"),
            ("同意上传对话", "开" if settings.consent() else "关"),
            ("长期记忆", "开" if settings.multichat_memory() else "关"),
            ("自动生成", "开" if settings.auto_analyze() else "关"),
            ("开机自启", "开" if startup.enabled() else "关"),
        )

    def _diagnostic_report(self):
        """自检结论 + 配置摘要 + 最近错误，拼成一段可以直接贴出去的文本。"""
        return diagnostics.report(
            header=(f"MultiChat AI · Windows v{VERSION}",),
            rows=self._check_rows,
            facts=self._report_facts(),
            log_lines=logbook.recent(diagnostics.REPORT_LOG_LINES))

    def _copy_report(self):
        """一键把诊断包复制走：以前用户只能说「它不工作了」，现在能把结论一次性带走。"""
        self.app.clipboard().setText(self._diagnostic_report())
        self._settings_feedback("诊断信息已复制。里面不含密钥，也不含聊天原文。")

    def _open_log_folder(self):
        """报障时最常被要的就是日志，别让用户去翻安装目录找 data。"""
        folder = logbook.path().parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except Exception as e:
            logbook.write(f"打开日志文件夹失败：{type(e).__name__}: {e}")
            self.set_status(f"没打开文件夹，日志在 {folder}", "warning")

    def _show_diagnostics(self):
        """把诊断包摊在窗口里：能看、能复制、能直接打开日志目录。

        设置页那个按钮是给「已经知道自己要报障」的人；这里是给「它突然不动了」的人，
        他不需要先想清楚该去哪个页面找。
        """
        text = self._diagnostic_report()
        dialog = _FitDialog(self.win)
        dialog.setWindowTitle("MultiChat AI · 诊断信息")
        layout = _dialog_body(dialog)
        layout.addWidget(_label("诊断信息", 18, "#24382d", True))
        layout.addWidget(_label(
            "这份内容不含密钥，也不含聊天原文，可以直接粘给别人。"
            "自检里标「有问题」的先照着那一行的说明处理。", 12, _MUTED))
        editor = QPlainTextEdit(dialog)
        editor.setReadOnly(True)
        editor.setPlainText(text)
        layout.addWidget(editor, 1)
        row = QBoxLayout(QBoxLayout.LeftToRight)
        row.setSpacing(8)
        copy = PrimaryPushButton("复制全部", dialog)

        def copy_all():
            self.app.clipboard().setText(text)
            copy.setText("已复制")

        copy.clicked.connect(copy_all)
        row.addWidget(copy)
        folder = PushButton("打开日志文件夹", dialog)
        folder.clicked.connect(self._open_log_folder)
        row.addWidget(folder)
        row.addStretch(1)
        close = PushButton("关闭", dialog)
        close.clicked.connect(dialog.accept)
        row.addWidget(close)
        layout.addLayout(row)
        width, height = _dialog_size(self.win, 620, 560)
        if width < 460:
            # 三个按钮横排要 300 出头；主窗窄到 320 时对话框只有 318，按钮文字会被挤掉。
            row.setDirection(QBoxLayout.TopToBottom)
            row.setStretch(2, 0)
        _settle_dialog(dialog, width, height)
        dialog.exec()

    def _show_about(self):
        """「关于」：版本、许可、上游出处、第三方组件。

        上游 NOTICE 明文要求分发时在产品里注明出处，所以这里不是可选的装饰；
        仓库地址与许可说明都在本地，不联网、不请求任何服务。
        """
        dialog = _FitDialog(self.win)
        dialog.setWindowTitle("关于 MultiChat AI")
        layout = _dialog_body(dialog)
        layout.addWidget(_label("MultiChat AI", 22, "#24382d", True))
        layout.addWidget(_label(f"Windows 桌面版 · v{VERSION}", 12, _MUTED))
        intro = _label("读屏幕上的单聊窗口，给出可以直接发送的回复建议。\n"
                       "只把候选填进输入框，发送永远由你按。", 13, "#42574a")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addWidget(_label("许可", 14, "#304c3c", True))
        licence = _label(
            "本仓库代码以 MIT 许可发布。发布包内含 PySide6（LGPL-3.0，动态链接）、"
            "RapidOCR（Apache-2.0）、windows-capture（MIT）、numpy（BSD-3-Clause）、"
            "Pillow（HPND）；不含 GPL 组件。完整清单见包内 LICENSE 与 NOTICE。", 12, _MUTED)
        licence.setWordWrap(True)
        layout.addWidget(licence)
        layout.addWidget(_label("上游出处", 14, "#304c3c", True))
        origin = _label(
            "窗口采集、悬浮窗与填入链路参考了 Jev 聊天助手 Windows 版"
            "（jev-chat-windows，Copyright (c) 2026 rezoch340 and the jev-chat contributors）"
            "及其 Jev 聊天助手（jev-chat-jarvis）的 Windows 移植，按 MIT 二次开发。"
            "本项目与原作者无隶属或背书关系。", 12, _MUTED)
        origin.setWordWrap(True)
        layout.addWidget(origin)
        layout.addWidget(_label("仓库", 14, "#304c3c", True))
        repo_text = _label(_REPO_URL, 12, "#18794e")
        repo_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(repo_text)
        layout.addStretch(1)
        row = QHBoxLayout()
        copy = PushButton("复制仓库地址", dialog)

        def copy_repo():
            self.app.clipboard().setText(_REPO_URL)
            copy.setText("已复制")

        copy.clicked.connect(copy_repo)
        row.addWidget(copy)
        row.addStretch(1)
        close = PrimaryPushButton("关闭", dialog)
        close.clicked.connect(dialog.accept)
        row.addWidget(close)
        layout.addLayout(row)
        width, height = _dialog_size(self.win, 520, 520)
        if width < 380:
            # 「复制仓库地址」和「关闭」横排要 240 出头，320 主窗的对话框里放不下。
            row.setDirection(QBoxLayout.TopToBottom)
            row.setStretch(1, 0)
        _settle_dialog(dialog, width, height)
        dialog.exec()

    def open_settings(self, section=0):
        """打开设置；section 指定落在哪一栏（「前往设置」直接跳到模型那一栏）。

        注意 QToolButton.clicked(bool) 会塞一个 checked 参数进来，所以 section 要能吃 bool。
        """
        if not isinstance(section, int) or isinstance(section, bool):
            section = 0
        if self.pages.currentWidget() != self.settingsPage:
            self._load_settings()
        self._show_section(section)
        self.pages.setCurrentWidget(self.settingsPage)
        self.settingsButton.setEnabled(False)
        (self.relationshipBox if settings.has_key() else
         self.strategyKeyEdit).setFocus()

    def _toggle_auto_quick(self, checked):
        """首页快捷开关：只改 auto_analyze，不重启采集、不碰其他设置。"""
        try:
            settings.save(auto_analyze_on=bool(checked))
        except (OSError, ValueError) as exc:
            self.set_status(f"自动模式保存失败：{exc}", "warning")
            self.autoQuick.blockSignals(True)
            self.autoQuick.setChecked(settings.auto_analyze())
            self.autoQuick.blockSignals(False)
            return
        self.autoSwitch.setChecked(bool(checked))
        self.set_status("自动生成已开启：对方发消息后直接出候选" if checked
                        else "自动生成已关闭：仍走核对后再分析", "success" if checked else "idle")

    def _back_home(self):
        self.draft.keyEdit.clear()
        self.pages.setCurrentWidget(self.home)
        self.settingsButton.setEnabled(True)

    def _copy_text(self, text):
        """把文字放进剪贴板；返回有没有成功。剪贴板偶尔被别的程序占着，这不该再抛一次。"""
        try:
            self.app.clipboard().setText(text)
            return True
        except Exception:
            return False

    def _fill(self, index):
        if not self._current or index >= len(self.cands):
            return
        self._fill_text(self.cands[index])

    def _fill_text(self, text):
        """真正落键盘的一步；候选原句和「改过的句子」都走这里，少一条路径就少一处不一致。"""
        try:
            self.on_fill(text)
        except verify.Unconfirmed as e:
            # 粘贴执行了，但输入框没看出变化：可能同一句已在框里，也可能坐标漂了没粘进去。
            # 不替用户清空输入框（那是他的手稿），只把候选转存剪贴板并说清风险。
            copied = self._copy_text(text)
            self.set_status(
                "已粘贴，但没在输入框里确认到这句——先看一眼再按发送。"
                + ("这句也已复制到剪贴板，需要时手动粘贴。" if copied else ""), "warning")
            self.log(f"[填入待确认] {e}")
            logbook.write(f"填入待确认：{e}")
            return
        except verify.NotLive as e:
            # 分析的是「另一个会话的记录」：填不进去是设计，不是坏了。复制永远可用，
            # 文案必须点名是哪个会话，否则用户只会看到一句含糊的「会话已切换」。
            copied = self._copy_text(text)
            self.set_status(
                (f"这条属于「{e.chat}」，不是当前聊天窗口的会话；已经复制好了，"
                 f"切到「{e.chat}」粘贴即可。") if copied
                else f"这条属于「{e.chat}」，不是当前会话；请手动复制后再粘贴。", "warning")
            self.log(f"[填入跳过] {e}")
            logbook.write(f"填入跳过：{e}")
            return
        except Exception as e:
            # 填不进去不是死路：把这句话先放剪贴板，用户手动粘一下就行。
            # 状态栏保持友好文案；真实原因和压缩堆栈进日志，认得出是哪一步炸的。
            import traceback
            copied = self._copy_text(text)
            self.set_status("没能填进聊天框，这句话已经复制好了，切过去粘贴即可。" if copied
                            else "未能填入，请确认目标应用窗口可用后重试，或手动复制回复。", "error")
            self.log(f"[填入失败] {type(e).__name__}: {e}" + ("（已转存剪贴板）" if copied else ""))
            logbook.write(f"填入失败：{type(e).__name__}: {e}", detail=traceback.format_exc())
            return
        # 记下这个会话最后一次填进去的文字：换候选、切回来时还能看出是同一句话，
        # 也不会因为手滑点了别的候选就找不回原来那句。只放内存，不落盘。
        self._drafts.remember(self._shown or self._chat, text)
        self._render_draft()
        self.set_status("已尝试填入（替换草稿），请确认内容后自己发送。" if settings.fill_replace()
                        else "已尝试填入（追加到末尾），请确认内容后自己发送。", "success")

    def _edit(self, index):
        """改一改再填：只差半句时，别逼用户复制出去自己改。

        弹窗只负责产出文字；填入和复制仍然复用 _fill_text/_copy_text，
        所以「填的是草稿、发不发由用户按」这条底线不会被这个新入口撬开。
        """
        if not self._current or index >= len(self.cands):
            return
        from app.replyedit import ReplyEditDialog  # 延迟导入：reviewedit 反过来要用本模块的控件
        try:
            dialog = ReplyEditDialog(self.cands[index], self.win)
            if not dialog.exec():
                return
            text = dialog.text()
            if not text:
                return
            if dialog.copy_only:
                copied = self._copy_text(text)
                self.set_status("改好的这句已复制，切过去粘贴即可。" if copied
                                else "复制失败，请选中文字手动复制。", "success" if copied else "error")
                return
            self._fill_text(text)
        except Exception as e:  # 弹窗自己炸了不该连累主窗；至少把原句给用户
            logbook.write(f"改后填入失败：{type(e).__name__}: {e}")
            self.set_status("改后填入没成功，先复制原句给你，切过去粘贴即可。", "warning")
            self._copy_text(self.cands[index])

    def _copy(self, index):
        if self._busy or not self._current or index >= len(self.cands):
            return
        self._copy_text(self.cands[index])
        self.set_status("回复已复制，可粘贴到聊天窗口修改。", "success")

    def _explain(self, index):
        if self._current and not self._busy and self.on_explain:
            self.on_explain(index)

    # —— 上次填入的那句（只在本进程内存里，关掉就忘）——
    @staticmethod
    def _age_text(seconds):
        if seconds < 0:
            return ""
        if seconds < 60:
            return "刚刚"
        if seconds < 3600:
            return f"{int(seconds // 60)} 分钟前"
        if seconds < 86400:
            return f"{int(seconds // 3600)} 小时前"
        return f"{int(seconds // 86400)} 天前"

    def _draft_key(self):
        return self._shown or self._chat

    def _render_draft(self):
        """切会话、填完、忘掉之后都走这里：有就显示，没有就收起。"""
        key = self._draft_key()
        row = self._drafts.last(key) if key else None
        if not row:
            self.draftBar.hide()
            return
        text = row[0] or ""
        self.draftText.setText(text if len(text) <= 140 else text[:139] + "…")
        self.draftAge.setText(self._age_text(self._drafts.age(key)))
        live = bool(self._chat) and self._shown == self._chat
        self.draftAgainButton.setEnabled(live and not self._busy)
        self.draftAgainButton.setToolTip(
            "直接再填一次；不会发送，发送始终由你确认" if live
            else "正在看别的会话；目标应用切回这个会话才能填入")
        self.draftBar.show()

    def _use_draft(self):
        key = self._draft_key()
        row = self._drafts.last(key)
        if not row:
            self._render_draft()
            return
        try:
            self.on_fill(row[0])
        except Exception as e:
            import traceback
            self.set_status("未能填回去，请确认目标应用窗口可用后重试，或直接复制。", "error")
            self.log(f"[草稿回填失败] {type(e).__name__}: {e}")
            logbook.write(f"草稿回填失败：{type(e).__name__}: {e}", detail=traceback.format_exc())
            return
        self._drafts.remember(key, row[0])  # 填回去也算一次新的填入，时间戳跟着走
        self._render_draft()
        self.set_status("已把上次那句填回输入框，请确认内容后自己发送。", "success")

    def _copy_draft(self):
        row = self._drafts.last(self._draft_key())
        if not row:
            self._render_draft()
            return
        self.app.clipboard().setText(row[0])
        self.set_status("草稿已复制，可粘贴到聊天窗口修改。", "success")

    def _forget_draft(self):
        key = self._draft_key()
        self._drafts.forget(key)
        self.log("[草稿] 已不再记住这条")
        self._render_draft()

    def _capture_toggled(self, on):
        """用户自己拨的开关：界面先改，再通知父进程去开/停采集。"""
        # 用户亲手拨了开关：无论开还是关，接下来这一停/一开都是他要的，
        # 先把「在等应用」清掉；真的还是找不到窗口，父进程会通过 set_capture 再报回来。
        self._waiting_app = ""
        self._capture_text(on)
        if self.on_toggle_capture:
            self.on_toggle_capture(on)

    def set_capture(self, on, reason=""):
        """父进程回报的状态：只改界面，不回调（不然和父进程来回打架）。reason 为空用默认说明。

        采集停着的时候，reason 是父进程给的原因（「没找到微信窗口」「采集停了（QQ关了？）」），
        只进状态行；「它在等应用自己出现」是另一件事，由 waiting_for_app() 单独标出来，
        免得每一条停采原因都被当成「等应用」。
        用户自己拨的开关没有 reason——这两种「停」对用户是两件事：一种是「你关的」，
        另一种是「它自己在等」，后者不该让人以为要再去拨一次开关。
        """
        self.captureSwitch.blockSignals(True)
        self.captureSwitch.setChecked(on)
        self.captureSwitch.blockSignals(False)
        if on:
            self._waiting_app = ""  # 采集真的跑起来了：不管之前是不是在等应用，都算接上了
        elif reason:
            # 带原因的停不等于「在等应用」：先清掉旧的，父进程真在等会紧接着调 waiting_for_app()。
            # 不清的话，上一次的「还没找到微信窗口」会盖在这一次的原因上，两句话又打架。
            self._waiting_app = ""
        self._capture_text(on, reason)
        self._sync_capture_label()  # 忙/有候选时空态不动，但开关上的字照样要换

    def waiting_for_app(self, reason=""):
        """父进程在等目标应用出现（自动重连中）：采集停着，但不是用户关的。

        这条路径单独给，是因为自动重连每隔几秒就会重报一次原因，而重报时
        父进程只想更新状态行、不想把开关状态再算一遍；可空态卡片必须跟着变，
        否则它会一直停在「采集已暂停」——用户看两眼就会去拨那个没用的开关。
        """
        self._waiting_app = (reason or self._waiting_app or "").strip()
        self._sync_capture_label()  # 开关上的字先换：有候选时空态看不见，开关却一直看得见
        if self._paused or self.cands or self._busy:
            return
        self._capture_text(False, reason)

    def clear_waiting_app(self):
        """接上了/用户自己关了：忘掉「在等应用」。只改字段，界面由随后的 set_capture 刷新。"""
        self._waiting_app = ""

    def _waiting_app_name(self):
        """从父进程给的原因里认出目标应用名（「没找到微信窗口」→ 微信）。

        认不出来就返回空串，文案退化成「聊天窗口」：原因里本来就没有应用名时
        （比如「无法开始采集：…」），说错名字比不说更糟。
        """
        text = self._waiting_app
        names = [n for n in profiles.APP_NAMES.values() if n and n in text]
        return max(names, key=len) if names else ""

    def _sync_capture_label(self):
        """开关上的字跟着「等应用」变：这时候写「已暂停」等于告诉用户是他关的。"""
        try:
            self._fit_header(self.win.width())
        except (RuntimeError, AttributeError):
            pass

    def _capture_text(self, on, reason=""):
        """开关状态对应的状态行和空态文案。已有的候选不受影响，暂停了照样能填入/复制。"""
        configured = settings.has_key()
        # 专注时段采集是真停了的，哪怕开关还拨在「采集中」：暂停是叠在上面的一层。
        # 所以下面一律按「停了」说，否则用户点完暂停，卡片还写着「等待对方的新消息」。
        stopped = self._paused or not on
        if stopped:
            # 专注时段也走这条路（采集确实停了），但文案要说出「什么时候自己回来」，
            # 否则用户看到「采集已暂停」会以为要手动拨回去。
            self.set_status(focus.summary(time.time(), self._pause_until) if self._paused
                            else (reason or "采集已暂停，聊天内容不再读取"), "warning")
        elif configured:
            self.set_status("等待新消息", "idle")
        else:
            self.set_status("请先在设置中配置模型", "warning")
        if self._busy or self.cands:  # 正在生成或已有候选时，空态卡片本来就看不见
            return
        if stopped:
            if self._paused:
                self.emptyTitle.setText("正在专注")
                self.emptyHint.setText("暂停期间不截图、不调用模型。\n到点自动接上；也可以现在恢复，"
                                      "或右键托盘图标立刻恢复。")
            elif self._waiting_app:
                # 状态行已经说了「没找到微信窗口；60 秒后再试」，空态再写「采集已暂停 / 打开开关」
                # 就是在教用户做一件没用的事：开关拨回去只会再报一次找不到窗口。
                name = self._waiting_app_name()
                self.emptyTitle.setText(f"还没找到{name}窗口" if name else "还没连上聊天窗口")
                self.emptyHint.setText((f"把{name}打开、停在这一轮对话上，助手会自己接上，不用再拨开关。"
                                        if name else
                                        "把目标聊天窗口打开并停在这一轮对话上，助手会自己接上，不用再拨开关。")
                                       + "\n想先安静一会儿，就把标题栏的开关关掉。")
            else:
                self.emptyTitle.setText("采集已暂停")
                self.emptyHint.setText("聊天内容暂时不再读取。\n打开标题栏的开关，继续接收新消息。")
            self.setupButton.setVisible(not configured)
        else:
            self._empty_text()
        self._sync_capture_label()  # 开关上的「已暂停 / 等应用」也要跟着换

    def set_busy(self, busy):
        self._busy = busy
        self.progress.setVisible(busy)
        if busy:
            self._busy_started = time.monotonic()
            self._stage = "正在整理回复"
            self.progress.start()
            self.set_status("正在根据新消息整理回复… 0s", "busy")
            self.retryButton.hide()
            self.cancelButton.setVisible(self.on_cancel is not None)
            if not self.cands:
                self.emptyTitle.setText("正在想一句合适的回复")
                self.emptyHint.setText("正在结合上下文生成建议，稍等一下。")
                self.setupButton.hide()
        else:
            self._busy_started = None
            self.progress.stop()
            self.cancelButton.hide()
            if not self.cands:
                self._empty_text()
        for card in self.cards:
            # 生成期间旧候选仍可点：用户清空草稿想换一条时，不能把按钮灰掉。
            card.set_available(bool(self.cands) and self._current)

    def set_stage(self, stage):
        """后台流水线到了阶段点：让用户看见“先判断、再起草”，而不是一个死转圈。"""
        if not self._busy:
            return
        self._stage = {"strategy": "判断意图与策略", "reply": "策略已定，起草候选"}.get(
            stage, "正在整理回复")
        if not self.cands:
            self.emptyTitle.setText({"strategy": "正在判断这句话的意图",
                                     "reply": "正在写候选"}.get(stage, "正在整理回复"))
            self.emptyHint.setText({"strategy": "先分清事实和未知，再决定这一轮该主动还是收一点。",
                                    "reply": "策略已定，正在按这个方向写可选回复。"}.get(
                                        stage, "正在结合上下文生成建议，稍等一下。"))
        elapsed = int(time.monotonic() - self._busy_started) if self._busy_started else 0
        self.status.setText(f"●  {self._stage}… {elapsed}s")

    def _tick_elapsed(self):
        """忙的时候每秒报一次耗时，用户知道程序没卡死，也方便判断网关快慢。"""
        if not self._busy or self._busy_started is None:
            return
        elapsed = int(time.monotonic() - self._busy_started)
        if elapsed >= 3:
            self.status.setText(f"●  {self._stage}… {elapsed}s")

    def set_session_mode(self, mode, title="", app_name=""):
        """采集端确认这个会话的状态：正常、空会话、只有手机端提示、只有图片。

        “空”不是“坏”：不要把空会话说成“等待新消息”，也不要把 TT 的降级显示成“没打开会话”。
        首页按钮和空态文案跟着状态换，用户一眼知道下一步该点哪里。状态按会话保存，浏览旧会话不串。
        """
        self._session_mode = mode if mode in ("ready", "phone_only", "empty", "media") else "idle"
        self._session_title = title or self._shown or self._chat
        if self._session_title:
            self._session_modes[self._session_title] = self._session_mode
        self._apply_session_controls()
        if not self.cands and not self._busy:
            self._empty_text()

    def _sync_extra_buttons(self):
        """「详细分析」「更像我一点」要有已核对的这一轮结果才可用。

        它们只改措辞、不生成新候选，服务端在 main.py 的 _on_extra 里先校验
        「有结果且已核对」。空态下按钮亮着、点下去只弹一句「请先核对并分析当前会话」，
        等于把「看起来能用」当成了能用——这里直接把可用性和那个校验对齐。
        """
        live = bool(self._shown) and self._shown == self._chat
        details_ok = live and self._reviewed
        rewrite_ok = details_ok and bool(self.cands)
        if details_ok:
            details_tip = ""
        elif not live and self._shown:
            # 服务端只认正在采集的那个会话；浏览旧会话时点它会被拒，这里先说清原因
            details_tip = f"正在浏览「{self._shown}」，切回正在采集的会话才能用"
        else:
            details_tip = "先核对并分析当前会话，再来看详细分析"
        if rewrite_ok:
            rewrite_tip = ""
        elif not live and self._shown:
            rewrite_tip = details_tip
        else:
            rewrite_tip = "先核对并分析当前会话，才能按你的原话改口吻"
        self.detailsButton.setEnabled(details_ok)
        self.rewriteButton.setEnabled(rewrite_ok)
        self.detailsButton.setToolTip(details_tip)
        self.rewriteButton.setToolTip(rewrite_tip)

    def _apply_session_controls(self):
        """只换操作入口，不改空态标题；切换会话和采集上报都要走这里。"""
        if self._session_mode == "phone_only":
            self.analyzeButton.setText("从手机粘贴并分析")
            self.rescanButton.show()
        elif self._session_mode == "empty":
            self.analyzeButton.setText("补一段记录并分析")
            self.rescanButton.show()
        elif self._session_mode == "media":
            self.analyzeButton.setText("补充上下文并分析")
            self.rescanButton.show()
        else:
            self.analyzeButton.setText("核对原文并分析")
            self.rescanButton.hide()

    def _empty_text(self):
        """空态卡片的默认文案，配好没配好两套说法；有会话状态时优先说清为什么空。"""
        configured = settings.has_key()
        if not configured:
            self.emptyTitle.setText("先设置，再开始")
            self.emptyHint.setText("配置模型和关系背景，\n让建议更贴近你们的对话。")
            self._setup_section = 2
            self._sync_setup_button_text("")
            self.setupButton.setVisible(True)
            return
        on = self.captureSwitch.isChecked()
        if self._paused or (self._waiting_app and not on):
            # 采集停着（专注时段，或父进程在等目标应用）：卡片必须说「为什么停、什么时候回来」。
            # 这条入口会被「重新读一遍会话」「存一次设置」反复调到，缺了它空态就会
            # 被刷回「等待对方的新消息」，用户当场看到两句话自相矛盾。
            # _capture_text 在 stopped 分支里不会再回调 _empty_text，不会递归。
            self._capture_text(on, self._waiting_app)
            return
        if self._setup_needed is not None:
            # 上一轮就是因为缺配置没跑起来，设置还没改：别把这张卡刷回「等待新消息」，
            # 否则用户会以为问题自己好了，再点一次分析又是同一句。
            # 采集停着/在等应用的说明优先级更高，所以放在它们后面。
            self.show_setup_needed(self._setup_needed)
            return
        title = self._session_title or self._shown
        self.emptySymbol.setText("…")
        if self._boundary:
            # 零候选是刻意为之：模型根本没被调用，界面不能只说「暂时没有可用的回复」。
            self.emptySymbol.setText("—")
            self.emptyTitle.setText("对方已经把话说到这儿了")
            self.emptyHint.setText("最近一条是明确的拒绝。这一轮刻意不生成回复，继续追发通常只会让局面更糟。\n"
                                   "若一定要回，一句「好，我尊重你的决定」就够；发不发仍由你决定。")
            self.setupButton.setVisible(False)
        elif self._session_mode == "phone_only":
            self.emptyTitle.setText(f"已连接「{title}」，电脑端没有正文" if title else "电脑端没有正文")
            self.emptyHint.setText("TT 电脑端只显示「请在手机端查看」。\n"
                                   "点「从手机粘贴并分析」，把手机里的这一轮记录贴进来；只分析，不发送。")
            self.setupButton.setVisible(False)
        elif self._session_mode == "empty":
            self.emptyTitle.setText(f"已连接「{title}」，还没有可读消息" if title else "还没有可读消息")
            self.emptyHint.setText("窗口已经连着，但这一屏还没有文字。\n"
                                   "可以等对方发消息，或点「补一段记录并分析」粘贴手机里的内容。")
            self.setupButton.setVisible(False)
        elif self._session_mode == "media":
            self.emptyTitle.setText("对方发来图片或表情")
            self.emptyHint.setText("没有识别到可读文字，助手不会猜图片内容。\n"
                                   "可以点「补充上下文并分析」，补一句对方说了什么。")
            self.setupButton.setVisible(False)
        else:
            self.emptyTitle.setText("等待对方的新消息")
            self.emptyHint.setText("保持聊天窗口打开（目标应用在设置里选）。\n收到新消息后，回复建议会出现在这里。")
            self.setupButton.setVisible(False)

    def show_setup_needed(self, section=2):
        """分析因为缺配置/参数不对而没跑起来：空态卡改成「去设置里改一下」并指到那一栏。

        和 set_status 的 error 分支不同——那里说的是「这次没成」，重试有意义；
        这里说的是「你还没配好」，重试没有意义，所以只留一个直接跳到设置页的入口。
        """
        try:
            section = max(0, min(len(self._SETTINGS_TABS) - 1, int(section)))
        except (TypeError, ValueError):
            section = 2
        self._setup_section = section
        self._setup_needed = section
        where = {
            0: ("「回复」栏", "每轮候选条数、单句字数上限、参考上下文条数这些数值越界了。"),
            1: ("「采集」栏", "目标聊天应用和填入位置在这里设置。"),
            2: ("「模型」栏", "起草来源、模型和密钥，以及「同意把对话发给我配置的模型」都在这一栏。"),
            3: ("「记忆」栏", "长期记忆的开关和授权在这里。"),
            4: ("「自检」栏", "先跑一遍自检，看看是哪一项没就绪。"),
        }.get(section, ("「模型」栏", "起草来源、模型和密钥都在这一栏。"))
        self.emptySymbol.setText("…")
        self.emptyTitle.setText("还差一步设置")
        self.emptyHint.setText(f"在{where[0]}：{where[1]}\n改完保存，回来再分析一次就行。")
        self.setupButton.setVisible(True)
        self._sync_setup_button_text(where[0])

    def _sync_setup_button_text(self, where=""):
        self.setupButton.setText(f"去{where}" if where else "前往设置")

    def invalidate_replies(self, disable=False):
        """有新消息时只标记“上次建议”，不灰按钮；只有切到别的会话/换应用才 disable。"""
        self._current = bool(self.cands) and not disable
        if disable:
            self._reviewed = False  # 换了会话/换了应用，旧结果不能拿去追问
        self._boundary = ""  # 边界只对「最近一次结果」有效，新消息一来就不再是它了
        if self.cands:
            self._set_updated("上次建议")
        for card in self.cards:
            card.set_available(self._current)
        self._sync_extra_buttons()

    def _set_updated(self, text):
        """状态行右边那行小字。tooltip 只在有字时挂。

        空标签挂着 tooltip，UI Automation 会把 tooltip 当成它的名字念出来——
        实测屏幕阅读器会在空态念一句「这一屏建议的生成时间」，像是真有内容。
        """
        self.updated.setText(text)
        self.updated.setToolTip("这一屏建议的生成时间" if text else "")

    def set_status(self, text, kind="idle", retryable=False):
        colors = {"idle": _MUTED, "busy": _GREEN, "success": _GREEN,
                  "warning": "#93611d", "error": "#b44832"}
        markers = {"idle": "●", "busy": "●", "success": "✓", "warning": "!", "error": "!"}
        qss = f"BodyLabel {{ color: {colors.get(kind, _MUTED)}; background: transparent; }}"
        setCustomStyleSheet(self.status, qss, qss)
        self.status.setText(f"{markers.get(kind, '●')}  {text}")
        self.retryButton.setVisible(kind == "error" and retryable)
        if kind == "error" and self._busy:
            self.set_busy(False)
        if kind == "error" and not self.cands:
            self.emptyTitle.setText("暂时没有可用的回复")
            self.emptyHint.setText("请按上方提示处理。收到新的对方消息后会再次尝试。")
            if not settings.has_key():
                self._setup_section = 2
                self._sync_setup_button_text("")
            self.setupButton.setVisible(not settings.has_key())

    def _toggle_history(self):
        self.feed.setVisible(self.feed.isHidden())
        self._history_title()

    def _history_title(self):
        action = "展开" if self.feed.isHidden() else "收起"
        count = self.counts.get(self._shown, 0)
        self.historyButton.setText(f"{action}聊天记录" + (f" · {count}" if count else ""))

    def log(self, line):
        """采集状态行：只进正在看的那个会话，不按会话存。"""
        bar = self.feed.verticalScrollBar()
        follow = self.feed.isHidden() or bar.value() >= bar.maximum() - 4
        self.feed.appendPlainText(line)
        if follow:
            bar.setValue(bar.maximum())

    def log_message(self, who, text, timestamp=None, chat=None):
        """按会话存一份；只有正在看的那个会往显示区里写。"""
        chat = chat or self._shown
        speaker = "对方" if who == "her" else "我"
        timestamp = timestamp or datetime.now().strftime("%H:%M")
        self.counts[chat] = self.counts.get(chat, 0) + 1
        lines = self.feeds.setdefault(chat, [])
        lines.append(f"{timestamp}  {speaker}\n{text}\n")
        del lines[:-_LOG_LINES]
        if who == "her":
            self.hers[chat] = text
        self._add_chat(chat)
        if chat != self._shown:
            return
        self.log(lines[-1])
        if who == "her":
            self._show_latest(text)
        self._history_title()

    def _show_latest(self, text):
        self.latest.setText(text if len(text) <= 120 else text[:120] + "…")
        self.latest.setToolTip(text)
        self.context.show()

    def current_chat(self):
        """界面上正在看的会话（不一定是目标应用当前开着的那个）。"""
        return self._shown

    def clear_chat(self, title):
        """删除一个会话的运行时缓存；只影响这个会话，不动其他会话和磁盘。"""
        if not title:
            return
        self.feeds.pop(title, None)
        self.hers.pop(title, None)
        self.counts.pop(title, None)
        self._session_modes.pop(title, None)
        self._drafts.forget(title)  # 清记录就是清干净，草稿也一并忘掉
        if self._shown == title:
            self.feed.clear()
            self.context.hide()
            self.show_cached(None)  # feeds 已删，回到空态
            self._session_mode = "idle"
            self._apply_session_controls()

    def reset_chat_state(self):
        """Remove the previous app's cached UI when switching WeChat/QQ."""
        self.invalidate_replies(disable=True)
        self._session_mode, self._session_title = "idle", ""
        self._session_modes.clear()
        self._chat = self._shown = ""
        for cache in (self.feeds, self.hers, self.counts):
            cache.clear()
        self.chatBox.blockSignals(True)
        self.chatBox.clear()
        self.chatBox.blockSignals(False)
        self.feed.clear()
        self.context.hide()
        self.draftBar.hide()
        self._history_title()
        self._follow_text()
        self.show_cached(None)

    def set_chat(self, title):
        """目标应用切到了哪个会话：登记进下拉框并自动跟过去，不触发用户选择的回调。"""
        if not title:
            return
        browsing = self._shown != self._chat  # 正看着的就是它、但之前是「浏览中」：也得重画，把填入放开
        self._chat = title
        self._add_chat(title)
        if title != self._shown or browsing:
            self.chatBox.blockSignals(True)
            self.chatBox.setCurrentIndex(self.chatBox.findText(title))
            self.chatBox.blockSignals(False)
            self._switch_to(title)
        self._follow_text()

    def _add_chat(self, title):
        """新会话自动进下拉框；addItem 添第一条时会自己选中，别让它触发切换。"""
        if not title or self.chatBox.findText(title) >= 0:
            return
        self.chatBox.blockSignals(True)
        self.chatBox.addItem(title)
        self.chatBox.blockSignals(False)

    def _on_chat_selected(self, index):
        """用户自己挑了一个会话：只换看的内容，目标应用那边不动。"""
        title = self.chatBox.itemText(index)
        if title and title != self._shown:
            self._switch_to(title)

    def _switch_to(self, title):
        """换正在看的会话：记录、对方最近说、条数、上次的建议一起换过去。"""
        self._shown = title
        self._session_title = title
        self._session_mode = self._session_modes.get(title, "idle")
        self._apply_session_controls()
        self.feed.clear()
        for line in self.feeds.get(title, []):
            self.feed.appendPlainText(line)
        her = self.hers.get(title)
        if her:
            self._show_latest(her)
        else:
            self.context.hide()
        self._history_title()
        self._follow_text()
        self.show_cached(self.result_of(title) if self.result_of else None)
        self._render_draft()
        self._update_tray_tip()

    def _follow_text(self):
        self.chatFollow.setText(("跟随应用" if self._shown == self._chat else "浏览中") if self._chat else "")

    def show_cached(self, result):
        """把某个会话上次的结果放回界面；没有就回到空态。浏览别的会话时只给看不给填——
        目标应用当前开着的不是它，填进去就串会话了。"""
        if result:
            self.show(result)
        else:
            self.cands = []
            self._boundary = ""
            self._clear_cards()
            self.insight.hide()
            self.referenceNote.hide()
            self.empty.show()
            self._set_updated("")
            self._reviewed = False
            self._empty_text()
            self._sync_extra_buttons()  # 空态：两个附加按钮不可用
        self._render_draft()
        if self._shown != self._chat:
            self.invalidate_replies(disable=True)
            self.set_status(f"正在浏览「{self._shown}」，只看不填；目标应用切回它才能用。")

    def show(self, result):
        """按推荐顺序展示，按钮始终绑定 candidates 的原始索引。"""
        self._setup_needed = None  # 真的出结果了，之前「还差一步设置」的提示就作废
        self.cands = result["candidates"]
        self.set_busy(False)
        self._current = bool(self.cands)
        self._reviewed = bool(result.get("reviewed_messages"))
        self._sync_extra_buttons()
        self._clear_cards()
        best = result.get("best_index", 0)
        if best not in range(len(self.cands)):
            best = 0
        raw_scores = result.get("scores") or []
        scores = [raw_scores[i] if i < len(raw_scores) else None for i in range(len(self.cands))]
        if not any(scores):  # 全 0/None（旧结果或接口未返回）就不展示百分比
            scores = [None] * len(self.cands)
        raw_notes = result.get("candidate_notes") or []
        notes = [raw_notes[i] if i < len(raw_notes) else None for i in range(len(self.cands))]
        # 按概率降序排，推荐位（API 给的 choice）强制第一，同分按原索引
        order = sorted(range(len(self.cands)), key=lambda i: (i != best, -(scores[i] or 0), i))
        for position, index in enumerate(order):
            card = _ReplyCard(self, index, recommended=index == best, number=position,
                              score=scores[index], note=notes[index])
            self.replyBox.addWidget(card)
            self.cards.append(card)
        self._boundary = str(result.get("boundary") or "")
        self.insightTitle.setText("对话参考")
        reading = result.get("goutou") or {}
        action = reading.get("action") or ""
        self.summary.setText(action or "本轮建议")
        decision = result.get("strategy_decision") or {}
        if decision:
            weight = decision.get("confidence")
            if decision.get("method") == "deepseek_logprobs":
                kind = f"策略选择权重 {weight:.1%}" if isinstance(weight, (int, float)) else "策略权重暂不可用"
            else:
                kind = (f"判断把握 {weight:.0%}（模型自评）" if isinstance(weight, (int, float))
                        else "模型自评把握未给出")
            used = (result.get("multichat_core") or {}).get("memory_items") or 0
            memory_text = f" · 参考了 {used} 条长期记忆" if used else ""
            self.strategyInfo.setText(
                f"开源策略 · {decision.get('strategy', '')} · {kind}{memory_text}；不是回复成功率")
        elif self._boundary:
            # 边界短路发生在任何模型调用之前，说「开源策略」会让人以为模型真判断过。
            self.strategyInfo.setText("边界优先 · 这一轮没有调用模型")
        else:
            self.strategyInfo.setText("开源策略判断")
        confidence = reading.get("intent_confidence")
        confidence_text = f" · 判断把握 {confidence:.0%}（模型估计）" if confidence is not None else ""
        self.intent.setText("对方可能的意图 · " + (reading.get("intent") or "暂未判断") + confidence_text)
        facts = reading.get("facts") or []
        original = result.get("original") or []
        parts = []
        if original:
            parts.append("本轮原话（核对页确认）")
            parts.extend(("我：" if row.get("who") == "me" else "对方：") + str(row.get("text", ""))
                         for row in original)
            parts.append("判断依据（模型整理，含推断）")
        else:
            parts.append("判断依据（模型整理，含推断）")
        parts.extend(str(fact) for fact in facts)
        if reading.get("unknown"):
            parts.append("仍未知 · " + str(reading.get("unknown")))
        if reading.get("evidence_note"):
            parts.append(str(reading.get("evidence_note")))
        self.evidence.setText("\n".join(parts) if reading else "")
        self.nextStep.setText("下一步 · " + reading.get("next_step", "") +
                              "\n停止条件 · " + reading.get("stop_condition", "") if reading else "")
        self.empty.setVisible(not self.cands)
        if not self.cands:
            self._empty_text()  # 边界/会话状态都在变，空态文案要跟着重算
        # 只有真的读出了东西才摆这张卡。模型没给解读时它只剩「本轮建议 / 对方可能的意图 ·
        # 暂未判断」这类占位话，占一屏还让人以为判断过了。
        self.insight.setVisible(bool(action or facts or reading.get("intent") or decision or self._boundary))
        self.referenceNote.setVisible(bool(self.cands) and not self._compact)
        self._set_updated(datetime.now().strftime("%H:%M") + " 更新")
        if self.cands:
            self.set_status("建议已更新，选一句适合你的回复", "success")
        elif self._boundary:
            self.set_status("对方明确拒绝了继续联系；这一轮刻意不生成回复", "warning")
        else:
            self.set_status("这轮建议不回复；先核对原文和边界。" if reading else
                            "未生成可用回复，请等待下一条新消息。", "warning" if reading else "error")

    def show_details(self, content, heading="详细分析"):
        dialog = _FitDialog(self.win)
        dialog.setWindowTitle("MultiChat AI · " + heading)
        layout = _dialog_body(dialog)
        layout.addWidget(_label(heading, 20, "#24382d", True))
        editor = QPlainTextEdit(dialog)
        editor.setReadOnly(True)
        editor.setPlainText(content)
        layout.addWidget(editor, 1)
        note = _label("模型估计仅供参考；请结合已核对原文和真实行动判断。", 11, _MUTED)
        layout.addWidget(note)
        close = PushButton("关闭", dialog)
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        _settle_dialog(dialog, *_dialog_size(self.win, 600, 650))
        dialog.exec()

    def _clear_cards(self):
        for card in self.cards:
            self.replyBox.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []

    def after(self, ms, fn):
        QTimer.singleShot(ms, fn)

    def run(self):
        self.app.exec()
