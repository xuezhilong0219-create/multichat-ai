# -*- coding: utf-8 -*-
"""单实例保护。

用命名互斥体而不是锁文件：进程被任务管理器强杀时，互斥体由内核随句柄一起释放，
下一次启动立刻能拿到；锁文件会留下一个「幽灵锁」，用户之后每次双击都打不开，
还得自己去删文件（这是最容易被骂的设计）。

名字用 Local\\ 前缀：只在当前登录会话里唯一，不需要管理员权限。
用 Global\\ 的话标准用户没权限创建，反而会让第二个实例照样起来。

第二次双击不只是「退出」：要把它叫到前面来，否则用户会以为程序没开。
"""
from __future__ import annotations

import sys

NAME = "Local\\MultichatAIDesktopWindows"
# RegisterWindowMessage 保证同一字符串在全系统拿到同一个消息号，不会和别的程序撞车
WAKE = "MultichatAIDesktopWindows.Activate"

_ERROR_ALREADY_EXISTS = 183


def acquire(name: str = NAME):
    """抢到实例锁返回句柄（要一直持有到进程退出）；已经有实例在跑返回 None。

    非 Windows 一律返回一个假句柄：这个项目只在 Windows 上跑，别的平台不该因为
    少了个互斥体就起不来（非 Windows 环境下直接放行）。
    """
    if sys.platform != "win32":
        return object()
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return object()  # 创建失败（极少见）时宁可放行，也不要让用户打不开自己的程序
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def release(handle) -> None:
    """显式释放；不调用也行，进程退出时内核会收。"""
    if handle is None or sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
    except OSError:
        pass


def wake_message() -> int:
    """那条「叫醒已有实例」的自定义窗口消息号；非 Windows 返回 0。"""
    if sys.platform != "win32":
        return 0
    import ctypes

    return int(ctypes.WinDLL("user32", use_last_error=True)
               .RegisterWindowMessageW(ctypes.c_wchar_p(WAKE)))


def find_window(title: str = "MultiChat AI"):
    """按标题前缀找一个顶层窗口，含隐藏/最小化的。找不到返回 None。

    这里**不能**用 IsWindowVisible 过滤：点 × 之后窗口是隐藏到托盘的（hide()），
    可见性为假。按可见性筛的话用户再双击图标会得到一个「什么都不发生」的结果，
    看起来就像程序坏了。隐藏的顶层窗口照样能被 EnumWindows 枚举出来。
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _visit(hwnd, _param):
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if buffer.value.startswith(title):
            found.append(hwnd)
        return True

    try:
        user32.EnumWindows(_visit, 0)
    except OSError:
        return None
    return found[0] if found else None


def activate_existing(title: str = "MultiChat AI") -> bool:
    """让已经在跑的那个实例把窗口显示出来，返回是否通知到了。

    为什么不直接对它的 hwnd 调 ShowWindow：窗口是 Qt 创建的，用 Win32 强行显示之后
    Qt 内部仍认为它「不可见」（isVisible() 为假），之后 toggle_window 的判断会错位，
    表现成「按热键第一次没反应」。
    发一条自定义消息过去，让它自己调 reveal()，Qt 和系统的状态就永远一致。
    """
    if sys.platform != "win32":
        return False
    import ctypes

    hwnd = find_window(title)
    if hwnd is None:
        return False
    message = wake_message()
    if not message:
        return False
    try:
        ctypes.WinDLL("user32", use_last_error=True).PostMessageW(hwnd, message, 0, 0)
    except OSError:
        return False
    return True


def watch(app, callback) -> bool:
    """监听那条唤醒消息，收到就回调（通常是 reveal）；返回是否装上了。

    和 hotkey.install 各自装一个 native 事件过滤器：Qt 允许并存多个，互不影响。
    """
    if sys.platform != "win32":
        return False
    message = wake_message()
    if not message:
        return False
    import ctypes
    import ctypes.wintypes
    from PySide6.QtCore import QAbstractNativeEventFilter

    _KINDS = (b"windows_generic_MSG", "windows_generic_MSG")

    class _Filter(QAbstractNativeEventFilter):
        def nativeEventFilter(self, event_type, payload):
            if event_type in _KINDS:
                try:
                    msg = ctypes.wintypes.MSG.from_address(int(payload))
                except (TypeError, ValueError):
                    return False, 0
                if msg.message == message:
                    callback()
            return False, 0

    watcher = _Filter()
    app.installNativeEventFilter(watcher)
    setattr(app, "_single_watcher", watcher)  # 挂住引用，别被 GC 收掉
    return True
