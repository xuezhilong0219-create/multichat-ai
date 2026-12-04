# -*- coding: utf-8 -*-
"""Windows 客户端 → 统一核心的桥接层（纯逻辑，不碰 PySide、不读注册表）。

调用方（`core/windows_runtime.py`）负责从设置和环境变量取 Key，本模块只做：
屏幕采集到的 `[(who, text)]` 对话 → `ConversationSnapshot` → `multichat_core` 流水线 →
悬浮窗/详情/改写共用的结果形状。

**这是 Windows 端唯一的分析路径**。策略引擎只接受 OpenAI 兼容的开源策略模型，
不引入闭源判断服务；上传与否由 `settings.consent()`（设置页那个「同意把对话发给我配置的模型」）决定。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from multichat_core.errors import PipelineError
from multichat_core.identity import conversation_id
from multichat_core.memory import MemoryStore
from multichat_core.models import (AnalysisRequest, ConversationSnapshot, Message, Scene,
                                   Sender, Source, StrategyEngine)
from multichat_core.pipeline import PipelineDeps, ReplyOptions, analyze_with_trace
from multichat_core.providers import (KeyRef, KeySource, Protocol, ProviderConfig, ProviderSlots,
                                      preset)
from multichat_core.llm import Transport

PLATFORM_MAX = 32
TITLE_MAX = 120
STYLE_MAX = 200
BACKGROUND_MAX = 3_000
MESSAGE_MAX = 4_000


@dataclass(frozen=True)
class BridgeOptions:
    provider: str
    model: str
    base_url: str
    llm_key: str
    strategy_engine: str          # 只支持 deepseek / none
    strategy_model: str
    strategy_key: str
    consent_token: str
    strategy_base_url: str = ""   # 策略与起草共用聚合网关时填；空 = DeepSeek 官网
    context: int = 10
    style: str = ""
    relationship_stage: str = "未填写"
    relationship_goal: str = "自然接话"
    background: str = ""
    platform: str = "wechat"
    thinking: bool = False
    timeout: float = 90.0
    memory_store: MemoryStore | None = None
    knowledge_root: Path | None = None
    reply_count: int = 3          # 一轮出几条候选，1~3
    reply_chars: int = 100        # 单句候选字数上限，20~100

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider:
            raise PipelineError("INVALID_PROVIDER", "未配置起草来源")
        if not isinstance(self.model, str) or not self.model.strip():
            raise PipelineError("MODEL_REQUIRED", "当前来源没有默认模型，请先在设置里选择模型")
        if self.provider in ("custom_openai", "custom_anthropic") and not self.base_url:
            raise PipelineError("INVALID_PROVIDER", "自定义来源必须填写 Base URL")
        if not isinstance(self.llm_key, str) or not self.llm_key.strip():
            raise PipelineError("KEY_REQUIRED", "缺少起草模型密钥，请先在设置中填写")
        if self.strategy_engine not in ("deepseek", "none"):
            raise PipelineError("INVALID_MODE", "策略引擎只能是 deepseek 或 none")
        if self.strategy_engine == "deepseek":
            if not isinstance(self.strategy_key, str) or not self.strategy_key.strip():
                raise PipelineError("KEY_REQUIRED", "缺少策略判断模型密钥，请先在设置中填写")
            if not isinstance(self.strategy_model, str) or not self.strategy_model.strip():
                raise PipelineError("MODEL_REQUIRED", "策略判断模型没有填写")
        if not isinstance(self.consent_token, str) or not self.consent_token.strip():
            raise PipelineError("CONSENT_REQUIRED", "缺少本次分析授权；请在设置中确认后再分析")
        if isinstance(self.context, bool) or not 3 <= int(self.context) <= 30:
            raise PipelineError("INVALID_OPTIONS", "参考上下文必须在 3~30 条")
        # 条数与字数走核心自己的硬边界（count 1~3、max_chars 8~100）；
        # 不在这里拦，非法值会在 pipeline 里变成 INVALID_OPTIONS，只是文案不带上下文。
        if isinstance(self.reply_count, bool) or not 1 <= int(self.reply_count) <= 3:
            raise PipelineError("INVALID_OPTIONS", "候选条数只能是 1~3 条")
        if isinstance(self.reply_chars, bool) or not 8 <= int(self.reply_chars) <= 100:
            raise PipelineError("INVALID_OPTIONS", "单句候选字数只能在 8~100 之间")


@dataclass(frozen=True)
class _Prepared:
    slots: ProviderSlots
    key_lookup: object
    reply_key: str
    judge_key: str


def _provider_config(options: BridgeOptions, *, judge: bool) -> ProviderConfig:
    name = options.provider
    if judge:
        # 有自定义网关就复用同一个地址和同一种协议；Anthropic 兼容网关不能按 OpenAI 发。
        if options.strategy_base_url.strip():
            name = (options.provider if options.provider in ("custom_openai", "custom_anthropic")
                    else "custom_openai")
        else:
            name = "deepseek"
    model = (options.strategy_model or "deepseek-flash") if judge else options.model.strip()
    base = (options.strategy_base_url if judge else options.base_url).strip() or None
    ref = KeyRef(KeySource.ENV, "GOUTOU_DEEPSEEK_STRATEGY_KEY" if judge else "GOUTOU_LLM_API_KEY")
    config = preset(name, model=model, key_ref=ref, base_url=base,
                    timeout=options.timeout, temperature=1.2,
                    # V4.1 Flash 默认开思考，reasoning 也算 completion_tokens；
                    # 400 会在策略 JSON 前把预算吃光（finish_reason=length → 空返回/截断）。
                    max_tokens=3000)
    if not judge and config.protocol is Protocol.OPENAI:
        # 思考开关必须双向生效：关掉时要显式 disabled，否则 DeepSeek/OpenRouter
        # 会按服务端默认继续思考，设置页写着“关”却仍然慢、贵、吃 token。
        extra = {}
        if options.provider == "deepseek":
            extra = {"thinking": {"type": "enabled" if options.thinking else "disabled"}}
        elif options.provider == "openrouter":
            extra = {"reasoning": {"enabled": bool(options.thinking)}}
        elif options.provider == "custom_openai":
            # 当前聚合网关认 reasoning_effort，不认 thinking.type；用 none 真正关掉
            # 起草阶段的思考。策略槽不走这里，仍是完整思考，意图判断质量不降。
            extra = {"reasoning_effort": "high" if options.thinking else "none"}
        if extra:
            config = replace(config, extra_body=extra)
    return config


def _prepare(options: BridgeOptions) -> _Prepared:
    if options.strategy_engine != "deepseek":
        raise PipelineError(
            "STRATEGY_ENGINE_UNAVAILABLE",
            "独立策略判断已关闭；请启用开源策略模型后再分析",
        )
    reply = _provider_config(options, judge=False)
    if not options.strategy_key.strip():
        raise PipelineError("KEY_REQUIRED", "缺少策略判断模型密钥，请先在设置中填写")
    if not options.strategy_model.strip():
        raise PipelineError("MODEL_REQUIRED", "策略判断模型没有填写")
    judge = _provider_config(options, judge=True)
    slots = ProviderSlots(reply=reply, judge=judge)

    def lookup(ref: KeyRef) -> str:
        return options.strategy_key if ref == judge.key_ref else options.llm_key

    return _Prepared(slots=slots, key_lookup=lookup,
                     reply_key=options.llm_key, judge_key=options.strategy_key)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit]


def build_snapshot(messages: Sequence[Sequence], title: str, *, platform: str,
                   captured_at: str | None = None) -> ConversationSnapshot:
    """采集/核对页的 `(who, text)` 行 → 契约快照。

    核对页已经由用户逐行确认，所以这里把 confidence 记为 1.0；`who` 只认 me/her，
    其它值不会猜成 me，而是抛错让调用方修数据。
    """
    if not messages:
        raise PipelineError("NEEDS_OCR", "没有可分析的对话，请先采集或手动输入")
    if not isinstance(title, str) or not title.strip():
        raise PipelineError("INVALID_FIELD", "缺少会话标题，无法确认当前会话")
    platform = (platform or "").strip().lower()
    if not platform or len(platform) > PLATFORM_MAX:
        raise PipelineError("INVALID_FIELD", "平台标识不合法")
    title = title.strip()
    if len(title) > TITLE_MAX:
        raise PipelineError("FIELD_TOO_LONG", f"会话标题超过 {TITLE_MAX} 字，请缩短")

    built: list[Message] = []
    for index, row in enumerate(messages):
        if not isinstance(row, (tuple, list)) or len(row) < 2:
            raise PipelineError("INVALID_FIELD", "对话行必须是 (who, text)")
        who, text = row[0], row[1]
        if not isinstance(who, str) or who not in ("me", "her"):
            raise PipelineError("INVALID_FIELD", f"第 {index + 1} 行说话人只能是 me/her")
        if not isinstance(text, str) or not text.strip():
            raise PipelineError("INVALID_FIELD", f"第 {index + 1} 行正文为空")
        sender = Sender.ME if who == "me" else Sender.OTHER
        built.append(Message(sender=sender, content=_clip(text.strip(), MESSAGE_MAX),
                             ordinal=index, confidence=1.0))
    if len(built) > 200:
        raise PipelineError("TOO_MANY_MESSAGES", "一次最多分析 200 条消息，请分段")
    if not any(message.sender is Sender.OTHER for message in built):
        raise PipelineError("NEEDS_OCR", "没有对方的消息，这一轮不需要回复")

    stamp = captured_at or datetime.now().astimezone().isoformat(timespec="seconds")
    digest = conversation_id(platform, title)
    return ConversationSnapshot(
        platform=platform, conversation_id=digest, conversation_title=title,
        messages=tuple(built), captured_at=stamp, source=Source.WINDOW_OCR,
        adapter_version="windows-bridge-1", window_identity=title,
    )


def _to_legacy(result, trace, *, snapshot=None) -> dict:
    candidates = [candidate.text for candidate in result.candidates]
    weights = [candidate.weight for candidate in result.candidates]
    # 模型给的理由和代价本来就跟着候选一起来，别丢掉再让界面为同一件事多花一次网络往返。
    # 单独一个键而不塞进 candidates：candidates 是纯字符串列表，老结果、缓存和测试都按这个形状读。
    notes = [{"reason": candidate.reason, "tradeoff": candidate.tradeoff}
             for candidate in result.candidates]
    scores: list[float] = []
    if candidates and all(weight is not None for weight in weights):
        # 全 0 或全同分说明模型没真打分，宁可显示“未评分”，也不要给用户一个假的排序。
        if sum(weights) > 0 and len(set(weights)) > 1:
            scores = [float(weight) / 100.0 for weight in weights]
    best_index = None
    if candidates:
        best_index = max(range(len(candidates)), key=lambda i: scores[i]) if scores else 0
    decision = trace.strategy
    return {
        "candidates": candidates,
        "candidate_notes": notes,
        # 边界单独提到顶层：界面要一眼看出「零候选不是失败，是刻意不出主意」。
        "boundary": result.boundary,
        "best_index": best_index,
        "best_reply": candidates[best_index] if best_index is not None else None,
        "scores": scores,
        "answers": {},
        "usage": dict(trace.usage),
        "original": [{"who": "me" if message.sender is Sender.ME else "other",
                      "text": message.content}
                     for message in (snapshot.messages[-6:] if snapshot else ())],
        "goutou": {
            "facts": list(result.facts),
            "intent": result.intent,
            "intent_confidence": result.intent_confidence,
            "action": f"本轮主策略：{result.strategy.value}",
            "unknown": "；".join(result.unknowns) or "完整上下文和对方内心仍未知",
            "next_step": result.next_step,
            "stop_condition": result.stop_condition,
            "evidence_note": ("统一核心生成；判断把握是模型自评，不是对方真实意图概率；"
                              "候选权重不是回复成功率。"),
        },
        "strategy_decision": {
            "engine": decision.engine.value if decision else "deepseek",
            "strategy": result.strategy.value,
            "confidence": decision.confidence if decision else None,
            "method": "multichat_core_self_report",
            "model": trace.model,
        } if decision else {},
        "multichat_core": {"revision": result.session_revision,
                           "boundary": result.boundary,
                           "memory_items": trace.memory_items,
                           "usage": dict(trace.usage)},
    }


def analyze(messages: Sequence[Sequence], title: str, relationship: str,
            options: BridgeOptions, *, revision: int = 0,
            transport: Transport | None = None,
            progress: Callable[[str], None] | None = None) -> dict:
    """返回悬浮窗/详情/改写共用的结果形状。"""
    if not isinstance(options, BridgeOptions):
        raise PipelineError("INVALID_FIELD", "options 必须是 BridgeOptions")
    snapshot = build_snapshot(messages, title, platform=options.platform,
                             captured_at=None)
    background = (options.background or relationship or "").strip()
    request = AnalysisRequest(
        snapshot=snapshot, scene=Scene.DAILY, consent_token=options.consent_token,
        contact_id=f"{snapshot.platform}:{snapshot.conversation_id}",
        strategy_engine=StrategyEngine.DEEPSEEK,
        context_limit=max(4, min(60, int(options.context))),
        style=options.style[:STYLE_MAX], relationship_stage=options.relationship_stage,
        relationship_goal=options.relationship_goal, background=background[:BACKGROUND_MAX],
    )
    prepared = _prepare(options)
    deps = PipelineDeps(slots=prepared.slots, key_lookup=prepared.key_lookup,
                        transport=transport, knowledge_root=options.knowledge_root,
                        memory_store=options.memory_store)
    result, trace = analyze_with_trace(request, deps, revision=revision,
                                       options=ReplyOptions(count=int(options.reply_count),
                                                            max_chars=int(options.reply_chars)),
                                       progress=progress)
    return _to_legacy(result, trace, snapshot=snapshot)
