# -*- coding: utf-8 -*-
"""端到端演示：不联网也能跑通整条流水线。

用法::

    python -B scripts/analyze_demo.py            # 离线 mock，验证契约与过滤
    python -B scripts/analyze_demo.py --json     # 输出契约 JSON
    python -B scripts/analyze_demo.py --live     # 真实调用（需要 DEEPSEEK_API_KEY）

--live 只读取环境变量里的 Key，不落盘；脚本之外的端侧应使用 DPAPI/Keychain。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dataclasses import replace

from multichat_core.models import (AnalysisRequest, ConversationSnapshot, Message, Scene,
                                   Sender, Source, StrategyEngine)
from multichat_core.pipeline import PipelineDeps, ReplyOptions, analyze_with_trace, key_from_mapping
from multichat_core.providers import ProviderSlots, preset

MOCK = json.dumps({
    "support": "她今天明显是累，不是在冷你。",
    "intent": "可能只是想早点休息，暂时没有力气展开话题",
    "intent_confidence": 0.55,
    "facts": ["她说「今天好累」", "她说「加班到现在」"],
    "hypotheses": ["最近工作强度大，回复会变短"],
    "unknowns": ["她明天是否还要加班"],
    "strategy": "降压",
    "recommendation": "先接住累，不追问原因，也不提见面。",
    "next_step": "今晚只回一句，明天下午再自然开新话题。",
    "stop_condition": "她只回单字或已读不回，就停在这里。",
    "question": "",
    "candidates": [
        {"text": "那今晚别硬撑了，早点睡", "reason": "顺着她的累，不增加回复负担",
         "tradeoff": "今晚没有推进关系"},
        {"text": "辛苦，先躺平，明天再说", "reason": "给出结束对话的台阶",
         "tradeoff": "略平淡，但安全"},
    ],
    "boundary": "",
}, ensure_ascii=False)


class MockTransport:
    def post(self, url, headers, body, timeout):
        return 200, {"choices": [{"message": {"content": MOCK}}],
                     "usage": {"prompt_tokens": 1200, "completion_tokens": 300}}


def sample() -> AnalysisRequest:
    messages = (
        Message(sender=Sender.OTHER, content="今天好累", ordinal=0),
        Message(sender=Sender.ME, content="怎么啦", ordinal=1),
        Message(sender=Sender.OTHER, content="加班到现在，脑子转不动了", ordinal=2),
    )
    snapshot = ConversationSnapshot(platform="qq", conversation_id="demo-1",
                                    conversation_title="演示会话", messages=messages,
                                    captured_at="2026-12-03T21:00:00+08:00",
                                    source=Source.MANUAL_TEXT, adapter_version="demo-1")
    return AnalysisRequest(snapshot=snapshot, scene=Scene.DAILY, consent_token="demo-consent",
                           contact_id="qq:demo", context_limit=20,
                           style="短句，少用句号")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="真实调用 DeepSeek")
    parser.add_argument("--json", action="store_true", help="输出契约 JSON")
    parser.add_argument("--engine", choices=("none", "deepseek"), default="none")
    args = parser.parse_args()

    request = sample()
    if args.engine == "deepseek":
        request = replace(request, strategy_engine=StrategyEngine.DEEPSEEK)
    slots = ProviderSlots(reply=preset("deepseek"),
                          judge=preset("deepseek") if args.engine == "deepseek" else None)
    if args.live:
        key = os.environ.get("DEEPSEEK_API_KEY", "")
        if not key:
            print("缺少 DEEPSEEK_API_KEY；去掉 --live 可跑离线 mock。", file=sys.stderr)
            return 2
        lookup = key_from_mapping({f"{slots.reply.key_ref.source.value}:{slots.reply.key_ref.name}": key})
        transport = None
    else:
        lookup = lambda ref: "mock-key"  # noqa: E731
        transport = MockTransport()

    deps = PipelineDeps(slots=slots, key_lookup=lookup, transport=transport,
                        knowledge_root=Path(__file__).resolve().parent.parent,
                        memory_block="")
    result, trace = analyze_with_trace(request, deps, revision=1, options=ReplyOptions(count=3))

    if args.json:
        print(json.dumps({"result": result.to_dict(), "trace": trace.to_dict()},
                         ensure_ascii=False, indent=2))
        return 0

    print(f"策略：{result.strategy.value}｜意图：{result.intent}")
    print(f"把握：{result.intent_confidence if result.intent_confidence is not None else '未给（证据不足）'}")
    print(f"事实：{'；'.join(result.facts) or '无'}")
    print(f"假设：{'；'.join(result.hypotheses) or '无'}")
    print(f"未知：{'；'.join(result.unknowns) or '无'}")
    print(f"建议：{result.recommendation}")
    print(f"下一步：{result.next_step}")
    for index, candidate in enumerate(result.candidates, 1):
        print(f"  候选{index}：{candidate.text}（{candidate.reason}；代价：{candidate.tradeoff}）")
    print(f"边界：{result.boundary or '无'}")
    print(f"知识：{len(trace.knowledge_files)} 份 / {trace.knowledge_chars} 字"
          f"｜注入嫌疑 {trace.suspects} 条｜过滤候选 {trace.dropped_candidates} 条"
          f"｜耗时 {trace.latency_ms}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
