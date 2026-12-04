# -*- coding: utf-8 -*-
"""边界识别：只认"对方最新一条明确拒绝"，不拿历史情绪当拒绝。

和回复生成前的硬闸门配合：命中就跳过模型、直接给停止建议，避免"她已经说
别再联系了，模型还在写邀约"。
"""
from __future__ import annotations

from .models import ConversationSnapshot, Message, Sender

REFUSAL_TERMS = (
    "不要再联系我", "别再联系我", "不要再给我发消息", "别再给我发消息",
    "不要再找我", "别再找我", "请不要联系我", "别联系我了", "不要联系我了",
    "我们不要再联系", "以后别找我了", "别再打扰我", "不要再来打扰我",
)


def explicit_refusal(snapshot: ConversationSnapshot) -> Message | None:
    """返回命中的那条消息；只有对方的最新一条能触发。"""
    latest = snapshot.latest
    if latest is None or latest.sender is not Sender.OTHER:
        return None
    text = latest.content.strip()
    if any(term in text for term in REFUSAL_TERMS):
        return latest
    return None
