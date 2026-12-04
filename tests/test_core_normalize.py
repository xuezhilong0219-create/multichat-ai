# -*- coding: utf-8 -*-
"""归一化测试：结构化来源不许去重、OCR 才允许、说话人永不臆测。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from multichat_core import ContractError  # noqa: E402
from multichat_core import models as m  # noqa: E402
from multichat_core.normalize import (  # noqa: E402
    build_snapshot, dedupe_adjacent, merge_from_ocr, normalize_messages,
    sender_from_side, similar_text,
)


def msg(sender, text, ordinal=0, *, conf=1.0, label="", ctype=m.ContentType.TEXT):
    return m.Message(sender=sender, content=text, ordinal=ordinal, confidence=conf,
                     sender_label=label, content_type=ctype)


class SenderTests(unittest.TestCase):
    def test_aliases(self):
        self.assertIs(sender_from_side("me"), m.Sender.ME)
        self.assertIs(sender_from_side("我"), m.Sender.ME)
        self.assertIs(sender_from_side("right"), m.Sender.ME)
        self.assertIs(sender_from_side("other"), m.Sender.OTHER)
        self.assertIs(sender_from_side("对方"), m.Sender.OTHER)

    def test_unknown_sides_never_guessed(self):
        for side in ("", None, "question", "系统", 3, object()):
            self.assertIs(sender_from_side(side), m.Sender.UNKNOWN)

    def test_unknown_speaker_preserved_through_normalize(self):
        messages = [msg(m.Sender.UNKNOWN, "在吗", 0, conf=0.4)]
        kept, report = normalize_messages(messages)
        self.assertIs(kept[0].sender, m.Sender.UNKNOWN)
        self.assertEqual(report.unknown_speakers, 1)


class SimilarityTests(unittest.TestCase):
    def test_ocr_jitter(self):
        self.assertTrue(similar_text("不好意思", "不好竟思"))
        self.assertFalse(similar_text("在吗", "周末有空吗"))

    def test_short_single_char_noise(self):
        self.assertTrue(similar_text("好的呀", "好嘀呀"))


class DedupeTests(unittest.TestCase):
    def test_ocr_merges_adjacent_duplicate(self):
        messages = [msg(m.Sender.OTHER, "在吗", 0), msg(m.Sender.OTHER, "在吗", 1),
                    msg(m.Sender.ME, "在", 2)]
        kept, dropped = dedupe_adjacent(messages)
        self.assertEqual(dropped, 1)
        self.assertEqual([x.content for x in kept], ["在吗", "在"])

    def test_ocr_does_not_merge_different_senders(self):
        messages = [msg(m.Sender.OTHER, "在吗", 0), msg(m.Sender.ME, "在吗", 1)]
        kept, dropped = dedupe_adjacent(messages)
        self.assertEqual(dropped, 0)
        self.assertEqual(len(kept), 2)

    def test_ocr_keeps_label_boundaries(self):
        messages = [msg(m.Sender.OTHER, "我可以", 0, label="老K"),
                    msg(m.Sender.OTHER, "我可以", 1, label="阿哲")]
        kept, dropped = dedupe_adjacent(messages)
        self.assertEqual(dropped, 0)

    def test_structured_never_dedupes(self):
        messages = [msg(m.Sender.OTHER, "在吗", 0), msg(m.Sender.OTHER, "在吗", 1)]
        kept, report = normalize_messages(messages, mode="structured")
        self.assertEqual(len(kept), 2)
        self.assertEqual(report.dropped_duplicates, 0)

    def test_structured_keeps_identical_consecutive_messages(self):
        messages = [msg(m.Sender.ME, "在", 0), msg(m.Sender.ME, "在", 1)]
        kept, _ = normalize_messages(messages, mode="structured")
        self.assertEqual([x.ordinal for x in kept], [0, 1])

    def test_bad_mode(self):
        with self.assertRaises(ContractError) as ctx:
            normalize_messages([msg(m.Sender.ME, "在")], mode="guess")
        self.assertEqual(ctx.exception.code, "INVALID_MODE")


class BuildSnapshotTests(unittest.TestCase):
    def test_renumbering(self):
        messages = [msg(m.Sender.OTHER, "a", 5), msg(m.Sender.ME, "b", 9)]
        snap, report = build_snapshot(
            platform="wechat", conversation_id="w1", title="小雨", messages=messages,
            captured_at="2026-12-03T10:00:00+08:00", source=m.Source.MANUAL_TEXT,
            adapter_version="test/1")
        self.assertEqual([x.ordinal for x in snap.messages], [0, 1])
        self.assertTrue(report.renumbered)

    def test_ocr_source_selects_ocr_mode(self):
        messages = [msg(m.Sender.OTHER, "在吗", 0), msg(m.Sender.OTHER, "在吗", 1)]
        snap, report = build_snapshot(
            platform="qq", conversation_id="q1", title="阿哲", messages=messages,
            captured_at="2026-12-03T10:00:00+08:00", source=m.Source.WINDOW_OCR,
            adapter_version="test/1")
        self.assertEqual(len(snap.messages), 1)
        self.assertEqual(report.dropped_duplicates, 1)

    def test_manual_text_is_structured(self):
        messages = [msg(m.Sender.OTHER, "在吗", 0), msg(m.Sender.OTHER, "在吗", 1)]
        snap, _ = build_snapshot(
            platform="generic", conversation_id="m1", title="粘贴文本", messages=messages,
            captured_at="2026-12-03T10:00:00+08:00", source=m.Source.MANUAL_TEXT,
            adapter_version="test/1")
        self.assertEqual(len(snap.messages), 2)

    def test_empty_capture_marks_needs_ocr(self):
        snap, _ = build_snapshot(
            platform="qq", conversation_id="q1", title="阿哲", messages=[],
            captured_at="2026-12-03T10:00:00+08:00", source=m.Source.ACCESSIBILITY,
            adapter_version="test/1")
        self.assertTrue(snap.needs_ocr)

    def test_merge_from_ocr_skips_overlap(self):
        previous = [msg(m.Sender.OTHER, "在吗", 0), msg(m.Sender.ME, "在", 1)]
        incoming = [msg(m.Sender.ME, "在", 0), msg(m.Sender.OTHER, "周末有空吗", 1)]
        merged = merge_from_ocr(previous, incoming)
        self.assertEqual([x.content for x in merged], ["在吗", "在", "周末有空吗"])
        self.assertEqual([x.ordinal for x in merged], [0, 1, 2])


if __name__ == "__main__":
    unittest.main()
