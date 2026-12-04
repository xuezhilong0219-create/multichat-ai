# -*- coding: utf-8 -*-
"""快照归一化：把平台采集到的原始行变成可分析的 ConversationSnapshot。

两条铁律：
1. **结构化来源不去重**。无障碍节点树/官方接口能证明对方连发了两条"在吗"，
   合并就是丢消息。只有 OCR 来源才允许按相似度合并相邻重复行。
2. **说话人不猜**。左侧/右侧、颜色、头像位置都只是线索；无法确认就保留
   ``unknown``，并让它带着低置信度进入下游校验。
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Iterable, Sequence

from .models import (
    ConversationSnapshot, Message, Sender, Source, ContractError,
)

SIDE_ALIASES: dict[str, Sender] = {
    "me": Sender.ME, "self": Sender.ME, "mine": Sender.ME, "我": Sender.ME,
    "right": Sender.ME, "rightmost": Sender.ME,
    "other": Sender.OTHER, "them": Sender.OTHER, "her": Sender.OTHER, "对方": Sender.OTHER,
    "left": Sender.OTHER, "otherside": Sender.OTHER,
    "unknown": Sender.UNKNOWN, "": Sender.UNKNOWN, "none": Sender.UNKNOWN,
}


@dataclass(frozen=True)
class NormalizeReport:
    dropped_duplicates: int = 0
    unknown_speakers: int = 0
    low_confidence: int = 0
    renumbered: bool = False


def sender_from_side(side: object) -> Sender:
    """平台给的 side 归一成三态；不认识的一律 unknown，绝不按位置猜。"""
    if isinstance(side, Sender):
        return side
    if not isinstance(side, str):
        return Sender.UNKNOWN
    return SIDE_ALIASES.get(side.strip().lower(), Sender.UNKNOWN)


def similar_text(a: str, b: str) -> bool:
    """OCR 抖动判同：整句相似度 ≥0.75，或等长(≥3)且只差一个字。"""
    a, b = a.strip(), b.strip()
    if not a or not b:
        return a == b
    if a == b:
        return True
    if difflib.SequenceMatcher(None, a, b).ratio() >= 0.75:
        return True
    return len(a) == len(b) >= 3 and sum(x != y for x, y in zip(a, b)) <= 1


def _same_ocr_row(left: Message, right: Message) -> bool:
    return (left.sender is right.sender
            and left.sender_label == right.sender_label
            and left.content_type is right.content_type
            and similar_text(left.content, right.content))


def dedupe_adjacent(messages: Sequence[Message]) -> tuple[tuple[Message, ...], int]:
    """只合并相邻、同说话人、同类型且文本相似的重复行。"""
    kept: list[Message] = []
    dropped = 0
    for message in messages:
        if kept and _same_ocr_row(kept[-1], message):
            dropped += 1
            continue
        kept.append(message)
    return tuple(kept), dropped


def renumber(messages: Iterable[Message]) -> tuple[Message, ...]:
    """按当前顺序重排 ordinal；适配器不需要自己维护序号。"""
    out = []
    for index, message in enumerate(messages):
        if message.ordinal == index:
            out.append(message)
        else:
            out.append(Message(
                sender=message.sender, content=message.content,
                content_type=message.content_type, sender_label=message.sender_label,
                timestamp=message.timestamp, confidence=message.confidence, ordinal=index,
            ))
    return tuple(out)


def normalize_messages(
    messages: Sequence[Message], *, mode: str = "structured",
) -> tuple[tuple[Message, ...], NormalizeReport]:
    """mode: structured（不合并）| ocr（相邻相似行合并）。"""
    if mode not in ("structured", "ocr"):
        raise ContractError("INVALID_MODE", "mode 只能是 structured 或 ocr")
    dropped = 0
    cleaned = tuple(messages)
    if mode == "ocr":
        cleaned, dropped = dedupe_adjacent(cleaned)
    reordered = renumber(cleaned)
    renumbered = any(m.ordinal != i for i, m in enumerate(cleaned))
    unknown = sum(1 for m in reordered if m.sender is Sender.UNKNOWN)
    low = sum(1 for m in reordered if m.confidence < 0.8 and m.sender is not Sender.UNKNOWN)
    return reordered, NormalizeReport(
        dropped_duplicates=dropped, unknown_speakers=unknown,
        low_confidence=low, renumbered=renumbered,
    )


def build_snapshot(
    *, platform: str, conversation_id: str, title: str, messages: Sequence[Message],
    captured_at: str, source: Source, adapter_version: str, window_identity: str = "",
    is_group: bool = False, mode: str | None = None,
) -> tuple[ConversationSnapshot, NormalizeReport]:
    """适配器的标准出口：归一 → 构造快照 → 交给核心。"""
    if not isinstance(source, Source):
        raise ContractError("INVALID_FIELD", "source 不受支持")
    effective = mode or ("ocr" if source.is_ocr else "structured")
    cleaned, report = normalize_messages(messages, mode=effective)
    snapshot = ConversationSnapshot(
        platform=platform, conversation_id=conversation_id, conversation_title=title,
        messages=cleaned, captured_at=captured_at, source=source,
        adapter_version=adapter_version, window_identity=window_identity, is_group=is_group,
    )
    return snapshot, report


def merge_from_ocr(previous: Sequence[Message], incoming: Sequence[Message]) -> tuple[Message, ...]:
    """OCR 窗口合并的兼容入口（保守版）。

    只把与最近 6 条重复的滚动重叠行跳过，其余追加到末尾；不做跨窗口的
    最长公共子序列对齐——那是适配器（窗口滚动）的职责。核心只保证合并后的
    消息仍满足 ordinals 严格递增、可被分析。
    """
    kept = list(previous)
    tail = [m for m in kept[-6:]]
    for message in incoming:
        if any(_same_ocr_row(message, known) for known in tail):
            continue
        kept.append(message)
    return renumber(kept)
