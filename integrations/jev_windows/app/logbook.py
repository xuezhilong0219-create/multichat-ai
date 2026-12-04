# -*- coding: utf-8 -*-
"""唯一的落盘日志：data/app.log。

为什么要它有：用户卡住时最有用的两句话是「屏幕上刚才那句提示是什么」和「日志里有没有堆栈」，
而界面上的提示一刷新就没了。所以凡是用户看得见的失败——填入失败、设置保存失败、采集停掉、
分析失败——都往这里补一行，一个文件、一条路径，用户能直接把文件发过来。

写日志本身绝不能抛：磁盘满、目录只读、文件被别的进程占着，都只是「这次没记下来」，
不能因为记日志把一次本来还能用的人工操作变成崩溃。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

MAX_BYTES = 1_000_000       # 一个文件最多 1MB，超了滚成 app.log.1
DETAIL_CHARS = 800          # 堆栈压成一行后最多留这么多字，够定位，又不至于把日志撑爆

_ROOT = (Path(sys.executable).parent if getattr(sys, "frozen", False)
         else Path(__file__).resolve().parent.parent)


def path() -> Path:
    """日志文件的绝对路径。界面上的「打开日志」和这里必须指向同一个文件。"""
    return _ROOT / "data" / "app.log"


SECRET_ENVS = ("GOUTOU_LLM_API_KEY", "GOUTOU_DEEPSEEK_STRATEGY_KEY")


def _redact(text: str) -> str:
    """把本项目的两把 Key 从任意文本里抹掉再落盘。

    为什么日志要脱敏：这份文件是用户报障时唯一会发出来的东西，而网关报错
    经常把请求头或完整 URL 拼进异常消息——一个把 Key 写进 message 的封装
    就能让密钥跟着日志流出去。

    日志模块要能在只 import app 的场合（check_ui、单元测试）单独跑起来，
    所以这里只认两个环境变量名，不做任何跨包 import——名字与
    core/providers.py 的 LLM_ENV / DEEPSEEK_STRATEGY_ENV 对齐。
    短于 8 个字符的值不替换：那不是真 Key，替换了反而把正常文字抹花。
    """
    out = str(text)
    for env in SECRET_ENVS:
        key = os.environ.get(env) or ""
        if len(key) >= 8 and key in out:
            out = out.replace(key, "[REDACTED]")
    return out


def _one_line(text: str, limit: int = DETAIL_CHARS) -> str:
    """把多行堆栈压成一行：日志按行读，堆栈一换行就再也对不上哪行属于哪次失败。"""
    flat = " ".join(str(text).split())
    return flat[:limit] + ("…" if len(flat) > limit else "")


def _rotate(target: Path) -> None:
    """超了就滚一份 .log.1，只留一代：日志是给人看最近一次失败的，不是审计留档。"""
    try:
        if target.exists() and target.stat().st_size > MAX_BYTES:
            target.replace(target.with_suffix(".log.1"))
    except OSError:
        pass


def write(text: str, *, detail: str = "", level: str = "error") -> None:
    """记一条。detail 通常是 traceback；level 用 error/warn/info 三个词就够，别再造枚举。"""
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} [{level}] {_one_line(_redact(text), 400)}"
    if detail:
        line += "\n" + " " * 20 + _one_line(_redact(detail))
    try:
        target = path()
        target.parent.mkdir(parents=True, exist_ok=True)
        _rotate(target)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def recent(limit: int = 40) -> list[str]:
    """读最后几行给「诊断信息」用。读不到就是空列表——诊断窗自己不能因为读日志失败而空着。"""
    try:
        target = path()
        if not target.exists():
            return []
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            rows = fh.read().splitlines()
        return rows[-max(1, int(limit)):]
    except OSError:
        return []


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        _ROOT = Path(tmp)
        write("第一条", level="info")
        write("第二条\n带换行", detail="Traceback (most recent call last):\n  File \"x.py\"\nValueError: 坏了")
        rows = recent(10)
        assert len(rows) == 3, rows
        assert "[info] 第一条" in rows[0] and rows[0].startswith("20")
        assert "ValueError" in rows[2]
        assert path().parent.is_dir()
        assert path().name == "app.log"
        _ROOT = Path(tmp) / "missing-deep"      # 目录不存在也要自己建出来
        write("建目录")
        assert recent(1)[0].endswith("建目录")
    print("logbook ok")
