# -*- coding: utf-8 -*-
"""会话身份的唯一算法：会话 id 与记忆联系人 id。

各端桥接和记忆读写必须算出**完全一样**的字符串，否则写进去的记忆永远读不回来。
所以这个推导只在这里实现一次，别处一律调用。

放在 multichat_core 而不是某个端里，是因为它是契约的一部分：
`AnalysisRequest.contact_id` 必须等于 `contact_id(platform, title)`。
"""

from __future__ import annotations

import hashlib

DIGEST_CHARS = 16


def conversation_id(platform: str, title: str) -> str:
    """平台 + 会话标题 → 16 位十六进制摘要。

    同一个好友改了备注就会落成另一个会话——这是刻意的：不同备注往往对应
    不同话题或不同阶段，宁可让记忆各记各的，也不要把两个人的事混成一个人。
    """
    platform = (platform or "").strip().lower()
    title = (title or "").strip()
    raw = f"{platform}|{title}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:DIGEST_CHARS]


def contact_id(platform: str, title: str) -> str:
    """记忆库里的联系人标识：`平台:摘要`，与 AnalysisRequest.contact_id 一致。"""
    platform = (platform or "").strip().lower()
    return f"{platform}:{conversation_id(platform, title)}"
