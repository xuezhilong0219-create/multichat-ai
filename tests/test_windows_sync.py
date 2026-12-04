import json
import unittest
from unittest.mock import patch

from integrations.jev_windows.core import experience


class WindowsSyncTest(unittest.TestCase):
    def test_details_and_rewrite_use_verified_own_words(self):
        messages = [("me", "行，周六见"), ("her", "好呀")]
        result = {"candidates": ["那周六见吧", "好的，周六见"], "goutou": {"action": "承接"}}
        responses = [json.dumps({"intent": "愿意继续聊", "facts": ["对方说好呀"],
                                 "hypotheses": [], "unknowns": ["具体时间"], "next_step": "确定时间"}),
                     '["行，周六见","好，周六见"]',
                     '{"scores":[{"id":0,"score":60},{"id":1,"score":40}]}']
        with patch.object(experience, "_ask", side_effect=responses) as ask:
            detail = experience.details(messages, "朋友", result, provider="deepseek", model="m", key="dummy")
            rewritten, weights = experience.rewrite(messages, result, provider="deepseek", model="m", key="dummy")
        self.assertIn("对方说好呀", detail)
        self.assertEqual(rewritten, ["行，周六见", "好，周六见"])
        self.assertEqual(weights, [.6, .4])
        self.assertEqual(ask.call_args_list[1].args[1]["my_samples"], ["行，周六见"])

    def test_candidate_reason_includes_tradeoff(self):
        result = {"candidates": ["好，周六见"], "goutou": {"action": "承接"}}
        with patch.object(experience, "_ask", return_value='{"reason":"接住邀约",'
                         '"tradeoff":"还需要确认时间"}'):
            text = experience.explain([("her", "周六见吗")], "朋友", result, 0,
                                      provider="deepseek", model="m", key="dummy")
        self.assertIn("接住邀约", text)
        self.assertIn("还需要确认时间", text)

if __name__ == "__main__":
    unittest.main()
