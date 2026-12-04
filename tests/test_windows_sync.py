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

    def test_json_wrapped_in_a_code_fence_is_still_understood(self):
        # 模型很爱把 JSON 包进 ```json 围栏。以前这里直接 json.loads，于是状态行出现
        # 「操作失败：Expecting value: line 1 column 1 (char 0)」——英文报错，用户看不懂。
        fence = "```"
        result = {"candidates": ["好，周六见"], "goutou": {"action": "承接"}}
        fenced = (fence + "json\n" + json.dumps({"intent": "愿意继续聊", "facts": ["对方说好呀"]})
                  + "\n" + fence)
        with patch.object(experience, "_ask", return_value=fenced):
            detail = experience.details([("her", "好呀")], "朋友", result,
                                        provider="deepseek", model="m", key="dummy")
        self.assertIn("对方说好呀", detail)

    def test_a_sentence_before_the_json_does_not_lose_the_answer(self):
        result = {"candidates": ["好，周六见"], "goutou": {"action": "承接"}}
        prose = '好的，这是解释：{"reason":"接住邀约","tradeoff":"还得确认时间"}'
        with patch.object(experience, "_ask", return_value=prose):
            text = experience.explain([("her", "周六见吗")], "朋友", result, 0,
                                      provider="deepseek", model="m", key="dummy")
        self.assertIn("接住邀约", text)

    def test_an_unparsable_answer_is_asked_for_once_more(self):
        # 模型偶尔答非所问：解析不了就问第二次，别直接把英文报错甩到状态行
        result = {"candidates": ["好，周六见"], "goutou": {"action": "承接"}}
        answers = ["抱歉，我没理解。", json.dumps({"reason": "接住邀约", "tradeoff": "要定时间"})]
        with patch.object(experience, "_ask", side_effect=answers) as ask:
            text = experience.explain([("her", "周六见吗")], "朋友", result, 0,
                                      provider="deepseek", model="m", key="dummy")
        self.assertIn("接住邀约", text)
        self.assertEqual(ask.call_count, 2)

    def test_two_unparsable_answers_say_it_in_chinese(self):
        result = {"candidates": ["好，周六见"], "goutou": {"action": "承接"}}
        with patch.object(experience, "_ask", return_value="不知道"):
            with self.assertRaises(ValueError) as raised:
                experience.explain([("her", "周六见吗")], "朋友", result, 0,
                                   provider="deepseek", model="m", key="dummy")
        message = str(raised.exception)
        self.assertIn("理由与代价", message)
        self.assertNotIn("Expecting value", message)

    def test_rewrite_keeps_the_candidates_when_scoring_goes_wrong(self):
        # 评分那段只是加分项：解析不了就退回「不分先后」，别把改写好的句子一起丢掉
        result = {"candidates": ["好，周六见"], "goutou": {"action": "承接"}}
        answers = ['["行，周六见"]', "分数我觉得都挺好"]
        with patch.object(experience, "_ask", side_effect=answers):
            rewritten, weights = experience.rewrite([("me", "行，周六见")], result,
                                                    provider="deepseek", model="m", key="dummy")
        self.assertEqual(rewritten, ["行，周六见"])
        self.assertEqual(weights, [])

if __name__ == "__main__":
    unittest.main()
