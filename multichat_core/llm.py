# -*- coding: utf-8 -*-
"""三种协议的 HTTP 拼装与响应解析，零第三方依赖（标准库 urllib）。

为什么不用各家 SDK：核心要能在没装 openai/anthropic/google-genai 的环境里跑
（打包体积、许可证、版本冲突都能省掉），也要能在纯标准库环境里做契约测试。
协议都是公开的 JSON 接口，手写一次比维护三套 SDK 更稳。

所有错误信息都经过 ``redact``，Key 不会出现在异常、日志或 UI 文案里。
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol as TypingProtocol

from .errors import ProviderError
from .providers import Protocol, ProviderConfig, redact

_HINTS = {
    400: "请求格式或参数不被服务接受",
    401: "请检查密钥",
    402: "请检查余额",
    403: "请检查账号访问权限",
    404: "接口地址或模型名不存在",
    429: "请求过多，请稍后再试",
}


class Transport(TypingProtocol):
    def post(self, url: str, headers: dict[str, str], body: dict[str, Any],
             timeout: float) -> tuple[int, dict[str, Any]]:
        """返回 (HTTP 状态码, 解析后的 JSON)。网络/超时错误抛 ProviderError。"""


class UrllibTransport:
    def post(self, url: str, headers: dict[str, str], body: dict[str, Any],
             timeout: float) -> tuple[int, dict[str, Any]]:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return int(response.status), _loads(response.read())
        except urllib.error.HTTPError as exc:
            return int(exc.code), _loads(exc.read())
        except (socket.timeout, TimeoutError):
            raise ProviderError("TIMEOUT", "模型服务超时，请检查网络或稍后重试") from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise ProviderError("TIMEOUT", "模型服务超时，请检查网络或稍后重试") from None
            raise ProviderError("NETWORK", "连不上模型服务，请检查网络与接口地址") from None
        except OSError:
            raise ProviderError("NETWORK", "连不上模型服务，请检查网络与接口地址") from None


def _loads(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return {"raw": raw.decode("utf-8", "replace")[:400]}
    return data if isinstance(data, dict) else {"raw": str(data)[:400]}


@dataclass(frozen=True)
class LLMResult:
    text: str
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""
    status: int = 200


def _join_parts(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks = []
        for item in value:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                chunks.append(item["text"])
        return "".join(chunks)
    return ""


def _url(config: ProviderConfig) -> str:
    base = config.base_url
    if config.protocol is Protocol.OPENAI:
        return f"{base}/chat/completions"
    if config.protocol is Protocol.ANTHROPIC:
        return f"{base}/v1/messages"
    model = urllib.parse.quote(config.model, safe="")
    return f"{base}/v1beta/models/{model}:generateContent"


def _headers(config: ProviderConfig, key: str) -> dict[str, str]:
    base = {"Content-Type": "application/json", "Accept": "application/json"}
    if config.protocol is Protocol.OPENAI:
        return {**base, "Authorization": f"Bearer {key}"}
    if config.protocol is Protocol.ANTHROPIC:
        return {**base, "x-api-key": key, "anthropic-version": "2023-06-01"}
    return {**base, "x-goog-api-key": key}


def _body(config: ProviderConfig, messages: list[dict[str, str]]) -> dict[str, Any]:
    if config.protocol is Protocol.OPENAI:
        return {"model": config.model, "messages": messages,
                "temperature": config.temperature, "max_tokens": config.max_tokens,
                **config.extra_body}
    if config.protocol is Protocol.ANTHROPIC:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        turns = [m for m in messages if m["role"] != "system"]
        body: dict[str, Any] = {"model": config.model, "max_tokens": config.max_tokens,
                                "temperature": config.temperature, "messages": turns}
        if system:
            body["system"] = system
        body.update(config.extra_body)
        return body
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    body = {
        "contents": [{"role": "user", "parts": [{"text": m["content"]}]} for m in turns],
        "generationConfig": {"temperature": config.temperature,
                             "maxOutputTokens": config.max_tokens},
        **config.extra_body,
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    return body


def _text_of(config: ProviderConfig, data: dict[str, Any]) -> str:
    if config.protocol is Protocol.OPENAI:
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(message, dict):
                return _join_parts(message.get("content"))
        return ""
    if config.protocol is Protocol.ANTHROPIC:
        blocks = data.get("content")
        if isinstance(blocks, list):
            return "".join(b["text"] for b in blocks
                           if isinstance(b, dict) and b.get("type") == "text"
                           and isinstance(b.get("text"), str))
        return ""
    candidates = data.get("candidates")
    if isinstance(candidates, list) and candidates:
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if isinstance(parts, list):
            return "".join(p["text"] for p in parts
                           if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _usage_of(config: ProviderConfig, data: dict[str, Any]) -> dict[str, int]:
    usage = data.get("usage") if config.protocol is not Protocol.GEMINI else data.get("usageMetadata")
    if not isinstance(usage, dict):
        return {}
    pairs = (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"),
             ("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
             ("promptTokenCount", "input_tokens"), ("candidatesTokenCount", "output_tokens"))
    out: dict[str, int] = {}
    for key, name in pairs:
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[name] = value
    return out


def _truncated(config: ProviderConfig, data: dict[str, Any]) -> bool:
    """输出是否撞到 max_tokens 上限；思考模型会把 reasoning 也计入 completion。"""
    if config.protocol is Protocol.OPENAI:
        choices = data.get("choices")
        return bool(isinstance(choices, list) and choices and isinstance(choices[0], dict)
                    and choices[0].get("finish_reason") == "length")
    if config.protocol is Protocol.ANTHROPIC:
        return data.get("stop_reason") == "max_tokens"
    candidates = data.get("candidates")
    return bool(isinstance(candidates, list) and candidates and isinstance(candidates[0], dict)
                and candidates[0].get("finishReason") == "MAX_TOKENS")


def complete(config: ProviderConfig, key: str, messages: list[dict[str, str]],
             transport: Transport | None = None) -> LLMResult:
    if not isinstance(config, ProviderConfig):
        raise ProviderError("INVALID_PROVIDER", "缺少模型配置")
    if not isinstance(key, str) or not key.strip():
        raise ProviderError("KEY_REQUIRED", "缺少模型密钥，请先在设置中填写")
    if not messages or not all(isinstance(m, dict) and m.get("role") and
                               isinstance(m.get("content"), str) for m in messages):
        raise ProviderError("INVALID_MESSAGES", "发给模型的对话结构不正确")
    client = transport or UrllibTransport()
    try:
        status, data = client.post(_url(config), _headers(config, key), _body(config, messages),
                                  float(config.timeout))
    except (socket.timeout, TimeoutError):
        raise ProviderError("TIMEOUT", "模型服务超时，请检查网络或稍后重试") from None
    except OSError:
        raise ProviderError("NETWORK", "连不上模型服务，请检查网络与接口地址") from None
    if status >= 400:
        hint = _HINTS.get(status, "请检查模型、接口地址与服务状态")
        snippet = redact(str(data.get("raw") or data.get("error") or "")[:300], key)
        raise ProviderError(f"HTTP_{status}", f"接口 HTTP {status}：{hint}")
    text = _text_of(config, data).strip()
    if _truncated(config, data):
        raise ProviderError("OUTPUT_TRUNCATED",
                            "模型输出达到长度上限被截断；请提高 max_tokens 或缩短上下文")
    if not text:
        raise ProviderError("EMPTY_OUTPUT", "模型没有返回内容，请重试或换模型")
    return LLMResult(text=text, usage=_usage_of(config, data),
                     model=config.model, status=status)
