# -*- coding: utf-8 -*-
"""模型供应商配置：协议、地址、模型、任务槽、密钥引用。

设计要点：
- **核心不读环境变量、不碰明文密钥**。调用方传 ``KeyRef``，由 ``key_lookup``
  在调用方解析（Windows 客户端从 HKCU\\Environment 读，核心只拿到字符串）。
- 协议只有三种：OpenAI 兼容、Anthropic Messages、Gemini generateContent。
  具体 HTTP 拼装在 ``llm.py``，这里保持"纯数据"。
- 回复与判断两个任务槽互相独立，允许不同服务商。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from .errors import CoreError


class Protocol(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"


class KeySource(str, Enum):
    ENV = "env"
    DPAPI = "dpapi"
    KEYCHAIN = "keychain"
    KEYSTORE = "keystore"
    FILE = "file"
    MEMORY = "memory"


_KEY_NAME = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


@dataclass(frozen=True)
class KeyRef:
    source: KeySource
    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, KeySource):
            raise CoreError("INVALID_KEY_REF", "密钥来源不受支持")
        if not isinstance(self.name, str) or not _KEY_NAME.match(self.name):
            raise CoreError("INVALID_KEY_REF", "密钥引用名只允许字母数字与 _ . : / -")

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source.value, "name": self.name}


@dataclass(frozen=True)
class ProviderConfig:
    protocol: Protocol
    base_url: str
    model: str
    key_ref: KeyRef
    timeout: float = 30.0
    temperature: float = 1.2
    max_tokens: int = 400
    extra_body: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.protocol, Protocol):
            raise CoreError("INVALID_PROVIDER", "协议不受支持")
        if not isinstance(self.key_ref, KeyRef):
            raise CoreError("INVALID_PROVIDER", "必须提供 KeyRef，核心不接受明文密钥")
        base = (self.base_url or "").strip().rstrip("/")
        if not base.startswith(("https://", "http://")):
            raise CoreError("INVALID_PROVIDER", "Base URL 必须是 http(s) 地址")
        if not isinstance(self.model, str) or not self.model.strip() or len(self.model) > 160:
            raise CoreError("INVALID_PROVIDER", "模型名必须填写且不超过 160 字符")
        if not isinstance(self.timeout, (int, float)) or isinstance(self.timeout, bool) \
                or not 1 <= float(self.timeout) <= 300:
            raise CoreError("INVALID_PROVIDER", "timeout 必须在 1~300 秒")
        if not isinstance(self.temperature, (int, float)) or isinstance(self.temperature, bool) \
                or not 0 <= float(self.temperature) <= 2:
            raise CoreError("INVALID_PROVIDER", "temperature 必须在 0~2")
        if isinstance(self.max_tokens, bool) or not isinstance(self.max_tokens, int) \
                or not 1 <= self.max_tokens <= 32_000:
            raise CoreError("INVALID_PROVIDER", "max_tokens 必须在 1~32000")
        if not isinstance(self.extra_body, dict):
            raise CoreError("INVALID_PROVIDER", "extra_body 必须是对象")
        object.__setattr__(self, "base_url", base)
        object.__setattr__(self, "model", self.model.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": self.protocol.value, "base_url": self.base_url,
            "model": self.model, "key_ref": self.key_ref.to_dict(),
            "timeout": self.timeout, "temperature": self.temperature,
            "max_tokens": self.max_tokens, "extra_body": self.extra_body,
        }


@dataclass(frozen=True)
class ProviderSlots:
    reply: ProviderConfig
    judge: ProviderConfig | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.reply, ProviderConfig):
            raise CoreError("INVALID_PROVIDER", "必须配置回复模型")
        for name in ("judge",):
            value = getattr(self, name)
            if value is not None and not isinstance(value, ProviderConfig):
                raise CoreError("INVALID_PROVIDER", f"{name} 槽必须是 ProviderConfig 或 None")


# 预置来源：只给协议、地址与默认模型；Key 一律由端上填。
_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {"protocol": "openai", "base_url": "https://api.deepseek.com",
                 "model": "deepseek-flash"},
    "openrouter": {"protocol": "openai", "base_url": "https://openrouter.ai/api/v1",
                   "model": "deepseek/deepseek-v4.1-flash"},
    "openai": {"protocol": "openai", "base_url": "https://api.openai.com/v1", "model": ""},
    "moonshot": {"protocol": "openai", "base_url": "https://api.moonshot.cn/v1", "model": ""},
    "zhipu": {"protocol": "openai", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": ""},
    "dashscope": {"protocol": "openai",
                  "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": ""},
    "siliconflow": {"protocol": "openai", "base_url": "https://api.siliconflow.cn/v1", "model": ""},
    "anthropic": {"protocol": "anthropic", "base_url": "https://api.anthropic.com", "model": ""},
    "gemini": {"protocol": "gemini",
               "base_url": "https://generativelanguage.googleapis.com", "model": ""},
}

CUSTOM_PRESETS = ("custom_openai", "custom_anthropic")


def preset(name: str, *, model: str | None = None, key_ref: KeyRef | None = None,
           base_url: str | None = None, **overrides: Any) -> ProviderConfig:
    """按名字生成配置；自定义来源必须显式给 base_url 与 model。"""
    if name in CUSTOM_PRESETS:
        protocol = Protocol.ANTHROPIC if name.endswith("anthropic") else Protocol.OPENAI
        base, default_model = base_url or "", model or ""
    elif name in _PRESETS:
        row = _PRESETS[name]
        protocol = Protocol(row["protocol"])
        base, default_model = row["base_url"], model if model is not None else row["model"]
    else:
        raise CoreError("UNKNOWN_PRESET", f"未知的模型来源: {name}")
    if not base:
        raise CoreError("INVALID_PROVIDER", "自定义来源必须填写 Base URL")
    if not default_model:
        raise CoreError("MODEL_REQUIRED", "该来源需要显式填写模型名")
    if key_ref is None:
        key_ref = KeyRef(KeySource.MEMORY, f"provider:{name}")
    kwargs: dict[str, Any] = {"protocol": protocol, "base_url": base,
                              "model": default_model, "key_ref": key_ref}
    kwargs.update(overrides)
    return ProviderConfig(**kwargs)


def with_model(config: ProviderConfig, model: str) -> ProviderConfig:
    return replace(config, model=model)


def redact(text: str, secret: str) -> str:
    """日志/错误里把密钥抠掉；短于 8 位的不做替换，避免误伤正常文本。"""
    if not secret or len(secret) < 8:
        return text
    return text.replace(secret, "***")


def finite_ratio(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or not 0 <= value <= 1:
        return None
    return value
