# -*- coding: utf-8 -*-
"""统一分析流水线：校验 → 边界 → 策略 → 知识 → 调用 → 解析 → 注入过滤 → 复核。

只有这一套顺序，调用方不要自己拼。任何一步失败都抛带稳定 code 的 ``PipelineError``，
UI 按 code 决定是"让用户核对说话人"还是"检查密钥"，而不是弹一句"出错了"。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Protocol

from . import boundary, guard, knowledge
from .errors import CoreError, PipelineError
from .knowledge import KnowledgeBundle
from .llm import LLMResult, Transport, complete
from .memory import MemoryStore
from .models import (AnalysisRequest, AnalysisResult, Candidate, ContractError, Message,
                     RankingStatus, Strategy, StrategyEngine)
from .prompts import build_messages, guidance_text
from .providers import KeyRef, ProviderSlots
from .strategy import JudgeDecision, plan
from .validate import parse_advice


class KeyLookup(Protocol):
    def __call__(self, ref: KeyRef) -> str: ...


@dataclass(frozen=True)
class ReplyOptions:
    count: int = 3
    max_chars: int = 100
    injection_guard: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.count, bool) or not isinstance(self.count, int) or not 1 <= self.count <= 3:
            raise PipelineError("INVALID_OPTIONS", "候选条数必须在 1~3")
        if isinstance(self.max_chars, bool) or not isinstance(self.max_chars, int) \
                or not 8 <= self.max_chars <= 100:
            raise PipelineError("INVALID_OPTIONS", "候选字数上限必须在 8~100")


@dataclass(frozen=True)
class PipelineDeps:
    slots: ProviderSlots
    key_lookup: KeyLookup
    transport: Transport | None = None
    knowledge_root: Path | None = None
    knowledge_budget: int = 9_000
    include_skill: bool = True
    memory_block: str = ""
    memory_store: MemoryStore | None = None
    memory_items: int = 8

    def __post_init__(self) -> None:
        if not isinstance(self.slots, ProviderSlots):
            raise CoreError("INVALID_PROVIDER", "必须提供模型槽位")
        if not callable(self.key_lookup):
            raise CoreError("INVALID_PROVIDER", "key_lookup 必须可调用")
        if self.memory_store is not None and not isinstance(self.memory_store, MemoryStore):
            raise CoreError("INVALID_MEMORY", "memory_store 必须是 MemoryStore")
        if isinstance(self.memory_items, bool) or not 1 <= self.memory_items <= 20:
            raise CoreError("INVALID_MEMORY", "memory_items 必须在 1~20")


@dataclass
class PipelineTrace:
    revised: bool = False
    dropped_candidates: int = 0
    suspects: int = 0
    knowledge_files: tuple[str, ...] = ()
    knowledge_chars: int = 0
    knowledge_truncated: bool = False
    memory_items: int = 0
    model: str = ""
    latency_ms: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    strategy: JudgeDecision | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "revised": self.revised,
            "dropped_candidates": self.dropped_candidates,
            "suspects": self.suspects,
            "knowledge_files": list(self.knowledge_files),
            "knowledge_chars": self.knowledge_chars,
            "knowledge_truncated": self.knowledge_truncated,
            "memory_items": self.memory_items,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "usage": dict(self.usage),
            "strategy": self.strategy.strategy.value if self.strategy else None,
        }


def _stopped(request: AnalysisRequest, hit: Message, revision: int) -> AnalysisResult:
    quoted = hit.content.strip()
    if len(quoted) > 60:
        quoted = quoted[:60] + "…"
    return AnalysisResult(
        support="她已经明确说了停止联系，这一轮不需要再解释或挽回。",
        intent="明确拒绝继续联系",
        facts=(f"对方原话：「{quoted}」",),
        hypotheses=(),
        unknowns=("对方是否只是当下情绪、之后是否改口，仍未知；但边界按字面尊重。",),
        strategy=Strategy.STOP,
        recommendation="停止推进；如必须回应，只回一句「收到，尊重你的决定」。",
        next_step="把这段对话归档，近期不再主动发起。",
        stop_condition="边界已明确，本轮到此为止。",
        question="",
        candidates=(),
        ranking_status=RankingStatus.UNAVAILABLE,
        session_revision=revision,
        boundary="explicit_refusal",
    )


def _knowledge(request: AnalysisRequest, deps: PipelineDeps) -> KnowledgeBundle:
    if deps.knowledge_root is None:
        return KnowledgeBundle(text="")
    return knowledge.retrieve(deps.knowledge_root, request.scene,
                             budget_chars=deps.knowledge_budget,
                             include_skill=deps.include_skill)


def _memory_block(request: AnalysisRequest, deps: PipelineDeps) -> tuple[str, int]:
    """只注入当前联系人、已授权、未暂停的记忆；任何异常都退化为不注入。"""
    if deps.memory_store is None or not request.contact_id:
        return "", 0
    store = deps.memory_store
    try:
        if not store.consent().active:
            return "", 0
        records = store.list(request.contact_id, limit=deps.memory_items)
    except CoreError:
        return "", 0
    return "\n".join(
        f'- <memory source="{record.source_type}" confidence="{record.confidence:.2f}">{record.text}</memory>'
        for record in records
    ), len(records)


def analyze_with_trace(request: AnalysisRequest, deps: PipelineDeps, *,
                       revision: int = 0,
                       options: ReplyOptions = ReplyOptions(),
                       progress: Callable[[str], None] | None = None
                       ) -> tuple[AnalysisResult, PipelineTrace]:
    """progress(stage)：stage 是 "strategy" / "reply"，只用于界面显示进度，失败也不影响分析。"""
    def notify(stage: str) -> None:
        if progress is not None:
            try:
                progress(stage)
            except Exception:
                pass

    if not isinstance(request, AnalysisRequest):
        raise PipelineError("INVALID_FIELD", "request 必须是 AnalysisRequest")
    if not isinstance(options, ReplyOptions):
        raise PipelineError("INVALID_OPTIONS", "options 必须是 ReplyOptions")
    try:
        request.validate()
    except ContractError as exc:
        raise PipelineError(exc.code, exc.message) from None

    refusal = boundary.explicit_refusal(request.snapshot)
    if refusal is not None:
        return _stopped(request, refusal, revision), PipelineTrace(knowledge_files=())

    decision: JudgeDecision | None = None
    guidance = ""
    if request.strategy_engine is not StrategyEngine.NONE:
        notify("strategy")
        decision = plan(request, deps.slots, deps.key_lookup, deps.transport)
        guidance = guidance_text(decision.strategy.value, decision.facts, decision.unknowns)

    notify("reply")
    bundle = _knowledge(request, deps)
    stored, memory_items = _memory_block(request, deps)
    memory_text = "\n".join(part for part in (deps.memory_block.strip(), stored) if part)
    suspect_texts = guard.suspects(request.snapshot.messages, request.context_limit)
    messages = build_messages(request, bundle, suspect_texts, count=options.count,
                              max_chars=options.max_chars, memory_block=memory_text,
                              guidance=guidance)
    key = deps.key_lookup(deps.slots.reply.key_ref)
    if not isinstance(key, str) or not key.strip():
        raise PipelineError("KEY_REQUIRED", "缺少回复模型的密钥，请先在设置中填写")

    total_latency = 0
    total_usage: dict[str, int] = {}
    retryable = {"BAD_OUTPUT", "EMPTY_OUTPUT", "STRATEGY_MISMATCH"}
    for attempt in range(2):
        attempt_started = time.perf_counter()
        result: LLMResult = complete(deps.slots.reply, key, messages, deps.transport)
        total_latency += int((time.perf_counter() - attempt_started) * 1000)
        for name, value in result.usage.items():
            if isinstance(value, int):
                total_usage[name] = total_usage.get(name, 0) + value
        try:
            parsed = parse_advice(result.text, count=options.count, max_chars=options.max_chars,
                                  expected_strategy=decision.strategy if decision else None,
                                  revision=revision)
            break
        except PipelineError as exc:
            # 模型偶尔会吐半截 JSON 或漏掉策略字段；同一请求自动重试一次，
            # 比把“生成失败”直接甩给用户更稳。鉴权/网络/边界错误不重试。
            if attempt == 0 and exc.code in retryable:
                continue
            raise
    trace = PipelineTrace(knowledge_files=bundle.files, knowledge_chars=bundle.chars,
                          knowledge_truncated=bundle.truncated, suspects=len(suspect_texts),
                          memory_items=memory_items,
                          model=result.model, latency_ms=total_latency, usage=total_usage,
                          strategy=decision)
    if options.injection_guard:
        recent = guard.recent_other(request.snapshot.messages)
        kept = guard.filter_candidates(parsed.candidates, suspect_texts, recent)
        if parsed.candidates and not kept:
            raise PipelineError("NO_SAFE_CANDIDATE",
                                "生成的候选都被判定为复读注入内容，已拦下；请重试")
        if len(kept) != len(parsed.candidates):
            trace.revised = True
            trace.dropped_candidates = len(parsed.candidates) - len(kept)
            parsed = replace(parsed, candidates=tuple(kept),
                             ranking_status=_rank(kept))
    return parsed, trace


def _rank(candidates: tuple[Candidate, ...]) -> RankingStatus:
    if candidates and all(c.weight is not None for c in candidates):
        return RankingStatus.RANKED
    return RankingStatus.UNAVAILABLE


def analyze(request: AnalysisRequest, deps: PipelineDeps, *, revision: int = 0,
            options: ReplyOptions = ReplyOptions()) -> AnalysisResult:
    return analyze_with_trace(request, deps, revision=revision, options=options)[0]


def key_from_mapping(mapping: dict[str, str]) -> Callable[[KeyRef], str]:
    """演示/测试用：``{ "memory:provider:deepseek": "sk-..." }``。"""
    def lookup(ref: KeyRef) -> str:
        return mapping.get(f"{ref.source.value}:{ref.name}", "")
    return lookup
