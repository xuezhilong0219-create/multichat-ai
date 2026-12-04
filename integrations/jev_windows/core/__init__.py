# -*- coding: utf-8 -*-
"""Windows 端逻辑层：桥接、运行时、按需能力、模型清单。

**sys.path 补丁放在这里**：这个包里的模块要 import 仓库根目录的 `multichat_core`，
而客户端是「cd integrations/jev_windows 再 python main.py」跑的，工作目录里没有它。
之前只有 `core/windows_runtime.py` 自己补，于是任何先 import 别的 core 模块
（例如 CI 里的 `import core.experience`）都会 ModuleNotFoundError。
放在包初始化里，只要 import 了 core 下任何东西就补齐，不再依赖导入顺序。
"""
import sys
from pathlib import Path

_FROZEN = bool(getattr(sys, "frozen", False))
# 打包后代码在 _MEIPASS 里；源码运行时 core/ -> jev_windows -> integrations -> 仓库根
REPO_ROOT = (Path(getattr(sys, "_MEIPASS", "")) if _FROZEN
             else Path(__file__).resolve().parents[3])

if not _FROZEN and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
