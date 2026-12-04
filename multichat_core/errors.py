# -*- coding: utf-8 -*-
"""核心统一错误：稳定 code + 面向用户的中文文案。

错误码给调用方分支用，文案给 UI 直接展示；不要把 key、URL 查询参数或模型原文
拼进 message——这些可能被日志采集。
"""
from __future__ import annotations


class CoreError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class ProviderError(CoreError):
    """模型服务层错误：HTTP 状态、网络、超时、响应结构。"""


class PipelineError(CoreError):
    """流水线错误：授权、策略、输出校验等。"""
