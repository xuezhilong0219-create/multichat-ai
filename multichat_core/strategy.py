# -*- coding: utf-8 -*-
"""独立策略判断。

为什么要单独一步：上游 Windows 端把判断和生成混在一次调用里，模型经常"边写
边想"，候选和策略互相打架。拆开后策略先定、生成只能服从，冲突时直接报
``STRATEGY_MISMATCH`` 让用户重试，而不是悄悄改策略。

引擎状态必须诚实：
- ``none``：不判断，直接生成（提示词里让模型自选）；
- ``deepseek``：用 judge 槽调一次 OpenAI 兼容的开源权重模型。
"""
from __future__ import annotations

from dataclasses import dataclass

from .errors import PipelineError
from .llm import Transport, complete
from .models import AnalysisRequest, Strategy, StrategyEngine
from .prompts import build_strategy_messages
from .providers import ProviderSlots
from .validate import parse_strategy


@dataclass(frozen=True)
class JudgeDecision:
    """策略阶段的判断结果；和 models.StrategyDecision（契约持久化结构）区分开。"""
    engine: StrategyEngine
    strategy: Strategy
    confidence: float | None
    facts: tuple[str, ...]
    unknowns: tuple[str, ...]
    intent: str = ""


def plan(request: AnalysisRequest, slots: ProviderSlots, key_lookup,
         transport: Transport | None = None) -> JudgeDecision:
    engine = request.strategy_engine
    if engine is StrategyEngine.NONE:
        raise PipelineError("STRATEGY_DISABLED", "未启用独立策略判断")
    if slots.judge is None:
        raise PipelineError("JUDGE_PROVIDER_MISSING", "已选择开源策略判断，但没有配置判断模型")
    key = key_lookup(slots.judge.key_ref)
    if not key:
        raise PipelineError("KEY_REQUIRED", "缺少策略判断模型的密钥")
    result = complete(slots.judge, key, build_strategy_messages(request), transport)
    strategy, confidence, facts, unknowns, intent = parse_strategy(result.text)
    return JudgeDecision(engine=engine, strategy=strategy, confidence=confidence,
                         facts=facts, unknowns=unknowns, intent=intent)
