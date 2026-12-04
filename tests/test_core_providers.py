# -*- coding: utf-8 -*-
"""供应商配置与密钥引用：纯数据，不读环境变量、不存明文。"""
import math
import unittest

from multichat_core.errors import CoreError
from multichat_core.providers import (KeyRef, KeySource, Protocol, ProviderConfig, ProviderSlots,
                                      finite_ratio, preset, redact, with_model)


class PresetTests(unittest.TestCase):
    def test_deepseek_default(self):
        config = preset("deepseek")
        self.assertIs(config.protocol, Protocol.OPENAI)
        self.assertEqual(config.base_url, "https://api.deepseek.com")
        self.assertEqual(config.model, "deepseek-flash")
        self.assertIs(config.key_ref.source, KeySource.MEMORY)

    def test_anthropic_and_gemini_protocols(self):
        self.assertIs(preset("anthropic", model="claude-x").protocol, Protocol.ANTHROPIC)
        self.assertIs(preset("gemini", model="gemini-x").protocol, Protocol.GEMINI)

    def test_custom_requires_base_and_model(self):
        with self.assertRaises(CoreError) as ctx:
            preset("custom_openai", model="m")
        self.assertEqual(ctx.exception.code, "INVALID_PROVIDER")
        with self.assertRaises(CoreError) as ctx:
            preset("custom_anthropic", base_url="https://x")
        self.assertEqual(ctx.exception.code, "MODEL_REQUIRED")
        config = preset("custom_anthropic", base_url="https://x", model="m")
        self.assertIs(config.protocol, Protocol.ANTHROPIC)

    def test_unknown_preset(self):
        with self.assertRaises(CoreError) as ctx:
            preset("nope")
        self.assertEqual(ctx.exception.code, "UNKNOWN_PRESET")

    def test_openai_preset_needs_model(self):
        with self.assertRaises(CoreError) as ctx:
            preset("openai")
        self.assertEqual(ctx.exception.code, "MODEL_REQUIRED")


class ConfigTests(unittest.TestCase):
    def _key(self, name="provider:test"):
        return KeyRef(KeySource.MEMORY, name)

    def test_base_url_normalized(self):
        config = ProviderConfig(Protocol.OPENAI, "https://api.test/", "m", self._key())
        self.assertEqual(config.base_url, "https://api.test")

    def test_rejects_non_http_and_bad_timeout(self):
        for overrides in ({"base_url": "file:///etc/passwd"}, {"timeout": 0},
                          {"temperature": 9}, {"max_tokens": 0}):
            with self.subTest(overrides=overrides):
                args = {"protocol": Protocol.OPENAI, "base_url": "https://api.test",
                        "model": "m", "key_ref": self._key()}
                args.update(overrides)
                with self.assertRaises(CoreError):
                    ProviderConfig(**args)

    def test_requires_key_ref_not_plaintext(self):
        with self.assertRaises(CoreError):
            ProviderConfig(Protocol.OPENAI, "https://api.test", "m", "sk-plain")

    def test_key_ref_name_charset(self):
        with self.assertRaises(CoreError) as ctx:
            KeyRef(KeySource.ENV, "bad key!")
        self.assertEqual(ctx.exception.code, "INVALID_KEY_REF")

    def test_with_model_is_pure_copy(self):
        config = preset("deepseek")
        other = with_model(config, "deepseek-pro")
        self.assertEqual(other.model, "deepseek-pro")
        self.assertEqual(config.model, "deepseek-flash")
        self.assertIsNot(config, other)

    def test_slots(self):
        slots = ProviderSlots(reply=preset("deepseek"))
        self.assertIsNone(slots.judge)
        with self.assertRaises(CoreError):
            ProviderSlots(reply=None)

    def test_redact(self):
        self.assertEqual(redact("sk-1234567890 failed", "sk-1234567890"), "*** failed")
        self.assertEqual(redact("abc", "abc"), "abc")

    def test_finite_ratio(self):
        self.assertEqual(finite_ratio(0.5), 0.5)
        for value in (None, True, "0.5", math.nan, -1, 2):
            with self.subTest(value=value):
                self.assertIsNone(finite_ratio(value))


if __name__ == "__main__":
    unittest.main()
