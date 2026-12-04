# -*- coding: utf-8 -*-
"""全局热键。

顶层不 import Qt：解析是纯函数，tests/ 要在没有 PySide6 的环境里跑。
Qt 的事件过滤器在 install() 里按需构造——类定义写在函数内部，保证模块被导入时不碰 Qt。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes  # noqa: F401  纯 ctypes，不涉及 Qt；MSG 结构体从这里取
import sys

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

DEFAULT = "Ctrl+Alt+G"

_MODS = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "control": MOD_CONTROL, "shift": MOD_SHIFT,
         "win": MOD_WIN, "meta": MOD_WIN, "super": MOD_WIN, "cmd": MOD_WIN}

_KEYS = {chr(code): code for code in range(ord("A"), ord("Z") + 1)}
_KEYS.update({chr(code): code for code in range(ord("0"), ord("9") + 1)})
_KEYS.update({f"F{n}": 0x6F + n for n in range(1, 25)})
_KEYS.update({
    "SPACE": 0x20, "空格": 0x20, "TAB": 0x09, "ENTER": 0x0D, "回车": 0x0D,
    "ESC": 0x1B, "ESCAPE": 0x1B, "\\": 0xDC, "-": 0xBD, "=": 0xBB, ",": 0xBC,
    ".": 0xBE, "/": 0xBF, ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD,
})


def parse(spec: str):
    """'Ctrl+Alt+G' → (修饰键位掩码, 虚拟键码)。不合法一律 ValueError，文案直接给用户看。"""
    text = (spec or "").strip()
    if not text:
        raise ValueError("热键不能为空")
    parts = [p.strip() for p in text.replace(" ", "+").replace("-", "+").split("+") if p.strip()]
    if not parts:
        raise ValueError("热键格式不正确，例如 Ctrl+Alt+G")
    mods, keys = 0, []
    for part in parts:
        low = part.lower()
        if low in _MODS:
            mods |= _MODS[low]
            continue
        code = _KEYS.get(part.upper())
        if code is None:
            raise ValueError(f"认不出「{part}」这个键")
        keys.append(code)
    if not mods:
        raise ValueError("至少要带一个修饰键（Ctrl / Alt / Shift / Win）")
    if len(keys) != 1:
        raise ValueError("只能有一个主键，例如 Ctrl+Alt+G")
    return mods, keys[0]


def describe(mods: int, vk: int) -> str:
    """把位掩码还原成能显示给用户的字符串。"""
    names = []
    for bit, name in ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win")):
        if mods & bit:
            names.append(name)
    for key, code in sorted(_KEYS.items()):
        if code == vk and key.isascii():
            names.append(key)
            break
    return "+".join(names)


def normalize(spec: str) -> str:
    """校验并规范化；不合法抛 ValueError。整条链路只认这个结果。"""
    return describe(*parse(spec)) if (spec or "").strip() else ""


def install(app, spec, callback, ident: int = 1):
    """注册全局热键，返回可 stop() 的句柄；被占用/非 Windows 返回 None。

    用 RegisterHotKey(hwnd=None)：消息发到本线程的消息队列，由 Qt 的 native 事件过滤器接住，
    不需要自己开热键线程，也不吃 Windows 消息循环。
    """
    if sys.platform != "win32":
        return None
    try:
        mods, vk = parse(spec)
    except ValueError:
        return None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if not user32.RegisterHotKey(None, ident, mods | MOD_NOREPEAT, vk):
        return None

    from PySide6.QtCore import QAbstractNativeEventFilter

    # Qt 把窗口消息叫 windows_generic_MSG，而 RegisterHotKey(hwnd=None) 发的是**线程**消息，
    # Qt 那边归到 windows_dispatcher_MSG。只认前一个的话热键注册成功却永远收不到——两个都得认。
    _KINDS = (b"windows_generic_MSG", "windows_generic_MSG",
              b"windows_dispatcher_MSG", "windows_dispatcher_MSG")

    class _Filter(QAbstractNativeEventFilter):
        def nativeEventFilter(self, event_type, message):
            if event_type in _KINDS:
                try:
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                except (TypeError, ValueError):
                    return False, 0
                if msg.message == WM_HOTKEY and int(msg.wParam) == ident:
                    callback()
            return False, 0

    watcher = _Filter()
    app.installNativeEventFilter(watcher)

    class _Handle:
        stopped = False

        def stop(self):
            if self.stopped:
                return
            self.stopped = True
            try:
                app.removeNativeEventFilter(watcher)
            except (RuntimeError, TypeError):
                pass
            try:
                user32.UnregisterHotKey(None, ident)
            except OSError:
                pass

    return _Handle()
