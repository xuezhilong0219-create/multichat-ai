# -*- coding: utf-8 -*-
"""每会话的草稿记忆：切走再切回来，上次填的那句还在。

只放内存，不落盘。草稿是从对话里生成的内容，写进 config.json 就等于把聊天内容留在了磁盘上，
跟「不保存完整聊天」的产品承诺冲突。程序关掉就忘，是刻意的。
"""
from __future__ import annotations

import time

LIMIT = 48  # 最多记几个会话，超了先扔最久没动过的


class DraftBook:
    def __init__(self, limit: int = LIMIT):
        self.limit = max(1, int(limit))
        self._rows = {}  # 会话名 -> (文本, 时间戳)

    def remember(self, key: str, text: str, *, now: float | None = None) -> None:
        """记下这个会话刚填进去的草稿；空文本等于忘掉。"""
        if not key:
            return
        cleaned = (text or "").strip()
        if not cleaned:
            self._rows.pop(key, None)
            return
        self._rows[key] = (cleaned, time.monotonic() if now is None else now)
        self._prune()

    def last(self, key: str):
        """(文本, 时间戳)；没记过就是 None。界面要显示"多久之前填的"才用得上时间。"""
        return self._rows.get(key)

    def age(self, key: str, *, now: float | None = None) -> float:
        """这条草稿是多久之前填的（秒）；没记过返回 -1。"""
        row = self._rows.get(key)
        if not row:
            return -1.0
        return max(0.0, (time.monotonic() if now is None else now) - row[1])

    def forget(self, key: str) -> None:
        self._rows.pop(key, None)

    def _prune(self) -> None:
        if len(self._rows) <= self.limit:
            return
        for key, _ in sorted(self._rows.items(), key=lambda item: item[1][1])[:len(self._rows) - self.limit]:
            self._rows.pop(key, None)

    def __len__(self) -> int:
        return len(self._rows)

    def __contains__(self, key) -> bool:
        return key in self._rows
