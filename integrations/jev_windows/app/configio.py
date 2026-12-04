# -*- coding: utf-8 -*-
"""config.json 的读写。

两个必须解决的问题：

1. open(path, "w") 会先把文件截断再写。写到一半断电/被强杀，config.json 就是空的，
   用户所有设置全丢。改成「写临时文件 → fsync → os.replace」，任何时刻文件都是完整的。
2. 文件被外部改坏（手动编辑漏了逗号、磁盘错误）时，旧代码直接当空配置处理，
   用户下次保存就把坏内容覆盖掉了。先备份成 .broken 再回默认值，用户还有得救。
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path


def read_json(path, default=None) -> dict:
    """读一个 JSON 对象；不存在/坏掉/不是对象一律回默认值，绝不抛异常。"""
    fallback = dict(default or {})
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return fallback
    return data if isinstance(data, dict) else fallback


def atomic_write_json(path, data) -> None:
    """原子写：要么是旧的完整内容，要么是新的完整内容，没有中间态。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)


def backup_broken(path) -> str:
    """把解析不了的文件挪到 .broken-时间戳，返回备份路径；文件正常或不存在返回空串。"""
    target = Path(path)
    if not target.exists():
        return ""
    try:
        with open(target, encoding="utf-8") as handle:
            json.load(handle)
        return ""
    except (OSError, ValueError):
        pass
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = target.with_name(f"{target.name}.broken-{stamp}")
    try:
        shutil.copy2(target, backup)
    except OSError:
        return ""
    return str(backup)


def merge(path, changes: dict) -> dict:
    """读-合并-原子写。changes 里值为 None 的键原样保留（调用方的「不修改」语义）。"""
    data = read_json(path)
    data.update({key: value for key, value in changes.items() if value is not None})
    atomic_write_json(path, data)
    return data
