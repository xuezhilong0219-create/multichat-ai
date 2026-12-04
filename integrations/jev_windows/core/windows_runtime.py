# -*- coding: utf-8 -*-
"""把 Windows 设置/密钥接到统一核心；main.py 只在这里开关，不直接碰核心。

- 分析只有一条路径：统一核心，没有第二套旧引擎；
- 上传要显式同意：`consent_upload` 为真才做，否则直接拒绝并说清原因；
- 记忆默认关闭：`multichat_memory` 打开且用户在记忆库里授过权才读写，绝不静默授权；
- 策略统一由 OpenAI 兼容的开源权重模型判断，和起草共用网关；不再有第二套闭源服务。
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

_FROZEN = bool(getattr(sys, "frozen", False))
_REPO = Path(getattr(sys, "_MEIPASS", "")) if _FROZEN else Path(__file__).resolve().parents[3]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from app import settings  # noqa: E402  （需要先补好 sys.path）
from core.multichat_bridge import BridgeOptions, analyze as bridge_analyze  # noqa: E402
from multichat_core.errors import CoreError, PipelineError  # noqa: E402
from multichat_core.identity import contact_id as _contact_id  # noqa: E402
from multichat_core.memory import MemoryStore  # noqa: E402

DATA_DIR = (Path(sys.executable).parent if _FROZEN else Path(__file__).resolve().parents[1]) / "data"
MEMORY_DB = DATA_DIR / "memory.db"


def memory_enabled() -> bool:
    try:
        return bool(settings.multichat_memory())
    except Exception:
        return False


def _memory_store() -> MemoryStore | None:
    """开关开着才建库；库里没有授权就返回 None，**不替用户授权**。

    授权只发生在用户点「开启长期记忆」那一下（见 grant_memory），
    这样「开关开着但库没授权」只可能是上次撤销过，界面会提示重新授权。
    """
    if not memory_enabled():
        return None
    try:
        store = MemoryStore(MEMORY_DB)
    except CoreError:
        return None
    if not store.consent().granted:
        store.close()
        return None
    return store


def grant_memory() -> bool:
    """用户在界面上打开长期记忆时调用：这才是那次显式同意。"""
    try:
        store = MemoryStore(MEMORY_DB)
    except CoreError:
        return False
    try:
        state = store.consent()
        if not state.granted:
            store.grant(policy_version="windows-1")
        elif state.paused:
            store.resume()
        return True
    except CoreError:
        return False
    finally:
        store.close()


def revoke_memory() -> bool:
    """撤销授权：库里不再接受读写，已存内容要另外删（revoke 不删数据）。"""
    try:
        store = MemoryStore(MEMORY_DB)
    except CoreError:
        return False
    try:
        store.revoke()
        return True
    except CoreError:
        return False
    finally:
        store.close()


def memory_state() -> dict:
    """给设置页显示用：有没有授权、是不是暂停、加密方式。"""
    try:
        store = MemoryStore(MEMORY_DB)
    except CoreError as exc:
        return {"available": False, "message": str(exc)}
    try:
        state = store.consent()
        return {"available": True, "granted": state.granted, "paused": state.paused,
                "policy_version": state.policy_version, "protection": store.describe_security()}
    except CoreError as exc:
        return {"available": False, "message": str(exc)}
    finally:
        store.close()


def export_memories() -> dict:
    """导出全部记忆（含授权状态与加密方式），给用户自己保存或迁移。"""
    store = _memory_store()
    if store is None:
        raise PipelineError("MEMORY_DISABLED", "长期记忆没开或还没授权，没有可导出的内容")
    try:
        return store.export()
    finally:
        store.close()


def clear_all_memories() -> int:
    """删掉全部记忆，不只当前会话。授权状态不变。"""
    store = _memory_store()
    if store is None:
        return 0
    try:
        return store.clear(None)
    finally:
        store.close()


def build_options(title: str = "") -> BridgeOptions:
    profile = {}
    try:
        profile = settings.profile_of(title)
    except Exception:
        profile = {}
    token = secrets.token_urlsafe(18) if settings.consent() else ""
    if not token:
        raise PipelineError("CONSENT_REQUIRED", "还没同意上传对话：请在设置页打开「同意把对话发给我配置的模型」再分析")
    store = _memory_store()
    try:
        return BridgeOptions(
            provider=settings.draft_provider(),
            model=settings.draft_model(),
            base_url=settings.draft_base_url(),
            llm_key=settings.llm_key(),
            strategy_engine="deepseek",
            strategy_model=settings.strategy_model(),
            strategy_key=settings.strategy_key(),
            strategy_base_url=(settings.draft_base_url()
                               if settings.draft_provider() in ("custom_openai", "custom_anthropic")
                               else ""),
            consent_token=token,
            context=settings.context(),
            style=settings.style(),
            relationship_stage=profile.get("stage", "未填写"),
            relationship_goal=profile.get("goal", "自然接话"),
            background=profile.get("background", ""),
            platform=settings.target_app(),
            thinking=settings.thinking(),
            timeout=settings.request_timeout(),
            reply_count=settings.reply_count(),
            reply_chars=settings.reply_chars(),
            memory_store=store,
            knowledge_root=_REPO,
        )
    except Exception:
        if store is not None:
            store.close()
        raise


def contact_id(title: str, platform: str | None = None) -> str:
    """当前会话在记忆库里的联系人 id。

    算法只写在 multichat_core/identity.py 一处；桥接那边算的是同一个字符串，
    否则写进去的记忆永远读不回来。
    """
    platform = platform or settings.target_app() or "wechat"
    return _contact_id(platform, title or "")


def memories(title: str, platform: str | None = None, limit: int = 50):
    """当前会话已存的记忆；开关关着或读不出来就当没有，不让设置页因此报错。"""
    store = _memory_store()
    if store is None:
        return ()
    try:
        return store.list(contact_id(title, platform), limit=limit)
    except CoreError:
        return ()
    finally:
        store.close()


def remember(title: str, text: str, *, platform: str | None = None, source_type="user_explicit"):
    """用户主动点「记住这件事」才写；开关关着直接拒绝，不做任何隐式记录。"""
    store = _memory_store()
    if store is None:
        raise PipelineError("MEMORY_DISABLED", "长期记忆没开：先在上方打开「长期记忆」开关再记住这件事")
    try:
        return store.remember(contact_id(title, platform), text, source_type=source_type)
    finally:
        store.close()


def forget(memory_id: int) -> bool:
    store = _memory_store()
    if store is None:
        return False
    try:
        return store.forget(int(memory_id))
    finally:
        store.close()


def clear_memories(title: str, platform: str | None = None) -> int:
    store = _memory_store()
    if store is None:
        return 0
    try:
        return store.clear(contact_id(title, platform))
    finally:
        store.close()


def analyze(messages, title, relationship, *, revision=0, progress=None):
    store = None
    try:
        options = build_options(title)
        store = options.memory_store
        return bridge_analyze(messages, title, relationship, options,
                              revision=revision, progress=progress)
    finally:
        if store is not None:
            store.close()
