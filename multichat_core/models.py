# -*- coding: utf-8 -*-
"""MultiChat AI 的契约模型。

这里只定义"交换什么"，不定义"怎么采集、怎么调用模型"。Windows 客户端以本文件的
字段与约束为准；将来别的实现（别的语言、别的平台）读同一批 golden 样本做契约测试
（见 contracts/golden）。

设计取舍：
- ``sender`` 三态是硬约束，``unknown`` 永远不允许被猜测成 me/other。
- 每条消息带 ``confidence``，OCR 与归属的不确定性必须显式传递到 UI 与校验器。
- ``ConversationSnapshot.identity`` 绑定消息内容，用于填入草稿前发现"会话已变"。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable

MAX_TRANSCRIPT_CHARS = 12_000
MAX_MESSAGES = 200
MAX_MESSAGE_CHARS = 4_000
MAX_TITLE_CHARS = 120
MAX_CANDIDATES = 3
MAX_LIST_ITEMS = 20
MAX_LIST_ITEM_CHARS = 500
MAX_SHORT_TEXT_CHARS = 300
MAX_INTENT_CHARS = 80
MAX_LABEL_CHARS = 40
MAX_BACKGROUND_CHARS = 3_000
OCR_TRUST_FLOOR = 0.8

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


class ContractError(ValueError):
    """带稳定错误码的契约错误；UI 与其它语言实现按 code 分支。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def _fail(code: str, message: str) -> ContractError:
    return ContractError(code, message)


def _text(name: str, value: Any, *, limit: int, required: bool = True) -> str:
    if not isinstance(value, str):
        raise _fail("INVALID_FIELD", f"{name} 必须是字符串")
    value = value.strip()
    if required and not value:
        raise _fail("INVALID_FIELD", f"{name} 不能为空")
    if len(value) > limit:
        raise _fail("FIELD_TOO_LONG", f"{name} 超过 {limit} 字符")
    if _CONTROL.search(value):
        raise _fail("INVALID_FIELD", f"{name} 含控制字符")
    return value


def _ratio(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _fail("INVALID_FIELD", f"{name} 必须是 0~1 的数字")
    value = float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise _fail("INVALID_FIELD", f"{name} 必须在 0~1 之间")
    return value


class _StrEnum(str, Enum):
    def __str__(self) -> str:  # 便于日志与提示词直接拼接
        return self.value


class Sender(_StrEnum):
    ME = "me"
    OTHER = "other"
    UNKNOWN = "unknown"


class ContentType(_StrEnum):
    TEXT = "text"
    IMAGE = "image"
    EMOJI = "emoji"
    VOICE_TRANSCRIPT = "voice_transcript"
    SYSTEM = "system"


class Source(_StrEnum):
    OFFICIAL_API = "official_api"
    ACCESSIBILITY = "accessibility"
    WINDOW_OCR = "window_ocr"
    SCREENSHOT_OCR = "screenshot_ocr"
    MANUAL_TEXT = "manual_text"

    @property
    def is_ocr(self) -> bool:
        return self in (Source.WINDOW_OCR, Source.SCREENSHOT_OCR)


class Scene(_StrEnum):
    DAILY = "daily"
    INVITE = "invite"
    CONFLICT = "conflict"
    INVEST_EXIT = "invest_exit"


class Strategy(_StrEnum):
    ACKNOWLEDGE = "承接"
    EASE = "降压"
    TEASE = "调侃"
    NUDGE = "轻推"
    MEET = "约见"
    CLARIFY = "澄清"
    STOP = "收线"


STRATEGIES: tuple[str, ...] = tuple(item.value for item in Strategy)


class StrategyEngine(_StrEnum):
    DEEPSEEK = "deepseek"
    NONE = "none"


class RankingStatus(_StrEnum):
    RANKED = "ranked"
    UNAVAILABLE = "unavailable"


class CapabilityLevel(_StrEnum):
    OFFICIAL_API = "official_api"
    ADAPTER = "adapter"
    MANUAL = "manual"
    UNSUPPORTED = "unsupported"


class VerifyStatus(_StrEnum):
    VERIFIED = "verified"
    PENDING_DEVICE = "pending_device"


STAGES: tuple[str, ...] = ("未填写", "初识", "了解中", "暧昧", "约会中", "伴侣", "关系结束")
GOALS: tuple[str, ...] = ("自然接话", "主动邀约", "澄清关系", "修复冲突", "减少投入", "结束联系")


@dataclass(frozen=True)
class Message:
    sender: Sender
    content: str
    content_type: ContentType = ContentType.TEXT
    sender_label: str = ""
    timestamp: str | None = None
    confidence: float = 1.0
    ordinal: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.sender, Sender):
            raise _fail("INVALID_FIELD", "sender 必须是 me/other/unknown")
        if not isinstance(self.content_type, ContentType):
            raise _fail("INVALID_FIELD", "content_type 不受支持")
        object.__setattr__(self, "content", _text("content", self.content, limit=MAX_MESSAGE_CHARS))
        object.__setattr__(
            self, "sender_label",
            _text("sender_label", self.sender_label, limit=MAX_LABEL_CHARS, required=False),
        )
        object.__setattr__(self, "confidence", _ratio("confidence", self.confidence))
        if not isinstance(self.ordinal, int) or isinstance(self.ordinal, bool) or self.ordinal < 0:
            raise _fail("INVALID_FIELD", "ordinal 必须是非负整数")
        if self.timestamp is not None:
            if not isinstance(self.timestamp, str) or not _ISO_DATE.match(self.timestamp.strip()):
                raise _fail("INVALID_FIELD", "timestamp 必须是 ISO8601 字符串或 null")
            object.__setattr__(self, "timestamp", self.timestamp.strip())

    @property
    def is_uncertain(self) -> bool:
        return self.sender is Sender.UNKNOWN or self.confidence < OCR_TRUST_FLOOR

    def fingerprint(self) -> str:
        raw = json.dumps(
            [self.sender.value, self.sender_label, self.content_type.value, self.content],
            ensure_ascii=False, sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sender": self.sender.value,
            "sender_label": self.sender_label,
            "content": self.content,
            "content_type": self.content_type.value,
            "timestamp": self.timestamp,
            "confidence": self.confidence,
            "ordinal": self.ordinal,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Message":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "message 必须是对象")
        try:
            sender = Sender(raw.get("sender"))
            content_type = ContentType(raw.get("content_type", "text"))
        except ValueError as exc:
            raise _fail("INVALID_FIELD", f"message 枚举值不受支持: {exc}") from None
        return cls(
            sender=sender, content=raw.get("content", ""), content_type=content_type,
            sender_label=raw.get("sender_label", ""), timestamp=raw.get("timestamp"),
            confidence=raw.get("confidence", 1.0), ordinal=raw.get("ordinal", 0),
        )


@dataclass(frozen=True)
class ConversationSnapshot:
    platform: str
    conversation_id: str
    conversation_title: str
    messages: tuple[Message, ...]
    captured_at: str
    source: Source
    adapter_version: str
    window_identity: str = ""
    is_group: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "platform", _text("platform", self.platform, limit=32).lower())
        object.__setattr__(
            self, "conversation_id", _text("conversation_id", self.conversation_id, limit=128)
        )
        object.__setattr__(
            self, "conversation_title",
            _text("conversation_title", self.conversation_title, limit=MAX_TITLE_CHARS),
        )
        object.__setattr__(
            self, "adapter_version",
            _text("adapter_version", self.adapter_version, limit=64),
        )
        object.__setattr__(
            self, "window_identity",
            _text("window_identity", self.window_identity, limit=256, required=False),
        )
        if not isinstance(self.source, Source):
            raise _fail("INVALID_FIELD", "source 不受支持")
        if not isinstance(self.captured_at, str) or not _ISO_DATE.match(self.captured_at.strip()):
            raise _fail("INVALID_FIELD", "captured_at 必须是 ISO8601 字符串")
        if not isinstance(self.is_group, bool):
            raise _fail("INVALID_FIELD", "is_group 必须是布尔值")
        if not isinstance(self.messages, tuple) or not all(isinstance(m, Message) for m in self.messages):
            raise _fail("INVALID_FIELD", "messages 必须是 Message 元组")
        if len(self.messages) > MAX_MESSAGES:
            raise _fail("TOO_MANY_MESSAGES", f"消息超过 {MAX_MESSAGES} 条，请分段读取")
        ordinals = [m.ordinal for m in self.messages]
        if ordinals != sorted(ordinals) or len(set(ordinals)) != len(ordinals):
            raise _fail("INVALID_ORDER", "messages 的 ordinal 必须严格递增")
        if len(self.transcript()) > MAX_TRANSCRIPT_CHARS:
            raise _fail("TRANSCRIPT_TOO_LONG", f"可见对话超过 {MAX_TRANSCRIPT_CHARS} 字，请只保留当前问题相关部分")

    @property
    def conversation_key(self) -> str:
        """会话身份：与消息内容无关，用于"是否还是同一个会话"。"""
        raw = json.dumps([self.platform, self.conversation_id, self.window_identity], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    @property
    def identity(self) -> str:
        """会话 + 内容指纹：消息一变即失效，用于填入草稿前拦截。"""
        raw = json.dumps(
            [self.conversation_key, [m.fingerprint() for m in self.messages]],
            ensure_ascii=False,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    @property
    def needs_ocr(self) -> bool:
        """适配器契约：在聊天界面但读不到文本。"""
        return not self.messages

    @property
    def latest(self) -> Message | None:
        return self.messages[-1] if self.messages else None

    @property
    def all_speakers_unknown(self) -> bool:
        return bool(self.messages) and all(m.sender is Sender.UNKNOWN for m in self.messages)

    def speaker_label(self, message: Message) -> str:
        if message.sender is Sender.ME:
            return "我"
        if message.sender is Sender.OTHER:
            return f"对方（{message.sender_label}）" if message.sender_label and self.is_group else "对方"
        return "说话人待确认"

    def transcript(self, limit: int | None = None) -> str:
        chosen = self.messages if limit is None else self.messages[-limit:]
        lines = []
        for message in chosen:
            text = f"{self.speaker_label(message)}：{message.content}"
            if message.is_uncertain:
                text += "[OCR待核对]"
            lines.append(text)
        return "\n".join(lines)

    def validate_for_analysis(self) -> None:
        """分析前的硬门槛：不猜、不空跑、不超长。"""
        if self.needs_ocr:
            raise _fail("NEEDS_OCR", "当前界面读不到文字，请先用截图或文本导入")
        if self.all_speakers_unknown:
            raise _fail("UNCERTAIN_SPEAKERS", "全部说话人待确认，请先核对谁说了什么")
        if len(self.transcript()) > MAX_TRANSCRIPT_CHARS:
            raise _fail("TRANSCRIPT_TOO_LONG", "对话过长，请只保留当前问题相关的部分")

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "conversation_id": self.conversation_id,
            "conversation_title": self.conversation_title,
            "messages": [m.to_dict() for m in self.messages],
            "captured_at": self.captured_at,
            "source": self.source.value,
            "adapter_version": self.adapter_version,
            "window_identity": self.window_identity,
            "is_group": self.is_group,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ConversationSnapshot":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "snapshot 必须是对象")
        try:
            source = Source(raw.get("source"))
        except ValueError as exc:
            raise _fail("INVALID_FIELD", f"source 不受支持: {exc}") from None
        messages = raw.get("messages", [])
        if not isinstance(messages, list):
            raise _fail("INVALID_FIELD", "messages 必须是数组")
        return cls(
            platform=raw.get("platform", ""),
            conversation_id=raw.get("conversation_id", ""),
            conversation_title=raw.get("conversation_title", ""),
            messages=tuple(Message.from_dict(item) for item in messages),
            captured_at=raw.get("captured_at", ""),
            source=source,
            adapter_version=raw.get("adapter_version", ""),
            window_identity=raw.get("window_identity", ""),
            is_group=raw.get("is_group", False),
        )


@dataclass(frozen=True)
class AnalysisRequest:
    snapshot: ConversationSnapshot
    scene: Scene = Scene.DAILY
    consent_token: str = ""
    contact_id: str = ""
    strategy_engine: StrategyEngine = StrategyEngine.NONE
    context_limit: int = 20
    style: str = ""
    relationship_stage: str = "未填写"
    relationship_goal: str = "自然接话"
    background: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot, ConversationSnapshot):
            raise _fail("INVALID_FIELD", "snapshot 必须是 ConversationSnapshot")
        if not isinstance(self.scene, Scene):
            raise _fail("INVALID_FIELD", "scene 不受支持")
        if not isinstance(self.strategy_engine, StrategyEngine):
            raise _fail("INVALID_FIELD", "strategy_engine 必须是 deepseek/none")
        object.__setattr__(
            self, "contact_id", _text("contact_id", self.contact_id, limit=64, required=False)
        )
        object.__setattr__(
            self, "consent_token", _text("consent_token", self.consent_token, limit=128, required=False)
        )
        object.__setattr__(self, "style", _text("style", self.style, limit=200, required=False))
        object.__setattr__(
            self, "background",
            _text("background", self.background, limit=MAX_BACKGROUND_CHARS, required=False),
        )
        if self.relationship_stage not in STAGES:
            raise _fail("INVALID_FIELD", "关系阶段不受支持")
        if self.relationship_goal not in GOALS:
            raise _fail("INVALID_FIELD", "沟通目标不受支持")
        if isinstance(self.context_limit, bool) or not isinstance(self.context_limit, int) \
                or not 4 <= self.context_limit <= 60:
            raise _fail("INVALID_FIELD", "context_limit 必须在 4~60 之间")

    def validate(self) -> None:
        self.snapshot.validate_for_analysis()
        if not self.consent_token:
            raise _fail("CONSENT_REQUIRED", "缺少本次分析的授权凭据")
        if self.contact_id and self.snapshot.platform != "generic" and not self.contact_id.startswith(
                f"{self.snapshot.platform}:"):
            raise _fail("CONTACT_MISMATCH", "联系人标识与当前平台不一致，已拒绝分析")
        recent = self.snapshot.messages[-self.context_limit:]
        if not any(m.sender is not Sender.UNKNOWN for m in recent):
            raise _fail("UNCERTAIN_SPEAKERS", "最近上下文的说话人全部待确认，请先核对")

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot": self.snapshot.to_dict(),
            "scene": self.scene.value,
            "consent_token": self.consent_token,
            "contact_id": self.contact_id,
            "strategy_engine": self.strategy_engine.value,
            "context_limit": self.context_limit,
            "style": self.style,
            "relationship_stage": self.relationship_stage,
            "relationship_goal": self.relationship_goal,
            "background": self.background,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AnalysisRequest":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "request 必须是对象")
        try:
            scene = Scene(raw.get("scene", "daily"))
            engine = StrategyEngine(raw.get("strategy_engine", "none"))
        except ValueError as exc:
            raise _fail("INVALID_FIELD", f"request 枚举值不受支持: {exc}") from None
        return cls(
            snapshot=ConversationSnapshot.from_dict(raw.get("snapshot") or {}),
            scene=scene, consent_token=raw.get("consent_token", ""),
            contact_id=raw.get("contact_id", ""), strategy_engine=engine,
            context_limit=raw.get("context_limit", 20), style=raw.get("style", ""),
            relationship_stage=raw.get("relationship_stage", "未填写"),
            relationship_goal=raw.get("relationship_goal", "自然接话"),
            background=raw.get("background", ""),
        )


@dataclass(frozen=True)
class Candidate:
    text: str
    reason: str = ""
    tradeoff: str = ""
    weight: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "text", _text("candidate.text", self.text, limit=100))
        object.__setattr__(
            self, "reason", _text("candidate.reason", self.reason, limit=MAX_SHORT_TEXT_CHARS, required=False)
        )
        object.__setattr__(
            self, "tradeoff",
            _text("candidate.tradeoff", self.tradeoff, limit=MAX_SHORT_TEXT_CHARS, required=False),
        )
        if self.weight is not None:
            weight = float(self.weight) if not isinstance(self.weight, bool) else -1.0
            if not math.isfinite(weight) or not 0.0 <= weight <= 100.0:
                raise _fail("INVALID_FIELD", "candidate.weight 必须在 0~100 之间")
            object.__setattr__(self, "weight", weight)

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "reason": self.reason, "tradeoff": self.tradeoff, "weight": self.weight}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Candidate":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "candidate 必须是对象")
        return cls(text=raw.get("text", ""), reason=raw.get("reason", ""),
                   tradeoff=raw.get("tradeoff", ""), weight=raw.get("weight"))


@dataclass(frozen=True)
class StrategyDecision:
    engine: StrategyEngine
    model: str
    strategy: Strategy
    method: str = ""
    confidence: float | None = None
    probabilities: dict[str, float] = field(default_factory=dict)
    facts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "model", _text("model", self.model, limit=160))
        object.__setattr__(self, "method", _text("method", self.method, limit=48, required=False))
        if self.confidence is not None:
            object.__setattr__(self, "confidence", _ratio("confidence", self.confidence))
        if not isinstance(self.strategy, Strategy):
            raise _fail("INVALID_FIELD", "strategy 不受支持")
        if not isinstance(self.probabilities, dict):
            raise _fail("INVALID_FIELD", "probabilities 必须是对象")
        clean: dict[str, float] = {}
        for key, value in self.probabilities.items():
            if key not in STRATEGIES:
                raise _fail("INVALID_FIELD", f"未知策略权重: {key}")
            clean[key] = _ratio(f"probabilities.{key}", value)
        object.__setattr__(self, "probabilities", clean)
        object.__setattr__(self, "facts", _string_list("facts", self.facts))

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine.value, "model": self.model, "strategy": self.strategy.value,
            "method": self.method, "confidence": self.confidence,
            "probabilities": self.probabilities, "facts": list(self.facts),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "StrategyDecision":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "strategy_decision 必须是对象")
        try:
            engine = StrategyEngine(raw.get("engine", "none"))
            strategy = Strategy(raw.get("strategy", ""))
        except ValueError as exc:
            raise _fail("INVALID_FIELD", f"strategy_decision 枚举值不受支持: {exc}") from None
        return cls(engine=engine, model=raw.get("model", ""), strategy=strategy,
                   method=raw.get("method", ""), confidence=raw.get("confidence"),
                   probabilities=raw.get("probabilities") or {},
                   facts=tuple(raw.get("facts") or []))


def _string_list(name: str, values: Iterable[Any]) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)):
        raise _fail("INVALID_FIELD", f"{name} 必须是数组")
    if len(values) > MAX_LIST_ITEMS:
        raise _fail("INVALID_FIELD", f"{name} 超过 {MAX_LIST_ITEMS} 条")
    out = []
    for item in values:
        text = _text(name, item, limit=MAX_LIST_ITEM_CHARS)
        out.append(text)
    return tuple(out)


@dataclass(frozen=True)
class AnalysisResult:
    support: str
    intent: str
    facts: tuple[str, ...]
    hypotheses: tuple[str, ...]
    unknowns: tuple[str, ...]
    strategy: Strategy
    recommendation: str
    next_step: str
    stop_condition: str
    candidates: tuple[Candidate, ...]
    question: str = ""
    intent_confidence: float | None = None
    strategy_decision: StrategyDecision | None = None
    ranking_status: RankingStatus = RankingStatus.UNAVAILABLE
    session_revision: int = 0
    boundary: str = ""

    def __post_init__(self) -> None:
        for name, limit in (("support", MAX_SHORT_TEXT_CHARS), ("recommendation", MAX_SHORT_TEXT_CHARS),
                            ("next_step", MAX_SHORT_TEXT_CHARS), ("stop_condition", MAX_SHORT_TEXT_CHARS),
                            ("question", MAX_SHORT_TEXT_CHARS)):
            object.__setattr__(self, name, _text(name, getattr(self, name), limit=limit, required=False))
        object.__setattr__(self, "intent", _text("intent", self.intent, limit=MAX_INTENT_CHARS))
        if not isinstance(self.strategy, Strategy):
            raise _fail("INVALID_FIELD", "strategy 不受支持")
        object.__setattr__(self, "facts", _string_list("facts", self.facts))
        object.__setattr__(self, "hypotheses", _string_list("hypotheses", self.hypotheses))
        object.__setattr__(self, "unknowns", _string_list("unknowns", self.unknowns))
        if not isinstance(self.candidates, tuple) or len(self.candidates) > MAX_CANDIDATES:
            raise _fail("INVALID_FIELD", f"candidates 最多 {MAX_CANDIDATES} 条")
        if not all(isinstance(c, Candidate) for c in self.candidates):
            raise _fail("INVALID_FIELD", "candidates 必须是 Candidate 元组")
        if not isinstance(self.ranking_status, RankingStatus):
            raise _fail("INVALID_FIELD", "ranking_status 必须是 ranked/unavailable")
        if isinstance(self.session_revision, bool) or not isinstance(self.session_revision, int) \
                or self.session_revision < 0:
            raise _fail("INVALID_FIELD", "session_revision 必须是非负整数")
        object.__setattr__(
            self, "boundary", _text("boundary", self.boundary, limit=48, required=False)
        )
        if self.intent_confidence is not None:
            object.__setattr__(
                self, "intent_confidence", _ratio("intent_confidence", self.intent_confidence)
            )
            if not self.facts:
                raise _fail("CONFIDENCE_WITHOUT_EVIDENCE", "没有可见事实，不能给出意图把握")
        if self.boundary == "explicit_refusal" and self.candidates:
            raise _fail("BOUNDARY_VIOLATION", "已识别停止联系的边界，本轮不得生成推进候选")

    def to_dict(self) -> dict[str, Any]:
        return {
            "support": self.support, "intent": self.intent,
            "intent_confidence": self.intent_confidence,
            "facts": list(self.facts), "hypotheses": list(self.hypotheses),
            "unknowns": list(self.unknowns), "strategy": self.strategy.value,
            "recommendation": self.recommendation, "next_step": self.next_step,
            "stop_condition": self.stop_condition, "question": self.question,
            "candidates": [c.to_dict() for c in self.candidates],
            "strategy_decision": self.strategy_decision.to_dict() if self.strategy_decision else None,
            "ranking_status": self.ranking_status.value,
            "session_revision": self.session_revision, "boundary": self.boundary,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AnalysisResult":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "result 必须是对象")
        try:
            strategy = Strategy(raw.get("strategy", ""))
            status = RankingStatus(raw.get("ranking_status", "unavailable"))
        except ValueError as exc:
            raise _fail("INVALID_FIELD", f"result 枚举值不受支持: {exc}") from None
        decision = raw.get("strategy_decision")
        return cls(
            support=raw.get("support", ""), intent=raw.get("intent", ""),
            facts=tuple(raw.get("facts") or []), hypotheses=tuple(raw.get("hypotheses") or []),
            unknowns=tuple(raw.get("unknowns") or []), strategy=strategy,
            recommendation=raw.get("recommendation", ""), next_step=raw.get("next_step", ""),
            stop_condition=raw.get("stop_condition", ""),
            candidates=tuple(Candidate.from_dict(c) for c in (raw.get("candidates") or [])),
            question=raw.get("question", ""), intent_confidence=raw.get("intent_confidence"),
            strategy_decision=StrategyDecision.from_dict(decision) if isinstance(decision, dict) else None,
            ranking_status=status, session_revision=raw.get("session_revision", 0),
            boundary=raw.get("boundary", ""),
        )


@dataclass(frozen=True)
class ContactProfile:
    platform: str
    contact_id: str
    label: str
    stage: str = "未填写"
    goal: str = "自然接话"
    background: str = ""
    notes: str = ""
    linked_ids: tuple[str, ...] = ()
    updated_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "platform", _text("platform", self.platform, limit=32).lower())
        object.__setattr__(self, "contact_id", _text("contact_id", self.contact_id, limit=64))
        object.__setattr__(self, "label", _text("label", self.label, limit=MAX_LABEL_CHARS))
        if self.stage not in STAGES:
            raise _fail("INVALID_FIELD", "关系阶段不受支持")
        if self.goal not in GOALS:
            raise _fail("INVALID_FIELD", "沟通目标不受支持")
        object.__setattr__(
            self, "background",
            _text("background", self.background, limit=MAX_BACKGROUND_CHARS, required=False),
        )
        object.__setattr__(
            self, "notes", _text("notes", self.notes, limit=MAX_BACKGROUND_CHARS, required=False)
        )
        object.__setattr__(
            self, "updated_at", _text("updated_at", self.updated_at, limit=64, required=False)
        )
        if not isinstance(self.linked_ids, tuple):
            raise _fail("INVALID_FIELD", "linked_ids 必须是元组")
        for item in self.linked_ids:
            if not isinstance(item, str) or ":" not in item:
                raise _fail("INVALID_FIELD", "linked_ids 必须是 platform:contact_id 形式")
            if item == f"{self.platform}:{self.contact_id}":
                raise _fail("INVALID_FIELD", "linked_ids 不能包含自身")

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform, "contact_id": self.contact_id, "label": self.label,
            "stage": self.stage, "goal": self.goal, "background": self.background,
            "notes": self.notes, "linked_ids": list(self.linked_ids),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ContactProfile":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "contact 必须是对象")
        return cls(
            platform=raw.get("platform", ""), contact_id=raw.get("contact_id", ""),
            label=raw.get("label", ""), stage=raw.get("stage", "未填写"),
            goal=raw.get("goal", "自然接话"), background=raw.get("background", ""),
            notes=raw.get("notes", ""), linked_ids=tuple(raw.get("linked_ids") or []),
            updated_at=raw.get("updated_at", ""),
        )


@dataclass(frozen=True)
class ConsentState:
    granted: bool
    paused: bool
    policy_version: str = "1"
    granted_at: str = ""
    token: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.granted, bool) or not isinstance(self.paused, bool):
            raise _fail("INVALID_FIELD", "granted/paused 必须是布尔值")
        object.__setattr__(
            self, "policy_version", _text("policy_version", self.policy_version, limit=16)
        )
        if self.paused and not self.granted:
            raise _fail("INVALID_FIELD", "未授权时不能处于暂停状态")
        if self.granted and not self.token:
            raise _fail("INVALID_FIELD", "已授权状态必须携带 token")

    @property
    def active(self) -> bool:
        return self.granted and not self.paused

    def to_dict(self) -> dict[str, Any]:
        return {"granted": self.granted, "paused": self.paused,
                "policy_version": self.policy_version, "granted_at": self.granted_at,
                "token": self.token}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ConsentState":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "consent 必须是对象")
        return cls(granted=raw.get("granted", False), paused=raw.get("paused", False),
                   policy_version=raw.get("policy_version", "1"),
                   granted_at=raw.get("granted_at", ""), token=raw.get("token", ""))


@dataclass(frozen=True)
class FeatureCapability:
    status: VerifyStatus
    verified_on: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.status, VerifyStatus):
            raise _fail("INVALID_FIELD", "capability.status 必须是 verified/pending_device")
        object.__setattr__(
            self, "verified_on",
            _text("verified_on", self.verified_on, limit=160, required=False),
        )
        if self.status is VerifyStatus.VERIFIED and not self.verified_on.strip():
            raise _fail("UNVERIFIED_CLAIM", "标记 verified 必须写明设备与版本")
        object.__setattr__(
            self, "notes", _text("notes", self.notes, limit=300, required=False)
        )


@dataclass(frozen=True)
class CapabilitySet:
    platform_id: str
    level: CapabilityLevel
    features: dict[str, FeatureCapability] = field(default_factory=dict)
    client_version: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "platform_id", _text("platform_id", self.platform_id, limit=32))
        if not isinstance(self.level, CapabilityLevel):
            raise _fail("INVALID_FIELD", "capability.level 不受支持")
        if not isinstance(self.features, dict):
            raise _fail("INVALID_FIELD", "features 必须是对象")
        if self.level is CapabilityLevel.UNSUPPORTED and self.features:
            raise _fail("INVALID_FIELD", "unsupported 平台不应登记功能")
        object.__setattr__(
            self, "client_version",
            _text("client_version", self.client_version, limit=64, required=False),
        )

    @property
    def claims(self) -> tuple[str, ...]:
        return tuple(name for name, item in self.features.items()
                     if item.status is VerifyStatus.VERIFIED)

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform_id": self.platform_id, "level": self.level.value,
            "client_version": self.client_version,
            "features": {name: {"status": item.status.value, "verified_on": item.verified_on,
                                "notes": item.notes} for name, item in self.features.items()},
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CapabilitySet":
        if not isinstance(raw, dict):
            raise _fail("INVALID_FIELD", "capability 必须是对象")
        try:
            level = CapabilityLevel(raw.get("level", "unsupported"))
        except ValueError as exc:
            raise _fail("INVALID_FIELD", f"capability.level 不受支持: {exc}") from None
        features = {}
        for name, item in (raw.get("features") or {}).items():
            if not isinstance(item, dict):
                raise _fail("INVALID_FIELD", "features 项必须是对象")
            try:
                status = VerifyStatus(item.get("status", "pending_device"))
            except ValueError as exc:
                raise _fail("INVALID_FIELD", f"features.status 不受支持: {exc}") from None
            features[_text("feature_name", name, limit=48)] = FeatureCapability(
                status=status, verified_on=item.get("verified_on", ""), notes=item.get("notes", ""))
        return cls(platform_id=raw.get("platform_id", ""), level=level, features=features,
                   client_version=raw.get("client_version", ""))


def dumps(model: Any) -> str:
    """统一序列化：字段排序、不转义中文，方便 golden 样本比对。"""
    return json.dumps(model.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
