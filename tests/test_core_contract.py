# -*- coding: utf-8 -*-
"""契约层测试：golden 样本、序列化往返、语义校验、错误码稳定性。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from multichat_core import ContractError  # noqa: E402
from multichat_core import contract  # noqa: E402
from multichat_core import models as m  # noqa: E402


def code_of(callable_) -> str:
    try:
        callable_()
    except ContractError as exc:
        return exc.code
    raise AssertionError("预期抛出 ContractError，实际通过")


class GoldenTests(unittest.TestCase):
    def test_all_fixtures_checked(self):
        # 数量写死：少一个 golden 就是少一条被钉住的语义，别让 assertGreaterEqual 掩盖掉
        fixtures = list(contract.iter_golden())
        self.assertEqual(len(fixtures), 17)
        for path, data in fixtures:
            with self.subTest(path.name):
                contract.check_fixture(data)

    def test_valid_payloads_round_trip(self):
        for path, data in contract.iter_golden():
            if data.get("expected_error"):
                continue
            with self.subTest(path.name):
                model = contract.validate(data["kind"], data["payload"])
                again = json.loads(m.dumps(model))
                self.assertEqual(again, data["payload"])

    def test_fixture_must_reject_when_expected(self):
        bad = {"kind": "conversation_snapshot", "payload": {},
               "expected_error": "NEEDS_OCR"}
        with self.assertRaises(ContractError):
            contract.check_fixture(bad)

    def test_unknown_kind(self):
        self.assertEqual(code_of(lambda: contract.build("nope", {})), "UNKNOWN_KIND")


class MessageTests(unittest.TestCase):
    def test_sender_three_states_only(self):
        with self.assertRaises(ContractError):
            m.Message.from_dict({"sender": "left", "content": "你好"})
        self.assertEqual(code_of(lambda: m.Message.from_dict({"sender": "left", "content": "你好"})),
                         "INVALID_FIELD")

    def test_control_characters_rejected(self):
        self.assertEqual(code_of(lambda: m.Message(sender=m.Sender.ME, content="a\x00b")),
                         "INVALID_FIELD")

    def test_confidence_bounds(self):
        self.assertEqual(code_of(lambda: m.Message(sender=m.Sender.ME, content="好", confidence=1.2)),
                         "INVALID_FIELD")
        self.assertEqual(code_of(lambda: m.Message(sender=m.Sender.ME, content="好", confidence=True)),
                         "INVALID_FIELD")

    def test_timestamp_format(self):
        self.assertEqual(code_of(lambda: m.Message(
            sender=m.Sender.ME, content="好", timestamp="昨天下午")), "INVALID_FIELD")

    def test_uncertain_flag(self):
        self.assertTrue(m.Message(sender=m.Sender.UNKNOWN, content="在吗").is_uncertain)
        self.assertTrue(m.Message(sender=m.Sender.OTHER, content="在吗", confidence=0.4).is_uncertain)
        self.assertFalse(m.Message(sender=m.Sender.OTHER, content="在吗", confidence=0.9).is_uncertain)


class SnapshotTests(unittest.TestCase):
    def snapshot(self, messages, **kwargs):
        base = dict(platform="wechat", conversation_id="wxid_a", conversation_title="小雨",
                    messages=tuple(messages), captured_at="2026-12-03T10:00:00+08:00",
                    source=m.Source.ACCESSIBILITY, adapter_version="test/1")
        base.update(kwargs)
        return m.ConversationSnapshot(**base)

    def test_needs_ocr_on_empty(self):
        snap = self.snapshot([])
        self.assertTrue(snap.needs_ocr)
        self.assertEqual(code_of(snap.validate_for_analysis), "NEEDS_OCR")

    def test_all_unknown_rejected(self):
        snap = self.snapshot([m.Message(sender=m.Sender.UNKNOWN, content="在吗", ordinal=0)])
        self.assertEqual(code_of(snap.validate_for_analysis), "UNCERTAIN_SPEAKERS")

    def test_partly_unknown_allowed(self):
        snap = self.snapshot([
            m.Message(sender=m.Sender.OTHER, content="在吗", ordinal=0),
            m.Message(sender=m.Sender.UNKNOWN, content="在的", ordinal=1, confidence=0.4),
        ])
        snap.validate_for_analysis()
        self.assertIn("说话人待确认", snap.transcript())

    def test_duplicate_ordinals_rejected(self):
        self.assertEqual(code_of(lambda: self.snapshot([
            m.Message(sender=m.Sender.ME, content="a", ordinal=1),
            m.Message(sender=m.Sender.OTHER, content="b", ordinal=1),
        ])), "INVALID_ORDER")

    def test_transcript_budget(self):
        self.assertEqual(code_of(lambda: self.snapshot([
            m.Message(sender=m.Sender.ME, content="长" * 3900, ordinal=0),
            m.Message(sender=m.Sender.OTHER, content="长" * 3900, ordinal=1),
            m.Message(sender=m.Sender.ME, content="长" * 3900, ordinal=2),
            m.Message(sender=m.Sender.OTHER, content="长" * 3900, ordinal=3),
        ])), "TRANSCRIPT_TOO_LONG")

    def test_conversation_key_ignores_content(self):
        one = self.snapshot([m.Message(sender=m.Sender.ME, content="a", ordinal=0)])
        two = self.snapshot([m.Message(sender=m.Sender.ME, content="b", ordinal=0)])
        self.assertEqual(one.conversation_key, two.conversation_key)
        self.assertNotEqual(one.identity, two.identity)

    def test_same_name_different_contact_never_collides(self):
        one = self.snapshot([m.Message(sender=m.Sender.ME, content="a", ordinal=0)])
        other = self.snapshot([m.Message(sender=m.Sender.ME, content="a", ordinal=0)],
                              conversation_id="wxid_b")
        self.assertNotEqual(one.conversation_key, other.conversation_key)
        self.assertNotEqual(one.identity, other.identity)

    def test_speaker_labels_in_group(self):
        snap = self.snapshot([
            m.Message(sender=m.Sender.OTHER, content="七点？", ordinal=0, sender_label="老K"),
        ], is_group=True)
        self.assertEqual(snap.transcript(), "对方（老K）：七点？")

    def test_unknown_message_not_rendered_as_speaker(self):
        snap = self.snapshot([
            m.Message(sender=m.Sender.OTHER, content="你好", ordinal=0),
            m.Message(sender=m.Sender.UNKNOWN, content="在吗", ordinal=1, confidence=0.5),
        ])
        self.assertIn("说话人待确认：在吗[OCR待核对]", snap.transcript())


class AnalysisRequestTests(unittest.TestCase):
    def snapshot(self):
        return SnapshotTests.snapshot(self, [
            m.Message(sender=m.Sender.OTHER, content="在吗", ordinal=0),
            m.Message(sender=m.Sender.ME, content="在", ordinal=1),
        ])

    def test_consent_token_required(self):
        request = m.AnalysisRequest(snapshot=self.snapshot(), consent_token="")
        self.assertEqual(code_of(request.validate), "CONSENT_REQUIRED")

    def test_contact_platform_mismatch(self):
        request = m.AnalysisRequest(snapshot=self.snapshot(), consent_token="t",
                                    contact_id="qq:8899")
        self.assertEqual(code_of(request.validate), "CONTACT_MISMATCH")

    def test_generic_platform_allows_unqualified_contact(self):
        snap = SnapshotTests.snapshot(self, [
            m.Message(sender=m.Sender.ME, content="在", ordinal=0),
        ], platform="generic", conversation_id="manual-001")
        request = m.AnalysisRequest(snapshot=snap, consent_token="t", contact_id="manual-001")
        request.validate()

    def test_recent_window_all_unknown(self):
        snap = SnapshotTests.snapshot(self, [
            m.Message(sender=m.Sender.ME, content="在", ordinal=0),
            m.Message(sender=m.Sender.UNKNOWN, content="嗯", ordinal=1),
            m.Message(sender=m.Sender.UNKNOWN, content="好", ordinal=2),
            m.Message(sender=m.Sender.UNKNOWN, content="那", ordinal=3),
            m.Message(sender=m.Sender.UNKNOWN, content="行", ordinal=4),
        ])
        request = m.AnalysisRequest(snapshot=snap, consent_token="t", context_limit=4)
        self.assertEqual(code_of(request.validate), "UNCERTAIN_SPEAKERS")

    def test_context_limit_bounds(self):
        self.assertEqual(code_of(lambda: m.AnalysisRequest(
            snapshot=self.snapshot(), consent_token="t", context_limit=3)), "INVALID_FIELD")

    def test_unknown_stage_goal(self):
        self.assertEqual(code_of(lambda: m.AnalysisRequest(
            snapshot=self.snapshot(), consent_token="t", relationship_stage="灵魂伴侣")),
            "INVALID_FIELD")


class AnalysisResultTests(unittest.TestCase):
    def result(self, **overrides):
        base = dict(
            support="先接住", intent="可能想聊天", facts=("对方说刚到家",),
            hypotheses=(), unknowns=(), strategy=m.Strategy.ACKNOWLEDGE,
            recommendation="接一句", next_step="等她回", stop_condition="只回单字就收",
            candidates=(m.Candidate(text="刚到家啊", reason="同频", tradeoff="信息少", weight=60.0),),
            ranking_status=m.RankingStatus.RANKED, session_revision=2,
        )
        base.update(overrides)
        return m.AnalysisResult(**base)

    def test_confidence_needs_facts(self):
        self.assertEqual(code_of(lambda: self.result(facts=(), intent_confidence=0.5)),
                         "CONFIDENCE_WITHOUT_EVIDENCE")

    def test_confidence_without_intent_is_allowed_only_with_facts(self):
        self.result(intent_confidence=None)

    def test_explicit_refusal_has_no_candidates(self):
        self.assertEqual(code_of(lambda: self.result(boundary="explicit_refusal")),
                         "BOUNDARY_VIOLATION")
        m.AnalysisResult(support="", intent="明确拒绝", facts=("别再找我",), hypotheses=(),
                         unknowns=(), strategy=m.Strategy.STOP, recommendation="停止",
                         next_step="归档", stop_condition="边界已明确", candidates=(),
                         boundary="explicit_refusal").to_dict()

    def test_unknown_strategy_rejected(self):
        self.assertEqual(code_of(lambda: self.result(strategy="硬撩")), "INVALID_FIELD")

    def test_candidate_weight_bounds(self):
        self.assertEqual(code_of(lambda: m.Candidate(text="好", weight=120)),
                         "INVALID_FIELD")

    def test_strategy_decision_probabilities_keys(self):
        self.assertEqual(code_of(lambda: m.StrategyDecision(
            engine=m.StrategyEngine.DEEPSEEK, model="deepseek-flash",
            strategy=m.Strategy.NUDGE, probabilities={"硬撩": 0.5})), "INVALID_FIELD")

    def test_result_round_trip_stable(self):
        result = self.result()
        again = m.AnalysisResult.from_dict(json.loads(m.dumps(result)))
        self.assertEqual(m.dumps(again), m.dumps(result))


class CapabilityTests(unittest.TestCase):
    def test_verified_requires_device(self):
        self.assertEqual(code_of(lambda: m.FeatureCapability(
            status=m.VerifyStatus.VERIFIED, verified_on="")), "UNVERIFIED_CLAIM")

    def test_unsupported_has_no_features(self):
        self.assertEqual(code_of(lambda: m.CapabilitySet(
            platform_id="wechat", level=m.CapabilityLevel.UNSUPPORTED,
            features={"draft_fill": m.FeatureCapability(status=m.VerifyStatus.PENDING_DEVICE)},
        )), "INVALID_FIELD")

    def test_claims_only_verified(self):
        caps = m.CapabilitySet(
            platform_id="qq", level=m.CapabilityLevel.ADAPTER,
            features={
                "single_chat": m.FeatureCapability(status=m.VerifyStatus.VERIFIED,
                                                   verified_on="Win10/QQNT 9.9"),
                "group_chat": m.FeatureCapability(status=m.VerifyStatus.PENDING_DEVICE),
            })
        self.assertEqual(caps.claims, ("single_chat",))


class ContactAndConsentTests(unittest.TestCase):
    def test_linked_ids_format(self):
        self.assertEqual(code_of(lambda: m.ContactProfile(
            platform="wechat", contact_id="a", label="小雨", linked_ids=("qq8899",))),
            "INVALID_FIELD")

    def test_self_link_rejected(self):
        self.assertEqual(code_of(lambda: m.ContactProfile(
            platform="wechat", contact_id="a", label="小雨", linked_ids=("wechat:a",))),
            "INVALID_FIELD")

    def test_consent_requires_token_when_granted(self):
        self.assertEqual(code_of(lambda: m.ConsentState(granted=True, paused=False, token="")),
                         "INVALID_FIELD")

    def test_consent_paused_requires_granted(self):
        self.assertEqual(code_of(lambda: m.ConsentState(granted=False, paused=True, token="")),
                         "INVALID_FIELD")
        self.assertFalse(m.ConsentState(granted=True, paused=True, token="t").active)


class SchemaAlignmentTests(unittest.TestCase):
    """schema 的 required 列表与 enum 取值必须与 golden 实际内容逐键一致，防止契约漂移。"""

    KIND_TO_DEF = {
        "conversation_snapshot": "ConversationSnapshot",
        "analysis_request": "AnalysisRequest",
        "analysis_result": "AnalysisResult",
        "contact_profile": "ContactProfile",
        "consent_state": "ConsentState",
        "capability_set": "CapabilitySet",
    }

    @classmethod
    def setUpClass(cls):
        path = ROOT / "contracts" / "schema" / "multichat_contract.schema.json"
        cls.schema = json.loads(path.read_text(encoding="utf-8"))["$defs"]

    def required(self, name):
        return set(self.schema[name]["required"])

    def enum_of(self, name, prop):
        return self.schema[name]["properties"][prop]["enum"]

    def test_required_matches_payload(self):
        for path, data in contract.iter_golden():
            if data.get("expected_error"):
                continue
            with self.subTest(path.name):
                name = self.KIND_TO_DEF[data["kind"]]
                self.assertEqual(self.required(name), set(data["payload"].keys()))

    def test_enum_matches_golden_values(self):
        """枚举比 required 更容易漂：多一个 jev、少一个 none，golden 照样能跑通。

        这里拿 schema 里声明的 enum 和 golden 里真实出现的取值对撞：
        golden 出现过的值必须在 enum 里，且 enum 不能有 golden 从未出现过的值
        （除了模型侧可以额外提供、Windows 端没接的那几种）。
        """
        seen = {}
        for path, data in contract.iter_golden():
            if data.get("expected_error"):
                continue
            payload = data["payload"]
            with self.subTest(path.name):
                if data["kind"] == "analysis_request":
                    seen.setdefault("strategy_engine", set()).add(payload["strategy_engine"])
                if data["kind"] == "analysis_result" and payload["strategy_decision"]:
                    seen.setdefault("engine", set()).add(payload["strategy_decision"]["engine"])
        self.assertTrue(seen, "golden 里没有任何策略引擎取值，样本失效了")
        for name, prop in (("AnalysisRequest", "strategy_engine"),
                           ("StrategyDecision", "engine")):
            declared = set(self.enum_of(name, prop))
            used = seen[prop]
            self.assertLessEqual(used, declared, f"{name}.{prop} 的 enum 漏了 golden 用到的值")
            self.assertLessEqual(declared, {"deepseek", "none"},
                                 f"{name}.{prop} 的 enum 出现了模型层已不存在的引擎")
            self.assertEqual(declared, {e.value for e in m.StrategyEngine},
                             f"{name}.{prop} 的 enum 必须与 models.StrategyEngine 完全一致")

    def test_nested_defs_match(self):
        for path, data in contract.iter_golden():
            if data.get("expected_error"):
                continue
            payload = data["payload"]
            with self.subTest(path.name):
                if data["kind"] == "conversation_snapshot":
                    for item in payload["messages"]:
                        self.assertEqual(self.required("Message"), set(item.keys()))
                if data["kind"] == "analysis_request":
                    for item in payload["snapshot"]["messages"]:
                        self.assertEqual(self.required("Message"), set(item.keys()))
                if data["kind"] == "analysis_result":
                    for item in payload["candidates"]:
                        self.assertEqual(self.required("Candidate"), set(item.keys()))
                    decision = payload["strategy_decision"]
                    if decision is not None:
                        self.assertEqual(self.required("StrategyDecision"), set(decision.keys()))
                if data["kind"] == "capability_set":
                    for item in payload["features"].values():
                        self.assertEqual(self.required("FeatureCapability"), set(item.keys()))


if __name__ == "__main__":
    unittest.main()
