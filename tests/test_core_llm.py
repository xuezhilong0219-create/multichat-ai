# -*- coding: utf-8 -*-
"""三种协议的请求拼装与响应解析。Key 只进请求头，不进错误文案。"""
import json
import unittest

from multichat_core.errors import ProviderError
from multichat_core.llm import complete
from multichat_core.providers import KeyRef, KeySource, preset

KEY = "sk-test-1234567890abcdef"
KEY_REF = KeyRef(KeySource.MEMORY, "provider:test")


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": headers, "body": body, "timeout": timeout})
        if not self.responses:
            raise AssertionError("unexpected call")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def openai_ok(text, usage=None):
    return 200, {"choices": [{"message": {"content": text}}],
                 "usage": usage or {"prompt_tokens": 12, "completion_tokens": 34}}


def advice_json(**overrides):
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


class OpenAITests(unittest.TestCase):
    def test_request_shape_and_parse(self):
        transport = FakeTransport([openai_ok(advice_json())])
        config = preset("deepseek", key_ref=KEY_REF)
        result = complete(config, KEY, [{"role": "user", "content": "hi"}], transport)
        self.assertEqual(transport.calls[0]["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(transport.calls[0]["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(transport.calls[0]["body"]["model"], "deepseek-flash")
        self.assertEqual(result.usage, {"input_tokens": 12, "output_tokens": 34})
        self.assertIn("早点睡", result.text)

    def test_content_parts_list(self):
        payload = {"choices": [{"message": {"content": [{"type": "text", "text": "a"},
                                                         {"type": "text", "text": "b"}]}}]}
        transport = FakeTransport([(200, payload)])
        result = complete(preset("deepseek", key_ref=KEY_REF), KEY, [{"role": "user", "content": "x"}], transport)
        self.assertEqual(result.text, "ab")


class AnthropicTests(unittest.TestCase):
    def test_system_is_hoisted_and_key_header(self):
        payload = {"content": [{"type": "text", "text": "ok"}],
                   "usage": {"input_tokens": 5, "output_tokens": 6}}
        transport = FakeTransport([(200, payload)])
        config = preset("anthropic", model="claude-x", key_ref=KEY_REF)
        result = complete(config, KEY, [{"role": "system", "content": "sys"},
                                       {"role": "user", "content": "u"}], transport)
        body = transport.calls[0]["body"]
        self.assertEqual(body["system"], "sys")
        self.assertEqual(body["messages"], [{"role": "user", "content": "u"}])
        self.assertEqual(transport.calls[0]["headers"]["x-api-key"], KEY)
        self.assertEqual(result.text, "ok")
        self.assertEqual(result.usage, {"input_tokens": 5, "output_tokens": 6})


class GeminiTests(unittest.TestCase):
    def test_url_model_quote_and_system_instruction(self):
        payload = {"candidates": [{"content": {"parts": [{"text": "g1"}, {"text": "g2"}]}}],
                   "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4}}
        transport = FakeTransport([(200, payload)])
        config = preset("gemini", model="gemini-2.5", key_ref=KEY_REF)
        result = complete(config, KEY, [{"role": "system", "content": "s"},
                                       {"role": "user", "content": "u"}], transport)
        self.assertTrue(transport.calls[0]["url"].endswith("/v1beta/models/gemini-2.5:generateContent"))
        body = transport.calls[0]["body"]
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "s"}]})
        self.assertEqual(body["contents"][0]["parts"][0]["text"], "u")
        self.assertEqual(transport.calls[0]["headers"]["x-goog-api-key"], KEY)
        self.assertEqual(result.text, "g1g2")
        self.assertEqual(result.usage, {"input_tokens": 3, "output_tokens": 4})


class ErrorTests(unittest.TestCase):
    def test_http_error_does_not_leak_key(self):
        transport = FakeTransport([(401, {"error": f"invalid key {KEY}"})])
        config = preset("deepseek", key_ref=KEY_REF)
        with self.assertRaises(ProviderError) as ctx:
            complete(config, KEY, [{"role": "user", "content": "x"}], transport)
        self.assertEqual(ctx.exception.code, "HTTP_401")
        self.assertNotIn(KEY, ctx.exception.message)
        self.assertIn("请检查密钥", ctx.exception.message)

    def test_timeout_and_network(self):
        config = preset("deepseek", key_ref=KEY_REF)
        for exc, code in ((TimeoutError(), "TIMEOUT"), (OSError("boom"), "NETWORK")):
            with self.subTest(code=code):
                transport = FakeTransport([exc])
                with self.assertRaises(ProviderError) as ctx:
                    complete(config, KEY, [{"role": "user", "content": "x"}], transport)
                self.assertEqual(ctx.exception.code, code)

    def test_empty_output(self):
        transport = FakeTransport([(200, {"choices": [{"message": {"content": "  "}}]})])
        with self.assertRaises(ProviderError) as ctx:
            complete(preset("deepseek", key_ref=KEY_REF), KEY, [{"role": "user", "content": "x"}], transport)
        self.assertEqual(ctx.exception.code, "EMPTY_OUTPUT")

    def test_truncated_output_is_not_plain_empty(self):
        transport = FakeTransport([(200, {"choices": [{"finish_reason": "length",
                                                      "message": {"content": '{"strategy":"承"'}}]})])
        with self.assertRaises(ProviderError) as ctx:
            complete(preset("deepseek", key_ref=KEY_REF), KEY,
                     [{"role": "user", "content": "x"}], transport)
        self.assertEqual(ctx.exception.code, "OUTPUT_TRUNCATED")

    def test_missing_key_and_bad_messages(self):
        with self.assertRaises(ProviderError) as ctx:
            complete(preset("deepseek", key_ref=KEY_REF), "", [{"role": "user", "content": "x"}])
        self.assertEqual(ctx.exception.code, "KEY_REQUIRED")
        with self.assertRaises(ProviderError) as ctx:
            complete(preset("deepseek", key_ref=KEY_REF), KEY, [{"role": "user"}])
        self.assertEqual(ctx.exception.code, "INVALID_MESSAGES")


if __name__ == "__main__":
    unittest.main()
