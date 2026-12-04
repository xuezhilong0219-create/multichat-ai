# -*- coding: utf-8 -*-
"""MultiChat AI 统一核心（参考实现）。

分层：
- 契约层：models / contract / normalize（数据结构、语义校验、golden 样本）
- 调用层：errors / providers / llm（三种协议的 HTTP 拼装，零第三方依赖）
- 分析层：prompts / knowledge / boundary / guard / validate / strategy / pipeline
  （一套提示词、一套错误码、一条流水线）
- 存储层：memory（Windows DPAPI 字段加密、独立同意、可导出可删除）

没有适配器层：Windows 端在 integrations/jev_windows 里直接调用本包，
其他平台的客户端不在这个仓库里。
"""
from __future__ import annotations

__version__ = "0.2.0"

from .boundary import explicit_refusal  # noqa: F401
from .contract import build, check_fixture, iter_golden, validate  # noqa: F401
from .errors import CoreError, PipelineError, ProviderError  # noqa: F401
from .guard import filter_candidates, looks_like_injection, suspects  # noqa: F401
from .knowledge import KnowledgeBundle, describe as describe_knowledge, retrieve  # noqa: F401
from .llm import LLMResult, Transport, UrllibTransport, complete  # noqa: F401
from .memory import (  # noqa: F401
    DpapiProtector, MemoryRecord, MemoryStore, NullProtector, Protector,
)
from .models import (  # noqa: F401
    AnalysisRequest, AnalysisResult, Candidate, CapabilityLevel, CapabilitySet,
    ConsentState, ContactProfile, ContentType, ContractError, ConversationSnapshot,
    FeatureCapability, Message, RankingStatus, Scene, Sender, Source, Strategy,
    StrategyDecision, StrategyEngine, VerifyStatus, dumps,
)
from .normalize import (  # noqa: F401
    NormalizeReport, build_snapshot, dedupe_adjacent, merge_from_ocr, normalize_messages,
    sender_from_side,
)
from .pipeline import (  # noqa: F401
    PipelineDeps, PipelineTrace, ReplyOptions, analyze, analyze_with_trace, key_from_mapping,
)
from .providers import (  # noqa: F401
    KeyRef, KeySource, Protocol, ProviderConfig, ProviderSlots, preset, redact, with_model,
)
from .strategy import JudgeDecision, plan  # noqa: F401
from .validate import parse_advice, parse_strategy  # noqa: F401
