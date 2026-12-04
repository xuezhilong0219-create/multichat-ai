# -*- coding: utf-8 -*-
"""开机自启：只写 HKCU 的 Run 键。

不装服务、不求管理员权限、不写死的计划任务——那三样都会让用户觉得"这软件很重"。
用户勾上就多一条注册表值，取消就删掉，删干净不留残渣。
"""
from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "MultichatAIDesktop"
_ROOT = Path(__file__).resolve().parent.parent  # integrations/jev_windows
_MAIN = _ROOT / "main.py"


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def command() -> str:
    """启动这一份程序该用的命令行。

    frozen 的 exe 直接指自己；开发态指当前解释器 + main.py。
    解释器优先换成同目录的 pythonw.exe——没有控制台黑框，双击才像个应用。
    路径一律带引号，装在带空格的目录里也不会被拆成两个参数。
    """
    if _frozen():
        return f'"{Path(sys.executable)}"'
    python = Path(sys.executable)
    windowed = python.with_name("pythonw.exe")
    launcher = windowed if windowed.exists() else python
    return f'"{launcher}" -B "{_MAIN}"'


def _open(write: bool):
    import winreg
    access = winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE if write else winreg.KEY_QUERY_VALUE
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)


def registered() -> str:
    """注册表里当前记的命令行；没有这一条就返回空串。"""
    try:
        import winreg
    except ImportError:
        return ""
    try:
        with _open(False) as key:
            value, _ = winreg.QueryValueEx(key, NAME)
    except OSError:
        return ""
    return str(value or "").strip()


def enabled() -> bool:
    """只要有一条非空命令就算开着；指向旧版本的也算——用户勾着就说明他想要。"""
    return bool(registered())


def stale() -> bool:
    """记的是别处的路径（换过目录、换过解释器），下次开机启动的是旧程序。"""
    current = registered()
    return bool(current) and current.lower() != command().lower()


def apply(on: bool) -> bool:
    """开或关，返回**实际生效后**的状态。

    写失败（组策略禁了 Run 键、注册表只读）时返回 False，
    调用方据此把开关拨回去，不能让界面显示"已开启"而实际没开。
    """
    try:
        import winreg
    except ImportError:
        return enabled()
    try:
        with _open(True) as key:
            if on:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command())
            else:
                try:
                    winreg.DeleteValue(key, NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        return enabled()
    return enabled() == bool(on)


def repair() -> None:
    """启动时顺手把指向旧路径的那条改写成当前路径。静默失败，不影响启动。"""
    if stale():
        apply(True)
