# -*- coding: utf-8 -*-
"""列出某个来源当前可用的模型名。

只做一件事：按协议拼一个 GET 请求，把返回里的模型 id 抽出来排序。
走标准库 urllib，和 multichat_core/llm.py 一样不依赖各家 SDK——
设置页的「获取模型」按钮只在这一个地方联网，失败就把人话抛给界面。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

GEMINI_BASE = "https://generativelanguage.googleapis.com"

_HINTS = {
    400: "请求格式不被接受",
    401: "密钥被拒，请检查是否填对",
    403: "这个密钥没有访问权限",
    404: "接口地址不对，检查 Base URL",
    429: "请求过多，稍后再试",
}


class ListError(RuntimeError):
    """列模型失败；消息已经是能直接显示给用户的一句中文。"""


def _get(url: str, headers: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        hint = _HINTS.get(exc.code, "")
        raise ListError(f"HTTP {exc.code}：{hint or '模型列表读取失败'}") from None
    except urllib.error.URLError as exc:
        raise ListError(f"连不上模型服务：{exc.reason}") from None
    except TimeoutError:
        raise ListError("读取模型列表超时，检查网络或 Base URL") from None
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        raise ListError("模型列表不是合法 JSON，检查 Base URL 是否指向模型服务") from None
    if not isinstance(data, dict):
        raise ListError("模型列表格式不认识，检查 Base URL")
    return data


def _ids(rows, key: str) -> list[str]:
    out = []
    for row in rows if isinstance(rows, list) else []:
        value = row.get(key) if isinstance(row, dict) else None
        if isinstance(value, str) and value.strip():
            out.append(value.strip().removeprefix("models/"))
    return out


def list_models(protocol: str, base_url: str, api_key: str, timeout: float = 10) -> list[str]:
    """返回按名字排序的模型 id；空列表表示服务没有给出任何模型。"""
    if not (api_key or "").strip():
        raise ListError("先填密钥再获取模型列表")
    base = (base_url or "").strip().rstrip("/")
    if protocol == "gemini":
        base = base or GEMINI_BASE
        data = _get(f"{base}/v1beta/models?pageSize=200",
                    {"x-goog-api-key": api_key.strip()}, timeout)
        names = _ids(data.get("models"), "name")
    elif protocol == "anthropic":
        if not base:
            raise ListError("先填 Base URL")
        data = _get(f"{base}/v1/models?limit=100",
                    {"x-api-key": api_key.strip(), "anthropic-version": "2023-06-01"}, timeout)
        names = _ids(data.get("data"), "id")
    else:
        if not base:
            raise ListError("先填 Base URL")
        data = _get(f"{base}/models", {"Authorization": f"Bearer {api_key.strip()}"}, timeout)
        names = _ids(data.get("data"), "id")
    return sorted(set(names))
