# -*- coding: utf-8 -*-
"""模型输出解析：坏 JSON、越界字段、边界一致性都要报稳定错误码。"""
import json
import unittest

from multichat_core.errors import PipelineError
from multichat_core.models import STRATEGIES, Strategy
from multichat_core.validate import load_object, parse_advice, parse_strategy


def advice(**overrides):
    base = {
        "support": "她今天很累，先别追着聊。",
        "intent": "可能只是累了想早点休息，不是在拒绝你",
        "intent_confidence": 0.6,
        "facts": ["她说「今天好累」"],
        "hypotheses": ["可能工作压力大"],
        "unknowns": ["她明天是否还忙"],
        "strategy": "降压",
        "recommendation": "回一句轻的，不追问",
        "next_step": "等她主动或明天再聊",
        "stop_condition": "她继续只回单字就停",
        "question": "",
        "candidates": [
            {"text": "那早点睡，明天再聊", "reason": "不给她回复压力", "tradeoff": "今晚没有推进"},
            {"text": "辛苦啦，先躺平", "reason": "接住情绪", "tradeoff": "略平淡"},
        ],
        "boundary": "",
    }
    base.update(overrides)
    return json.dumps(base, ensure_ascii=False)


class ParseTests(unittest.TestCase):
    def test_ok(self):
        result = parse_advice(advice(), revision=3)
        self.assertEqual(result.strategy, Strategy.EASE)
        self.assertEqual(len(result.candidates), 2)
        self.assertEqual(result.session_revision, 3)
        self.assertEqual(result.intent_confidence, 0.6)
        self.assertEqual(result.boundary, "")

    def test_fenced_json_allowed(self):
        self.assertEqual(load_object("```json\n{\"a\": 1}\n```"), {"a": 1})

    def test_bad_json_and_prose_rejected(self):
        for raw in ("", "好的，我来分析：\n{}", "```\n{}\n```\n多余", "[1,2]", "{oops}"):
            with self.subTest(raw=raw):
                with self.assertRaises(PipelineError) as ctx:
                    parse_advice(raw)
                self.assertEqual(ctx.exception.code, "BAD_OUTPUT")

    def test_zero_candidates_allowed(self):
        self.assertEqual(parse_advice(advice(candidates=[])).candidates, ())

    def test_candidates_capped_by_count(self):
        many = [{"text": f"候选{i}"} for i in range(5)]
        result = parse_advice(advice(candidates=many), count=2)
        self.assertEqual([c.text for c in result.candidates], ["候选0", "候选1"])

    def test_overlong_and_duplicate_candidates_dropped(self):
        raw = advice(candidates=[{"text": "很长" * 60}, {"text": "好"}, {"text": "好！"}])
        result = parse_advice(raw)
        self.assertEqual([c.text for c in result.candidates], ["好", "好！"])

    def test_stop_with_non_pursuing_candidate_is_trimmed_to_one(self):
        result = parse_advice(advice(strategy="收线"))
        self.assertEqual([c.text for c in result.candidates], ["那早点睡，明天再聊"])

    def test_stop_drops_pursuing_candidate(self):
        result = parse_advice(advice(strategy="收线", candidates=[
            {"text": "再给我一次机会好吗？", "weight": 90},
            {"text": "好，听你的", "weight": 70},
        ]))
        self.assertEqual([c.text for c in result.candidates], ["好，听你的"])

    def test_explicit_refusal_with_candidates_is_rejected(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(strategy="收线", boundary="explicit_refusal"))
        self.assertEqual(ctx.exception.code, "BOUNDARY_VIOLATION")

    def test_refusal_must_be_stop(self):
        for strategy in ("承接", "约见"):
            with self.subTest(strategy=strategy):
                with self.assertRaises(PipelineError) as ctx:
                    parse_advice(advice(strategy=strategy, boundary="explicit_refusal"))
                self.assertEqual(ctx.exception.code, "BOUNDARY_VIOLATION")

    def test_refusal_expected_but_missing(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(), refusal_expected=True)
        self.assertEqual(ctx.exception.code, "BOUNDARY_VIOLATION")

    def test_refusal_ok(self):
        result = parse_advice(advice(strategy="收线", candidates=[], boundary="explicit_refusal",
                                     facts=["她说「别再找我」"]), refusal_expected=True)
        self.assertEqual(result.boundary, "explicit_refusal")
        self.assertEqual(result.candidates, ())

    def test_confidence_without_facts(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(facts=[], intent_confidence=0.9))
        self.assertEqual(ctx.exception.code, "CONFIDENCE_WITHOUT_EVIDENCE")
        result = parse_advice(advice(facts=[], intent_confidence=None))
        self.assertIsNone(result.intent_confidence)

    def test_expected_strategy_mismatch(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(strategy="约见"), expected_strategy=Strategy.EASE)
        self.assertEqual(ctx.exception.code, "STRATEGY_MISMATCH")

    def test_missing_strategy_falls_back_only_when_expected(self):
        # 关思考后的模型常漏回 strategy 字段；策略阶段已定好，回复阶段可以补。
        result = parse_advice(advice(strategy=None), expected_strategy=Strategy.EASE)
        self.assertEqual(result.strategy, Strategy.EASE)
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(strategy=None))
        self.assertEqual(ctx.exception.code, "INVALID_MODE")

    def test_bad_strategy_and_boundary(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(strategy="强推"))
        self.assertEqual(ctx.exception.code, "INVALID_MODE")
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(boundary="maybe"))
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_candidate_newlines_are_flattened(self):
        raw = advice(candidates=[{"text": "改需求的都该被拉出去\\n你今晚几点能歇"},
                                 {"text": "第一行\n第二行"}])
        result = parse_advice(raw)
        self.assertEqual([c.text for c in result.candidates],
                         ["改需求的都该被拉出去 你今晚几点能歇", "第一行 第二行"])

    def test_candidate_weights_are_bounded(self):
        good = advice(candidates=[
            {"text": "那早点睡", "weight": 82},
            {"text": "辛苦啦", "weight": 61},
        ])
        result = parse_advice(good)
        self.assertEqual([c.weight for c in result.candidates], [82.0, 61.0])
        bad = advice(candidates=[{"text": "那早点睡", "weight": 180},
                                 {"text": "辛苦啦", "weight": "高"}])
        result = parse_advice(bad)
        self.assertEqual([c.weight for c in result.candidates], [None, None])

    def test_missing_required_text(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(intent=""))
        self.assertEqual(ctx.exception.code, "INVALID_FIELD")
        with self.assertRaises(PipelineError) as ctx:
            parse_advice(advice(intent="很长的意图" * 40))
        self.assertEqual(ctx.exception.code, "FIELD_TOO_LONG")


class StrategyParseTests(unittest.TestCase):
    def test_ok(self):
        raw = json.dumps({"strategy": "承接", "confidence": 0.4,
                          "facts": ["她先发了消息"], "unknowns": ["她是否在忙"],
                          "intent": "可能想找人说话"}, ensure_ascii=False)
        strategy, confidence, facts, unknowns, intent = parse_strategy(raw)
        self.assertEqual(strategy, Strategy.ACKNOWLEDGE)
        self.assertEqual(confidence, 0.4)
        self.assertEqual(facts, ("她先发了消息",))
        self.assertEqual(intent, "可能想找人说话")

    def test_confidence_needs_facts(self):
        with self.assertRaises(PipelineError) as ctx:
            parse_strategy(json.dumps({"strategy": "降压", "confidence": 0.8, "facts": []}))
        self.assertEqual(ctx.exception.code, "CONFIDENCE_WITHOUT_EVIDENCE")

    def test_all_strategies_parse(self):
        for name in STRATEGIES:
            with self.subTest(name=name):
                strategy, *_ = parse_strategy(json.dumps({"strategy": name, "facts": ["x"]},
                                                         ensure_ascii=False))
                self.assertEqual(strategy.value, name)


if __name__ == "__main__":
    unittest.main()
