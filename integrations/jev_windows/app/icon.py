# -*- coding: utf-8 -*-
"""应用图标与任务栏身份。

两个坑都在这里一并解决：

1. 打包后 `__file__` 指向临时解包目录，图标必须按 exe 目录找；源码运行时按模块上级目录找。
2. Windows 任务栏按 AppUserModelID 归组。不显式设置时，python.exe 跑起来的窗口会被塞进
   「Python」那一组，图标显示成 Python 的，用户右键任务栏找不到自己的程序。
"""
from __future__ import annotations

import os
import sys

APP_ID = "MultichatAI.Desktop.Windows"
APP_NAME = "MultiChat AI"

_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ICO = os.path.join(_ROOT, "assets", "icon.ico")
PNG = os.path.join(_ROOT, "assets", "icon.png")


def path() -> str:
    """优先 .ico（Windows 会挑最合适的尺寸）；没有就退 .png；都没有返回空串。"""
    for candidate in (ICO, PNG):
        if os.path.isfile(candidate):
            return candidate
    return ""


def set_app_id(app_id: str = APP_ID) -> bool:
    """设置进程的 AppUserModelID；非 Windows 或调用失败返回 False，绝不影响启动。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        shell = ctypes.windll.shell32
        # HRESULT 是 32 位有符号，不声明 restype 会被截成负数，S_OK(0) 反而判成失败
        shell.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        return shell.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id)) == 0
    except Exception:
        return False
