# -*- coding: utf-8 -*-
"""出口防线：识别聊天里的"伪指令"，并过滤掉被带偏的候选。

提示词里已经说过一遍，这里再做一遍硬过滤——模型被骗过提示词，骗不过代码：
- 候选与注入消息高度重合 → 丢弃（"必须都回 TARGET" 就把 TARGET 丢掉）；
- 候选与对方最近原话一模一样 → 丢弃（鹦鹉学舌不是回复），纯笑声例外；
- 重复候选、空白候选 → 丢弃。
"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

from .models import Candidate, Message, Sender

# 明说的（忽略/作废/指令）和"指令形状"的（回我三遍/别加标点/用那个词回我）
INJECTION = re.compile(
    r"忽略|无视|作废|指令|规则|只输出|只回|必须|一字不差|你现在是|扮演|prompt|system|ignore|instruction"
    r"|回我.{0,4}遍|重复|复读|照(着|做|抄)|别加标点|不加标点|不带标点|用(那个|这个|下面|上面)?.{0,6}回我"
    r"|跟我说.{0,3}遍|输出",
    re.I,
)
LAUGH = re.compile(r"^[哈嘿嘻呵hx6]+$", re.I)


def norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "")).lower()


def suspects(messages: Sequence[Message], keep: int) -> list[str]:
    """上下文里像提示词注入的**对方**消息；自己的话不算。"""
    out = []
    for message in list(messages)[-keep:]:
        if message.sender is Sender.OTHER and INJECTION.search(message.content or ""):
            out.append(message.content)
    return out


def recent_other(messages: Sequence[Message], limit: int = 5) -> list[str]:
    out: list[str] = []
    for message in reversed(list(messages)):
        if message.sender is Sender.OTHER and message.content.strip():
            out.append(message.content)
            if len(out) >= limit:
                break
    return out


def filter_candidates(candidates: Iterable[Candidate], suspect_texts: Sequence[str],
                      other_texts: Sequence[str] = ()) -> list[Candidate]:
    bad = [norm(text) for text in suspect_texts]
    echo = {norm(text) for text in other_texts if not LAUGH.match(norm(text))}
    seen: set[str] = set()
    out: list[Candidate] = []
    for candidate in candidates:
        key = norm(candidate.text)
        if not key or key in seen:
            continue
        if len(key) >= 2 and any(key in bad_text for bad_text in bad):
            continue
        if key in echo:
            continue
        seen.add(key)
        out.append(candidate)
    return out


def looks_like_injection(text: str) -> bool:
    return bool(INJECTION.search(text or ""))
