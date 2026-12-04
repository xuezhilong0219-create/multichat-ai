# -*- coding: utf-8 -*-
"""模型输出的严格解析：宁可报错让用户重试，也不把半截 JSON 当结果。

规则来自早期桌面端四年迭代，现在只在 multichat_core 里维护一份：
- 只认一个 JSON 对象：前后有解释、代码围栏多个块都算坏输出；
- 候选最多 3 条、每条 ≤100 字、去重；
- 「收线」不得带候选；「explicit_refusal」必须配「收线」；
- 没事实就不能给 intent_confidence。
"""
from __future__ import annotations

import json
import re
from typing import Any

from .errors import PipelineError
from .models import (AnalysisResult, Candidate, ContractError, MAX_CANDIDATES, STRATEGIES,
                     Strategy)
from .providers import finite_ratio

_FENCE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.S)
_BOUNDARIES = ("", "explicit_refusal")
# 收线但未明确要求断联时，只留一条体面的结束语；这些词代表还在挽留或追问，不能进候选。
_CLOSING_PURSUIT = re.compile(r"[?？]|再给|再试|再考虑|为什么|别这样|能不能|可不可以|"
                              r"还有机会|等你|再见一面|出来见|约个|聊聊|谈谈|挽回|舍不得")


def _raise(code: str, message: str) -> None:
    raise PipelineError(code, message)


def load_object(raw: str) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw.strip():
        _raise("BAD_OUTPUT", "模型返回为空")
    text = raw.strip()
    fence = _FENCE.match(text)
    if fence:
        text = fence.group(1).strip()
    if text.startswith("```") or not text.startswith("{"):
        _raise("BAD_OUTPUT", "只接受一个 JSON 对象，不接受解释或代码围栏")
    try:
        data = json.loads(text)
    except ValueError:
        _raise("BAD_OUTPUT", "模型返回的不是合法 JSON，请重试")
    if not isinstance(data, dict):
        _raise("BAD_OUTPUT", "模型返回的顶层必须是 JSON 对象")
    return data


def _strings(data: dict[str, Any], name: str, limit_items: int = 20) -> tuple[str, ...]:
    value = data.get(name, [])
    if value is None:
        return ()
    if not isinstance(value, list):
        _raise("INVALID_FIELD", f"{name} 必须是数组")
    out = []
    for item in value[:limit_items]:
        if not isinstance(item, str) or not item.strip():
            continue
        out.append(item.strip()[:500])
    return tuple(out)


def _text(data: dict[str, Any], name: str, limit: int, required: bool = False) -> str:
    value = data.get(name, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        _raise("INVALID_FIELD", f"{name} 必须是字符串")
    value = value.strip()
    if required and not value:
        _raise("INVALID_FIELD", f"{name} 不能为空")
    if len(value) > limit:
        _raise("FIELD_TOO_LONG", f"{name} 超过 {limit} 字符")
    return value


def _strategy(data: dict[str, Any], name: str = "strategy") -> Strategy:
    value = data.get(name)
    try:
        return Strategy(value)
    except ValueError:
        _raise("INVALID_MODE", f"{name} 必须是 {'/'.join(STRATEGIES)} 之一")


def _candidates(data: dict[str, Any], count: int, max_chars: int) -> tuple[Candidate, ...]:
    raw = data.get("candidates", [])
    if raw is None:
        return ()
    if not isinstance(raw, list):
        _raise("INVALID_FIELD", "candidates 必须是数组")
    limit = max(0, min(count, MAX_CANDIDATES))
    out: list[Candidate] = []
    seen: set[str] = set()
    for item in raw:
        if len(out) >= limit:
            break
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = item.get("text", "")
        if not isinstance(text, str):
            continue
        # 有些模型会把换行写成字面量 "\n"；草稿一旦带换行，填入时可能被当成发送键。
        text = (text.replace("\\r", " ").replace("\\n", " ").replace("\\t", " ")
                .replace("\r", " ").replace("\n", " ").replace("\t", " "))
        text = " ".join(text.split())
        if not text or len(text) > max_chars or text in seen:
            continue
        seen.add(text)
        weight = item.get("weight")
        weight = float(weight) if isinstance(weight, (int, float)) and not isinstance(weight, bool) else None
        if weight is not None and not 0 <= weight <= 100:
            weight = None
        try:
            out.append(Candidate(text=text, reason=str(item.get("reason") or "")[:300],
                                 tradeoff=str(item.get("tradeoff") or "")[:300], weight=weight))
        except ContractError as exc:
            raise PipelineError(exc.code, exc.message) from None
    return tuple(out)


def parse_advice(raw: str, *, count: int = 3, max_chars: int = 100,
                 expected_strategy: Strategy | None = None,
                 refusal_expected: bool = False, revision: int = 0) -> AnalysisResult:
    data = load_object(raw)
    # 策略阶段已经定好策略，回复阶段只负责按它写。部分模型（尤其关闭思考后）
    # 会漏回 "strategy" 字段，没必要因此整轮失败；缺失时补上已选策略，
    # 但显式写成别的策略仍然按 STRATEGY_MISMATCH 拒绝。
    if expected_strategy is not None and data.get("strategy") in (None, ""):
        data["strategy"] = expected_strategy.value
    strategy = _strategy(data)
    facts = _strings(data, "facts")
    confidence = finite_ratio(data.get("intent_confidence"))
    boundary = _text(data, "boundary", 48)
    if boundary not in _BOUNDARIES:
        _raise("INVALID_BOUNDARY", "boundary 只能为空或 explicit_refusal")
    if refusal_expected and boundary != "explicit_refusal":
        _raise("BOUNDARY_VIOLATION", "对方已明确拒绝，必须标记 explicit_refusal 并收线")
    if boundary == "explicit_refusal" and strategy is not Strategy.STOP:
        _raise("BOUNDARY_VIOLATION", "标记了明确拒绝，策略必须是收线")
    candidates = _candidates(data, count, max_chars)
    if boundary == "explicit_refusal" and candidates:
        _raise("BOUNDARY_VIOLATION", "对方明确要求停止联系时不得生成候选回复")
    if strategy is Strategy.STOP and boundary != "explicit_refusal" and candidates:
        # 收线不一定等于断联：对方只是结束关系/拒绝推进时，留一条不挽留的体面回复。
        # 多条或带追问/邀约的候选会把“收线”又写成推进，这里只保留权重最高的一条安全候选。
        safe = [c for c in candidates if not _CLOSING_PURSUIT.search(c.text)]
        candidates = (max(safe, key=lambda c: c.weight if c.weight is not None else -1),) if safe else ()
    if expected_strategy is not None and strategy is not expected_strategy:
        _raise("STRATEGY_MISMATCH", f"策略必须是已选定的「{expected_strategy.value}」")
    try:
        return AnalysisResult(
            support=_text(data, "support", 300),
            intent=_text(data, "intent", 80, required=True),
            intent_confidence=confidence,
            facts=facts,
            hypotheses=_strings(data, "hypotheses"),
            unknowns=_strings(data, "unknowns"),
            strategy=strategy,
            recommendation=_text(data, "recommendation", 300),
            next_step=_text(data, "next_step", 300),
            stop_condition=_text(data, "stop_condition", 300),
            question=_text(data, "question", 300),
            candidates=candidates,
            ranking_status=_ranking(candidates),
            session_revision=revision,
            boundary=boundary,
        )
    except ContractError as exc:
        raise PipelineError(exc.code, exc.message) from None


def _ranking(candidates: tuple[Candidate, ...]):
    from .models import RankingStatus
    if candidates and all(c.weight is not None for c in candidates):
        return RankingStatus.RANKED
    return RankingStatus.UNAVAILABLE


def parse_strategy(raw: str) -> tuple[Strategy, float | None, tuple[str, ...], tuple[str, ...], str]:
    data = load_object(raw)
    strategy = _strategy(data)
    facts = _strings(data, "facts")
    confidence = finite_ratio(data.get("confidence"))
    if confidence is not None and not facts:
        _raise("CONFIDENCE_WITHOUT_EVIDENCE", "没有可见事实，策略判断不能给把握值")
    unknowns = _strings(data, "unknowns")
    intent = _text(data, "intent", 80)
    return strategy, confidence, facts, unknowns, intent
