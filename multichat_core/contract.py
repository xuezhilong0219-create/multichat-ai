# -*- coding: utf-8 -*-
"""契约读写：schema 的 Python 侧执行器 + golden 样本加载。

别的实现不解析 Python，它们读 ``contracts/golden`` 里的样本：同一份输入必须
反序列化成同一组字段、同一份错误码。核心改字段时，golden 必须一起更新，否则
契约测试立刻失败——这是有意的硬约束。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .models import (
    AnalysisRequest, AnalysisResult, CapabilitySet, ConsentState, ContactProfile,
    ContractError, ConversationSnapshot, dumps,
)

KINDS: dict[str, type] = {
    "conversation_snapshot": ConversationSnapshot,
    "analysis_request": AnalysisRequest,
    "analysis_result": AnalysisResult,
    "contact_profile": ContactProfile,
    "consent_state": ConsentState,
    "capability_set": CapabilitySet,
}

GOLDEN_DIR = Path(__file__).resolve().parent.parent / "contracts" / "golden"


def build(kind: str, payload: dict[str, Any]) -> Any:
    if kind not in KINDS:
        raise ContractError("UNKNOWN_KIND", f"未知契约类型: {kind}")
    model = KINDS[kind].from_dict(payload)
    return model


def validate(kind: str, payload: dict[str, Any]) -> Any:
    """构造并执行语义校验（分析请求会额外跑 validate_for_analysis）。"""
    model = build(kind, payload)
    if isinstance(model, AnalysisRequest):
        model.validate()
    return model


def load_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "kind" not in data or "payload" not in data:
        raise ContractError("INVALID_FIXTURE", f"{path.name} 缺少 kind/payload")
    return data


def check_fixture(data: dict[str, Any]) -> None:
    expected = data.get("expected_error")
    try:
        validate(str(data["kind"]), data["payload"])
    except ContractError as exc:
        if expected and exc.code == expected:
            return
        raise
    if expected:
        raise ContractError("FIXTURE_NOT_REJECTED",
                            f"样本应报 {expected}，实际通过了校验")


def iter_golden(root: Path = GOLDEN_DIR):
    for path in sorted(root.glob("*/*.json")):
        yield path, load_file(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 contracts/golden 全部样本")
    parser.add_argument("--root", default=str(GOLDEN_DIR))
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.exists():
        print(f"golden dir not found: {root}")
        return 1
    failures = 0
    total = 0
    for path, data in iter_golden(root):
        total += 1
        try:
            check_fixture(data)
        except ContractError as exc:
            failures += 1
            print(f"[FAIL] {path.name}: {exc.code} {exc.message}")
        except (ValueError, KeyError, TypeError) as exc:
            failures += 1
            print(f"[FAIL] {path.name}: {exc}")
    print(f"contracts: {total - failures}/{total} fixtures passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
