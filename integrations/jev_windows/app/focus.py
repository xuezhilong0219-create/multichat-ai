# -*- coding: utf-8 -*-
"""专注时段（暂停分析）的时间口径。

为什么单独一个模块：这段逻辑有两个坑，都不该靠「在界面里试一下」发现。

1. **暂停不是关闭**。关闭采集之后程序看起来一样，但用户心里想的是「等我回来接着用」，
   所以到点必须自己接上；而且接上时不能把已累计的记录清掉。
2. **倒计时要说得像人话**。`3600` 秒这种数字出现在状态栏里，用户还得自己换算；
   「约 1 小时」和「剩 12 分钟」是两种不同的心理预期，前者不该精确到秒。

纯函数、不碰 Qt、不读系统时间：调用方把 now 传进来，tests/ 里可以直接钉死时间点。
"""
from __future__ import annotations

DEFAULT_MINUTES = (30, 60)  # 界面上直接给的两档；0 = 直到用户手动恢复
MAX_MINUTES = 8 * 60  # 再长就不如直接关掉程序了，防止 config 里出现荒谬的值


def deadline(now: float, minutes: int) -> float | None:
    """算出这次暂停到什么时候结束；minutes<=0 表示不定时，返回 None。"""
    try:
        span = int(minutes)
    except (TypeError, ValueError):
        span = 0
    if span <= 0:
        return None
    span = min(span, MAX_MINUTES)
    return float(now) + span * 60.0


def remaining(now: float, until: float | None) -> int | None:
    """还剩几秒；不定时暂停返回 None（表示「直到手动恢复」），已经到点返回 0。"""
    if until is None:
        return None
    try:
        left = float(until) - float(now)
    except (TypeError, ValueError):
        return 0
    return max(0, int(left + 0.999))  # 向上取整：还剩 0.4 秒时显示「1 秒」，别提前说恢复


def expired(now: float, until: float | None) -> bool:
    """到点了吗。不定时暂停永远不到点。"""
    left = remaining(now, until)
    return left is not None and left <= 0


def span_text(seconds: int) -> str:
    """把秒数说成人话：59 秒 / 12 分钟 / 1 小时 5 分钟。"""
    try:
        seconds = max(0, int(seconds))
    except (TypeError, ValueError):
        return ""
    if seconds < 60:
        return f"{seconds} 秒"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rest = divmod(minutes, 60)
    return f"{hours} 小时" + (f" {rest} 分钟" if rest else "")


def summary(now: float, until: float | None) -> str:
    """一句话说明当前暂停状态：状态栏、托盘提示、设置页按钮共用同一句，口径不会打架。"""
    left = remaining(now, until)
    if left is None:
        return "已暂停分析，直到你手动恢复"
    if left <= 0:
        return "暂停已到期，正在恢复分析"
    return f"已暂停分析，约 {span_text(left)}后自动恢复"


def button_text(paused: bool, now: float, until: float | None) -> str:
    """设置页那个按钮的文案：没暂停时是「暂停 30 分钟」，暂停中是「恢复（剩 12 分钟）」。

    这里必须显式传 paused：until 为 None 同时代表「没暂停」和「不定时暂停」，
    只凭 until 判断会把「一直暂停」显示成「暂停」，点一下反而更糊涂。
    """
    if not paused:
        return "暂停 30 分钟"
    left = remaining(now, until)
    if left is None or left <= 0:
        return "恢复分析"
    return f"恢复分析（剩 {span_text(left)}）"
