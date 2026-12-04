import unittest

from integrations.jev_windows.core.transcript import (as_peer_message, format_review_rows,
                                                       is_scrollback, looks_like_group_title,
                                                       merge_transcript, merge_reviewed_transcript,
                                                       normalize_pasted_rows, parse_review_rows,
                                                       similar)


class TranscriptMergeTest(unittest.TestCase):
    def _texts(self, rows):
        return [t for _, t in rows]

    def test_scrollback_overlapping_head_prepends_in_order(self):
        old = [("me", "行，周六见"), ("her", "好呀"), ("me", "那到时候联系")]
        scan = [("her", "在吗"), ("me", "在的"), ("her", "周六见吗"), ("me", "行，周六见")]
        merged = merge_transcript(old, scan)
        self.assertEqual(self._texts(merged),
                         ["在吗", "在的", "周六见吗", "行，周六见", "好呀", "那到时候联系"])

    def test_no_overlap_treats_scan_as_older(self):
        old = [("her", "好呀")]
        scan = [("her", "更早的一句话")]
        self.assertEqual(self._texts(merge_transcript(old, scan)), ["更早的一句话", "好呀"])

    def test_latest_view_matches_tail_without_duplicates(self):
        old = [("me", "一"), ("her", "二"), ("me", "三")]
        scan = [("her", "二"), ("me", "三")]
        self.assertEqual(self._texts(merge_transcript(old, scan)), ["一", "二", "三"])

    def test_scan_covering_editor_inserts_older_part_in_place(self):
        old = [("me", "你好"), ("her", "在的")]
        scan = [("her", "更早的一条"), ("me", "你好"), ("her", "在的")]
        self.assertEqual(self._texts(merge_transcript(old, scan)),
                         ["更早的一条", "你好", "在的"])

    def test_empty_sides_pass_through(self):
        self.assertEqual(merge_transcript([], [("me", "x")]), [("me", "x")])
        self.assertEqual(merge_transcript([("me", "x")], []), [("me", "x")])

    def test_new_messages_follow_overlapping_history(self):
        old = [("me", "一"), ("her", "二")]
        scan = [("her", "二"), ("her", "二点五")]
        self.assertEqual(self._texts(merge_transcript(old, scan)), ["一", "二", "二点五"])

    def test_missing_middle_message_keeps_chronological_order(self):
        old = [("me", "A"), ("her", "C")]
        scan = [("me", "A"), ("me", "B"), ("her", "C")]
        self.assertEqual(self._texts(merge_transcript(old, scan)), ["A", "B", "C"])

    def test_review_accumulation_keeps_edited_identity_and_text(self):
        source = [("her", "周五再问我")]
        reviewed = [("me", "周五再问我吧")]
        latest = source + [("her", "下午有空")]
        self.assertEqual(merge_reviewed_transcript(reviewed, source, latest),
                         reviewed + [latest[-1]])

    def test_review_accumulation_does_not_restore_deleted_ocr(self):
        source = [("her", "系统噪声"), ("me", "周末见")]
        reviewed = source[1:]
        latest = source + [("her", "几点")]
        self.assertEqual(merge_reviewed_transcript(reviewed, source, latest),
                         reviewed + [latest[-1]])

    def test_review_accumulation_preserves_manual_insert(self):
        source = [("her", "A"), ("me", "B")]
        reviewed = [source[0], ("her", "人工补充"), source[1]]
        latest = [("her", "更早的内容")] + source
        self.assertEqual(merge_reviewed_transcript(reviewed, source, latest),
                         [latest[0]] + reviewed)

    def test_unknown_speaker_stays_invalid_after_formatting(self):
        self.assertEqual(format_review_rows([("", "未标明说话人")]), ["未标明说话人"])

    def test_duplicate_rows_within_scan_kept_once(self):
        scan = [("me", "在吗"), ("me", "在吗"), ("her", "在的")]
        self.assertEqual(self._texts(merge_transcript([], scan)), ["在吗", "在的"])

    def test_accumulating_the_same_window_twice_adds_nothing(self):
        old = [("me", "A"), ("her", "B")]
        once = merge_transcript(old, [("me", "A"), ("her", "B")])
        twice = merge_transcript(once, [("me", "A"), ("her", "B")])
        self.assertEqual(self._texts(twice), ["A", "B"])


class ScrollbackDetectTest(unittest.TestCase):
    def test_new_message_below_known_region_is_not_scrollback(self):
        known = [10.0, 20.0]
        unknown = [("her", "新来的消息", 30.0)]
        self.assertFalse(is_scrollback(known, unknown))

    def test_unknown_row_above_known_region_is_scrollback(self):
        known = [100.0, 120.0]
        unknown = [("her", "翻上去露出来的旧消息", 40.0)]
        self.assertTrue(is_scrollback(known, unknown))

    def test_all_unknown_view_is_scrollback(self):
        self.assertTrue(is_scrollback([], [("me", "整屏都是没见过的", 50.0)]))

    def test_empty_unknown_is_not_scrollback(self):
        self.assertFalse(is_scrollback([10.0], []))
        self.assertFalse(is_scrollback([], []))


class PastedTranscriptTest(unittest.TestCase):
    def test_normalizes_timestamp_and_halfwidth_colon(self):
        rows, unknown = normalize_pasted_rows(
            "[2026/11/2 14:53] 我: 刚看到消息\n昨天 18:21 对方：明天有空吗？")
        self.assertEqual(rows, ["我：刚看到消息", "对方：明天有空吗？"])
        self.assertEqual(unknown, 0)

    def test_unlabelled_lines_are_not_guessed(self):
        rows, unknown = normalize_pasted_rows("在吗\n我：在\n明天见")
        self.assertEqual(rows, ["在吗", "我：在", "明天见"])
        self.assertEqual(unknown, 2)

    def test_single_peer_message_strips_time_and_label(self):
        self.assertEqual(as_peer_message("[2026/11/2 14:53] 对方: 明天有空吗？"),
                         "对方：明天有空吗？")
        self.assertEqual(as_peer_message("明天有空吗？"), "对方：明天有空吗？")
        self.assertEqual(as_peer_message("  "), "")


class ReviewRowsTest(unittest.TestCase):
    def test_roundtrip(self):
        rows = [("her", "A"), ("me", "B"), ("her", "C")]
        self.assertEqual(parse_review_rows(format_review_rows(rows)), rows)

    def test_unknown_prefix_is_kept_as_is(self):
        self.assertEqual(parse_review_rows(["随便一行"]), [("", "随便一行")])


class GroupTitleTest(unittest.TestCase):
    def test_member_count_suffix_is_a_group(self):
        self.assertTrue(looks_like_group_title("神之墓地3 (1835)"))
        self.assertTrue(looks_like_group_title("初雪（151）"))

    def test_plain_names_are_not_groups(self):
        self.assertFalse(looks_like_group_title("乌斯托傲恩日月"))
        self.assertFalse(looks_like_group_title("乌斯托傲恩日月7"))  # 结尾有数字但没有括号
        self.assertFalse(looks_like_group_title("小分队（筹）"))      # 有括号但不是人数
        self.assertFalse(looks_like_group_title(""))


class SimilarTest(unittest.TestCase):
    def test_ocr_jitter_is_similar(self):
        self.assertTrue(similar("不好意思", "不好竟思"))
        self.assertTrue(similar("傻逼了", "傻逼"))

    def test_different_messages_are_not_similar(self):
        self.assertFalse(similar("晚上好", "今天去哪吃"))


if __name__ == "__main__":
    unittest.main()
