# -*- coding: utf-8 -*-
"""采集自愈的节奏表：目标应用被关掉、重开之后，自己把采集接回来。

真实场景里这不是异常，是每天都会发生的事——用户合上微信去吃个饭，回来重新打开；
或者微信自己更新重启了一次。旧行为是子进程一停就只把开关拨回去，用户得自己记得再拨一次，
忘了就一整天以为助手坏了。

这里只做一件事：决定「下一次值得什么时候再找一次窗口」，不碰 Qt、不碰 win32，可以离线单测。
节奏是前几次密一点（刚重开应用时窗口马上就有），之后降到每分钟一次慢慢等——
用户可能一小时后才回来，那时候「已经放弃」才是真的坏体验。
"""
from __future__ import annotations

BACKOFF = (3.0, 6.0, 12.0, 25.0, 45.0, 60.0)  # 第 N 次重试前等多久，之后一直用最后一个
LOUD_TRIES = 3  # 前几次值得写进聊天记录；后面每分钟一条会把记录刷满


class Watch:
    """一次「断了 → 重连」的过程。只要用户没关采集，就一直在等，只是越等越慢。"""

    def __init__(self, backoff=BACKOFF):
        self.backoff = tuple(float(x) for x in backoff if float(x) > 0) or (3.0,)
        self.reset()

    def reset(self):
        """接上了（或者用户自己接管了）：计数归零，下次从最快的那一档重新开始。"""
        self.tries = 0
        self.due_at = None
        self.armed = False

    def stop(self):
        """用户关掉采集 / 退出程序：不要再自己活过来。"""
        self.reset()

    def delay_for(self, tries):
        """第 tries 次尝试要等多久（tries 从 1 开始）。"""
        return self.backoff[min(max(0, int(tries) - 1), len(self.backoff) - 1)]

    def arm(self, now):
        """采集断了：记一次尝试并安排下一次。返回这次要等多久（秒）。"""
        self.tries += 1
        delay = self.delay_for(self.tries)
        self.armed = True
        self.due_at = now + delay
        return delay

    def due(self, now):
        return self.armed and self.due_at is not None and now >= self.due_at

    def failed(self, now):
        """这次窗口还没回来：按退避再排一次。返回 (还要不要等, 下次等多久)。"""
        return True, self.arm(now)

    @property
    def loud(self):
        """这次失败值得写进聊天记录吗：前几次写，之后不再刷屏。"""
        return self.tries <= LOUD_TRIES
