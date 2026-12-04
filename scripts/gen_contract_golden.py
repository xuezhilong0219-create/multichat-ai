# -*- coding: utf-8 -*-
"""生成 contracts/golden 的跨端金标准样本。

用法：``python -B scripts/gen_contract_golden.py``
生成后必须跑 ``python -B -m multichat_core.contract`` 校验。
样本一旦变更，外部实现的契约测试会同步失败——这是有意的。
写文件固定用 \n，保证任何平台上重跑都得到同一份字节。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from multichat_core import models as m  # noqa: E402
from multichat_core.normalize import build_snapshot  # noqa: E402

GOLDEN = ROOT / "contracts" / "golden"
NOW = "2026-12-03T10:20:30+08:00"


def write(group: str, name: str, kind: str, payload: dict, expected: str | None = None) -> None:
    target = GOLDEN / group / f"{name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    body = {"kind": kind, "payload": payload, "expected_error": expected}
    # newline="" 是关键：Windows 上 write_text 会把 \n 翻译成 \r\n，
    # 于是同一条命令在 Linux/macOS 和 Windows 生成出两份字节不同的 golden，
    # CI 的「重跑后 git diff 必须为空」就永远是红的。
    with open(target, "w", encoding="utf-8", newline="") as handle:
        handle.write(json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def msg(sender: m.Sender, text: str, ordinal: int, *, label: str = "", conf: float = 1.0,
        ctype: m.ContentType = m.ContentType.TEXT, ts: str | None = None) -> m.Message:
    return m.Message(sender=sender, content=text, content_type=ctype, sender_label=label,
                     timestamp=ts, confidence=conf, ordinal=ordinal)


def wechat_single() -> m.ConversationSnapshot:
    messages = [
        msg(m.Sender.OTHER, "今天下班好晚", 0, ts="2026-12-03T19:40:00+08:00"),
        msg(m.Sender.ME, "辛苦 吃饭了吗", 1, ts="2026-12-03T19:41:00+08:00"),
        msg(m.Sender.OTHER, "还没 刚到家", 2, ts="2026-12-03T19:45:00+08:00"),
        msg(m.Sender.OTHER, "你那边也这么忙？", 3, ts="2026-12-03T19:45:30+08:00"),
    ]
    snapshot, _ = build_snapshot(
        platform="wechat", conversation_id="wxid_xiaoyu", title="小雨",
        messages=messages, captured_at=NOW, source=m.Source.ACCESSIBILITY,
        adapter_version="win-wechat/0.1.0", window_identity="hwnd:0x0012A3F0",
    )
    return snapshot


def qq_ocr() -> m.ConversationSnapshot:
    messages = [
        msg(m.Sender.OTHER, "在吗", 0, conf=0.93),
        msg(m.Sender.UNKNOWN, "在的", 1, conf=0.55),
        msg(m.Sender.OTHER, "周末有空吗", 2, conf=0.88),
    ]
    snapshot, _ = build_snapshot(
        platform="qq", conversation_id="qq_8899", title="阿哲",
        messages=messages, captured_at=NOW, source=m.Source.WINDOW_OCR,
        adapter_version="win-qqnt/0.1.0", window_identity="hwnd:0x000B7C11",
    )
    return snapshot


def group_snapshot() -> m.ConversationSnapshot:
    messages = [
        msg(m.Sender.OTHER, "周五晚上有人一起吗", 0, label="老K"),
        msg(m.Sender.ME, "我看看时间", 1),
        msg(m.Sender.OTHER, "我可以", 2, label="阿哲"),
        msg(m.Sender.OTHER, "那定七点？", 3, label="老K"),
    ]
    snapshot, _ = build_snapshot(
        platform="feishu", conversation_id="oc_7f3a", title="周末搭子（12）",
        messages=messages, captured_at=NOW, source=m.Source.ACCESSIBILITY,
        adapter_version="android-feishu/0.1.0", is_group=True,
    )
    return snapshot


def request_of(snapshot: m.ConversationSnapshot, **overrides) -> m.AnalysisRequest:
    payload = dict(
        snapshot=snapshot, scene=m.Scene.DAILY, consent_token="ct_2026_1203_a1b2",
        contact_id=f"{snapshot.platform}:{snapshot.conversation_id}",
        strategy_engine=m.StrategyEngine.NONE, context_limit=20,
        style="说话短，少用感叹号", relationship_stage="了解中",
        relationship_goal="自然接话", background="同事介绍认识，聊了三周",
    )
    payload.update(overrides)
    return m.AnalysisRequest(**payload)


def result_standard() -> m.AnalysisResult:
    decision = m.StrategyDecision(
        engine=m.StrategyEngine.NONE, model="deepseek-flash", strategy=m.Strategy.NUDGE,
        method="model_self_report", confidence=0.62,
        probabilities={"轻推": 0.62, "承接": 0.31, "澄清": 0.07},
        facts=("对方连续两条都在说自己的状态", "最后一条是开放式提问"),
    )
    return m.AnalysisResult(
        support="她不是不想聊，是刚到家还没缓过来。",
        intent="可能想接着聊，也可能只是顺口问一句",
        intent_confidence=0.62,
        facts=("对方主动说“刚到家”", "对方反问“你那边也这么忙？”"),
        hypotheses=("想找人接话", "想确认你也忙不忙"),
        unknowns=("她今晚是否还有精力聊天",),
        strategy=m.Strategy.NUDGE,
        recommendation="先接住她的累，再轻轻推一句自己的状态",
        next_step="等她回一句，再看要不要提周末",
        stop_condition="她只回单字或隔很久才回时收线",
        candidates=(
            m.Candidate(text="我也刚忙完 还没吃呢", reason="同频，不给压力",
                        tradeoff="信息量少，话题要靠她接", weight=46.0),
            m.Candidate(text="那你先吃点东西 别饿着", reason="关心具体，容易接",
                        tradeoff="略像照顾，关系没到可能显得越界", weight=34.0),
            m.Candidate(text="忙归忙 周末总得歇一天", reason="自然带到周末",
                        tradeoff="推进快半步，她可能还没想周末", weight=20.0),
        ),
        strategy_decision=decision, ranking_status=m.RankingStatus.RANKED, session_revision=3,
    )


def result_boundary() -> m.AnalysisResult:
    return m.AnalysisResult(
        support="她已经明确说了别再联系，这一步不需要再解释。",
        intent="明确拒绝继续联系",
        facts=("对方原话：别再找我了",),
        hypotheses=(),
        unknowns=(),
        strategy=m.Strategy.STOP,
        recommendation="停止推进，不回复或只回一句收到",
        next_step="把聊天归档，至少近期不再发起",
        stop_condition="她已经给出明确边界，本轮到此为止",
        candidates=(),
        boundary="explicit_refusal", session_revision=4,
    )


def contact() -> m.ContactProfile:
    return m.ContactProfile(
        platform="wechat", contact_id="wxid_xiaoyu", label="小雨",
        stage="了解中", goal="自然接话", background="同事介绍，聊了三周",
        notes="不喜欢被追问行程", linked_ids=("qq:qq_8899",), updated_at=NOW,
    )


def consent() -> m.ConsentState:
    return m.ConsentState(granted=True, paused=False, policy_version="1",
                          granted_at="2026-11-30T21:00:00+08:00", token="ct_2026_1203_a1b2")


def capability() -> m.CapabilitySet:
    return m.CapabilitySet(
        platform_id="qq", level=m.CapabilityLevel.ADAPTER, client_version="QQNT 9.9.7",
        features={
            "single_chat": m.FeatureCapability(
                status=m.VerifyStatus.VERIFIED,
                verified_on="Windows 10 22H2 / QQNT 9.9.7 / 100% 缩放", notes="主面板内嵌单聊"),
            "group_chat": m.FeatureCapability(
                status=m.VerifyStatus.PENDING_DEVICE, notes="识别到群聊会跳过"),
            "draft_fill": m.FeatureCapability(
                status=m.VerifyStatus.PENDING_DEVICE, notes="坐标填入，尚缺回读校验"),
        },
    )


def invalid_samples() -> None:
    base = wechat_single()
    all_unknown = base.to_dict()
    for item in all_unknown["messages"]:
        item["sender"] = "unknown"
        item["confidence"] = 0.5
    write("invalid", "request_all_unknown", "analysis_request", {
        **request_of(base).to_dict(), "snapshot": all_unknown,
    }, "UNCERTAIN_SPEAKERS")

    empty = base.to_dict()
    empty["messages"] = []
    write("invalid", "request_needs_ocr", "analysis_request", {
        **request_of(base).to_dict(), "snapshot": empty,
    }, "NEEDS_OCR")

    write("invalid", "request_contact_mismatch", "analysis_request", {
        **request_of(base).to_dict(), "contact_id": "qq:qq_8899",
    }, "CONTACT_MISMATCH")

    res = result_standard().to_dict()
    res["facts"] = []
    write("invalid", "result_confidence_without_facts", "analysis_result", res,
          "CONFIDENCE_WITHOUT_EVIDENCE")

    boundary = result_boundary().to_dict()
    boundary["candidates"] = [m.Candidate(text="再给我一次机会").to_dict()]
    write("invalid", "result_boundary_with_candidates", "analysis_result", boundary,
          "BOUNDARY_VIOLATION")

    bad_order = base.to_dict()
    bad_order["messages"][1]["ordinal"] = 0
    write("invalid", "snapshot_bad_order", "conversation_snapshot", bad_order, "INVALID_ORDER")

    too_many = result_standard().to_dict()
    too_many["candidates"] = [m.Candidate(text=f"候选{i}").to_dict() for i in range(4)]
    write("invalid", "result_too_many_candidates", "analysis_result", too_many, "INVALID_FIELD")

    write("invalid", "capability_unverified_claim", "capability_set", {
        "platform_id": "wechat", "level": "adapter", "features": {
            "draft_fill": {"status": "verified", "verified_on": "", "notes": ""},
        },
    }, "UNVERIFIED_CLAIM")


def main() -> int:
    write("snapshot", "wechat_single_accessibility", "conversation_snapshot",
          wechat_single().to_dict())
    write("snapshot", "qq_window_ocr_unknown", "conversation_snapshot", qq_ocr().to_dict())
    write("snapshot", "feishu_group_accessibility", "conversation_snapshot",
          group_snapshot().to_dict())
    write("request", "wechat_daily_request", "analysis_request",
          request_of(wechat_single()).to_dict())
    write("result", "advice_standard", "analysis_result", result_standard().to_dict())
    write("result", "advice_boundary_stop", "analysis_result", result_boundary().to_dict())
    write("memory", "contact_profile", "contact_profile", contact().to_dict())
    write("memory", "consent_state", "consent_state", consent().to_dict())
    write("capability", "qq_windows_capability", "capability_set", capability().to_dict())
    invalid_samples()
    print("golden written to", GOLDEN)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
