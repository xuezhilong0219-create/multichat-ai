# -*- coding: utf-8 -*-
"""设置持久化。key 硬约束（docs/KICKOFF.md #6）：只进环境变量，绝不落文件；其余设置落 config.json。

key 的持久化走 Windows 用户环境变量（注册表 HKCU\\Environment，跟 setx 写的是同一个地方）。
全程只有两把本项目专用环境变量：GOUTOU_LLM_API_KEY、GOUTOU_DEEPSEEK_STRATEGY_KEY。
读的时候先看进程环境，没有就直接读注册表——IDE 启动时把环境快照拿走了，
之后再 Run 继承的还是旧环境，只靠 os.environ 会「保存了下次打开还是没有」。
"""
from __future__ import annotations

import ctypes
import os
import sys  # 只为下面这一处：打包后 __file__ 指向临时解包目录，config.json 得放在 exe 旁边才存得住

from core.providers import CUSTOM, DRAFT_PROVIDERS, LLM_ENV, DEEPSEEK_STRATEGY_ENV
from app import configio, hotkey, profiles

_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CONFIG = os.path.join(_ROOT, "config.json")
_DEFAULT_RELATIONSHIP = "romantic partners"
_DEFAULT_CONTEXT = 10
_DEFAULT_DRAFT = "deepseek"
# 已经删掉的功能留下的配置键：启动时清掉，免得用户在 config.json 里看到
# 一堆程序根本不读的字段，还以为能调。
_LEGACY_CONFIG_KEYS = ("jev_provider", "jev_model", "jev_enabled", "strategy_provider",
                      "multichat_core", "reply_target",
                      "ocr_provider", "ocr_model", "check_update")
_LEGACY_ENV = "GOUTOU_JEV_API_KEY"
STAGES = ("未填写", "初识", "了解中", "暧昧", "约会中", "伴侣", "关系结束")
GOALS = ("自然接话", "主动邀约", "澄清关系", "修复冲突", "减少投入", "结束联系")


def _read(name: str, default=None):
    """读 config.json 里的一个字段；每次都重新读文件，改设置不用重启进程。

    走 configio.read_json：文件被外部改坏时回默认值而不是抛异常，
    启动时 repair_config() 会先把坏文件备份成 .broken-时间戳，用户还有得救。
    """
    value = configio.read_json(_CONFIG).get(name)
    return default if value is None else value


def repair_config() -> str:
    """启动时调用一次：config.json 解析不了就备份成 .broken-时间戳，返回备份路径（正常返回空串）。

    旧行为是读到坏文件就当空配置，用户一保存就把坏内容覆盖掉，设置在无声中被清空。
    """
    return configio.backup_broken(_CONFIG)

def relationship() -> str:
    return str(_read("relationship") or _DEFAULT_RELATIONSHIP)

def target_app() -> str:
    """盯哪个聊天应用：wechat（默认，行为与以前完全一致）、qq（QQNT 主面板内嵌形态）或 tt（TT语音 PC）。
    白名单之外的值一律回默认，改坏了 config.json 也不会把采集指到奇怪的东西上。"""
    value = _read("target_app", profiles.WECHAT)
    return value if value in profiles.TARGET_APPS else profiles.WECHAT

def context() -> int:
    """参考上下文条数：起草和判断各看最近多少条消息。3~30，缺失/脏数据一律退默认值。"""
    try:
        n = int(_read("context", _DEFAULT_CONTEXT))
    except (TypeError, ValueError):
        return _DEFAULT_CONTEXT
    return max(3, min(30, n))

def reply_count() -> int:
    """一轮出几条候选：1~3，默认 3。真实聊天里多数人只挑一句，给得多反而费时间。"""
    try:
        n = int(_read("reply_count", 3))
    except (TypeError, ValueError):
        return 3
    return max(1, min(3, n))


def reply_chars() -> int:
    """单句候选的字数上限：20~100，默认 100（与统一核心的硬上限一致）。"""
    try:
        n = int(_read("reply_chars", 100))
    except (TypeError, ValueError):
        return 100
    return max(20, min(100, n))


def style() -> str:
    """用户自己描述的说话风格（可选，自由文本），只喂给起草模型。默认空 = 只照着最近的消息模仿。"""
    return str(_read("style") or "")

def profile_of(title: str) -> dict:
    """Opt-in per-conversation context; never stores a transcript."""
    data = _read("app_profiles", {})
    scoped = data.get(target_app(), {}) if isinstance(data, dict) else {}
    row = scoped.get(title) if isinstance(scoped, dict) else None
    if row is None and target_app() == profiles.WECHAT:
        legacy = _read("profiles", {})
        row = legacy.get(title, {}) if isinstance(legacy, dict) else {}
    if not isinstance(row, dict):
        row = {}
    return {"stage": row.get("stage", "未填写"), "goal": row.get("goal", "自然接话"),
            "background": row.get("background", "")}

def save_profile(title: str, stage: str, goal: str, background: str) -> None:
    if not title or len(title) > 200 or stage not in STAGES or goal not in GOALS or len(background) > 200:
        raise ValueError("请确认会话、阶段和目标；补充背景最多 200 字")
    data = configio.read_json(_CONFIG)
    app_profiles = data.get("app_profiles", {})
    if not isinstance(app_profiles, dict):
        app_profiles = {}
    scoped = app_profiles.get(target_app(), {})
    if not isinstance(scoped, dict):
        scoped = {}
    scoped[title] = {"stage": stage, "goal": goal, "background": background}
    app_profiles[target_app()] = scoped
    data["app_profiles"] = app_profiles
    configio.atomic_write_json(_CONFIG, data)

def profile_context(title: str) -> str:
    row = profile_of(title)
    extra = f"关系阶段：{row['stage']}；本轮目标：{row['goal']}"
    if row["background"]:
        extra += f"；补充背景：{row['background']}"
    return relationship() + "；" + extra

def strategy_model() -> str:
    """独立策略与候选排序共用这一只 OpenAI 兼容的开源模型；没单独填就跟随回复模型。"""
    return str(_read("strategy_model") or draft_model() or "deepseek-flash")

def strategy_key() -> str:
    """策略 Key；没单独填时复用同一网关的起草 Key，避免同一个 Key 填两遍。"""
    return own_strategy_key() or (
        llm_key() if draft_provider() in ("deepseek", "custom_openai", "custom_anthropic") else "")

def own_strategy_key() -> str:
    """只看策略专用槽，不把“复用回复 Key”算成已单独保存；UI 用它决定占位文案。"""
    return _get_key(DEEPSEEK_STRATEGY_ENV)

def has_strategy_key() -> bool:
    return bool(strategy_key())

def strategy_base_url() -> str:
    """自定义 OpenAI/Anthropic 兼容来源时，策略和起草共用同一个网关地址。"""
    if draft_provider() in ("custom_openai", "custom_anthropic"):
        return draft_base_url()
    return ""

def draft_provider() -> str:
    """起草走哪家（见 core/providers.DRAFT_PROVIDERS）。老配置里的 openrouter/deepseek 照样认。"""
    v = _read("draft_provider")
    return v if v in DRAFT_PROVIDERS else _DEFAULT_DRAFT

def draft_provider_name() -> str:
    return DRAFT_PROVIDERS[draft_provider()].name

def draft_model() -> str:
    """起草模型 id；空 = 用该来源的默认模型（有的来源没有默认，那就得自己选）。"""
    return str(_read("draft_model") or "") or DRAFT_PROVIDERS[draft_provider()].default

def draft_base_url() -> str:
    """自定义来源的 Base URL；其余来源用表里的，这里返回空。"""
    return str(_read("draft_base_url") or "") if draft_provider() in CUSTOM else ""

def auto_analyze() -> bool:
    return bool(_read("auto_analyze", False))


def fill_replace() -> bool:
    """填入时候选中已有草稿再粘贴；默认关 = 追加，避免误删用户手打的内容。"""
    return bool(_read("fill_replace", False))


def consent() -> bool:
    """是否同意把当前会话原文发给你自己配置的模型服务；未同意时不做任何分析。

    默认关。老配置里的 "core_consent" 是同一个意思（当时那个开关的文案就写着「开启即表示同意」），
    直接认，不让升级的人莫名其妙被拦一次。
    """
    value = _read("consent_upload")
    if value is None:
        return bool(_read("core_consent", False))
    return bool(value)


def multichat_memory() -> bool:
    """是否启用长期记忆（默认关；打开这个开关就是授权在本机建加密记忆库）。"""
    return bool(_read("multichat_memory", False))


def fill_offsets() -> dict:
    """每个应用校准过的填入偏移 {app: [side, drop]}；脏数据一律当没校准过。"""
    row = _read("fill_offsets", {})
    if not isinstance(row, dict):
        return {}
    out = {}
    for app in profiles.TARGET_APPS:
        value = profiles.clamp_offset(row.get(app))
        if value:
            out[app] = [value[0], value[1]]
    return out

def fill_offset(app: str):
    """某个应用校准过的 (side, drop)；没校准返回 None，让 profiles 用标定默认值。"""
    return profiles.clamp_offset(fill_offsets().get(app))

def save_fill_offset(app: str, side: int, drop: int) -> None:
    """记下用户点出来的输入框位置。只影响点击落点，粘贴后仍会截图核对。"""
    if app not in profiles.TARGET_APPS:
        raise ValueError("未知的目标应用")
    offset = profiles.clamp_offset((side, drop))
    if offset is None:
        raise ValueError("校准值超出范围：请把鼠标放在输入框的文字区再点校准")
    row = fill_offsets()
    row[app] = [offset[0], offset[1]]
    configio.merge(_CONFIG, {"fill_offsets": row})

def clear_fill_offset(app: str) -> None:
    """忘掉校准值，回到标定默认。"""
    row = fill_offsets()
    row.pop(app, None)
    configio.merge(_CONFIG, {"fill_offsets": row})

def request_timeout() -> float:
    """单次模型调用超时：聚合网关生成完整 JSON 常超过 30 秒，默认 90，允许 30~180。"""
    try:
        value = float(_read("request_timeout", 90))
    except (TypeError, ValueError):
        return 90.0
    return max(30.0, min(180.0, value))

def thinking() -> bool:
    """起草时是否开思考模式：慢且贵，默认关。DeepSeek/OpenRouter/Anthropic/Gemini
    官方和自定义 OpenAI 兼容网关都走各自的关闭字段；策略判断不受这个开关影响。"""
    return bool(_read("thinking", False))

def debug_view() -> bool:
    """调试视图：另开一个窗口实时画识别框。默认关，开了子进程才往队列里送帧。"""
    return bool(_read("debug_view", False))

def hotkey_spec() -> str:
    """呼出/收起的全局热键。存的是用户原样输入的写法，读出来先规范化；不合法退回默认。"""
    raw = str(_read("hotkey") or "")
    if not raw:
        return hotkey.DEFAULT
    try:
        return hotkey.normalize(raw)
    except ValueError:
        return hotkey.DEFAULT

def hotkey_enabled() -> bool:
    """默认开；用户明确关掉才不开（关掉后连注册都不做，不占用系统热键槽）。"""
    return bool(_read("hotkey_enabled", True))

def notify_ready() -> bool:
    """候选生成完、界面又不在眼前时，要不要用托盘气泡提示一声。默认开。

    只提示「有几条候选」和「点哪里看」，不把候选原文放进系统通知：
    通知会进 Windows 通知中心、可能同步到手机，等于把聊天内容带出了这台机器。
    """
    return bool(_read("notify_ready", True))

def window_rect():
    """上次记住的悬浮窗位置 (x, y, w, h)；没记过或数据脏就返回 None，交给 device.place 决定。"""
    row = _read("window_rect")
    if not isinstance(row, (list, tuple)) or len(row) != 4:
        return None
    try:
        return tuple(int(v) for v in row)
    except (TypeError, ValueError):
        return None

def remember_window_rect(rect) -> None:
    """记下悬浮窗位置。这是纯 UI 状态，写得频繁，所以单独一条轻量路径、不碰其它键。"""
    if not rect or len(rect) != 4:
        return
    try:
        values = [int(v) for v in rect]
    except (TypeError, ValueError):
        return
    configio.merge(_CONFIG, {"window_rect": values})

def _read_env(env_name: str) -> str:
    """进程环境优先；没有就读注册表并带进进程环境，之后 core/ 里按 os.environ 读就有了。"""
    v = os.environ.get(env_name, "").strip()
    if not v:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                v = str(winreg.QueryValueEx(k, env_name)[0]).strip()
        except Exception:  # 非 Windows / 没这个值
            v = ""
        if v:
            os.environ[env_name] = v
    return v

def _get_key(env_name: str) -> str:
    """Only read this project's key slots; never inherit keys from upstream apps."""
    return _read_env(env_name)

def _set_key(env_name: str, value: str) -> None:
    """只写进程环境 + HKCU\\Environment，不写任何文件。"""
    os.environ[env_name] = value
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, env_name, 0, winreg.REG_SZ, value)
        # 广播一下，之后新开的终端/进程就能看到；已经开着的 IDE 看不到也无所谓，启动时会读注册表
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 5000, None)
    except Exception:
        pass  # 非 Windows 走不到（密钥读写依赖注册表），忽略

def _delete_env(env_name: str) -> None:
    """删掉旧版本留下的环境变量；只动本项目的专用槽。"""
    os.environ.pop(env_name, None)
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            try:
                winreg.DeleteValue(k, env_name)
            except FileNotFoundError:
                pass
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 5000, None)
    except Exception:
        pass


def purge_legacy() -> None:
    """一次性清掉旧判断服务的配置键和 Key 槽；重复调用安全。"""
    existing = configio.read_json(_CONFIG)
    if existing:
        changed = any(key in existing for key in _LEGACY_CONFIG_KEYS)
        for key in _LEGACY_CONFIG_KEYS:
            existing.pop(key, None)
        if changed:
            configio.atomic_write_json(_CONFIG, existing)
    _delete_env(_LEGACY_ENV)

def llm_key() -> str:
    """起草那把 key，所有语言模型来源共用。"""
    return _get_key(LLM_ENV)

def has_llm_key() -> bool:
    return bool(llm_key())

def has_key() -> bool:
    """空状态只判断“这轮分析需要的两把钥匙”是否齐；缺起草 Key 时也要提示去设置。"""
    return has_strategy_key() and has_llm_key()

def save(relationship_text: str | None = None, context_n: int | None = None, *,
         draft_provider_text: str | None = None,
         llm_key_text: str | None = None, draft_model_text: str | None = None,
         draft_base_url_text: str | None = None,
         style_text: str | None = None, thinking_on: bool | None = None,
         debug_view_on: bool | None = None,
         strategy_model_text: str | None = None,
         strategy_key_text: str | None = None, auto_analyze_on: bool | None = None,
         target_app_text: str | None = None,
         request_timeout_n: float | None = None,
         fill_replace_on: bool | None = None,
         hotkey_text: str | None = None,
         hotkey_on: bool | None = None,
         notify_ready_on: bool | None = None,
         consent_on: bool | None = None,
         memory_on: bool | None = None,
         reply_count_n: int | None = None,
         reply_chars_n: int | None = None) -> None:
    """每个参数为空/None = 保留当前值。Key 写进程环境 + HKCU\\Environment，不写任何文件。

    写文件走 configio.atomic_write_json：写临时文件再 os.replace，
    中途断电或被强杀都只会留下旧的完整文件，不会把用户的设置写没。
    """
    existing = configio.read_json(_CONFIG)
    draft = draft_provider_text if draft_provider_text in DRAFT_PROVIDERS else draft_provider()
    for env, typed in ((LLM_ENV, llm_key_text),
                       (DEEPSEEK_STRATEGY_ENV, strategy_key_text)):
        if typed:
            _set_key(env, typed)
    n = context() if context_n is None else max(3, min(30, int(context_n)))
    # 空串 = 清掉，None = 原样留着（读原始字段，别读补过默认值的那个）
    keep = lambda new, name: str(_read(name) or "") if new is None else str(new).strip()
    flag = lambda new, now: now() if new is None else bool(new)
    # 整个 dict 必须在 open(..., "w") **之前**拼好：open 一上来就把文件截断，
    # 之后再 _read() 读到的是空文件，None 那几项就不是「保留」而是被清空了。
    data = {
        # 关系为空 = 只改别的开关（调试视图那种单项保存），别把它写没了
        "relationship": relationship_text or relationship(), "context": n,
        "target_app": target_app_text if target_app_text in profiles.TARGET_APPS else target_app(),
        "style": keep(style_text, "style"),
        "draft_provider": draft, "draft_model": keep(draft_model_text, "draft_model"),
        "draft_base_url": keep(draft_base_url_text, "draft_base_url"),
        "strategy_model": keep(strategy_model_text, "strategy_model"),
        "request_timeout": max(30.0, min(180.0, float(request_timeout_n))) if request_timeout_n is not None else request_timeout(),
        # 一轮出几条、每条多长：真实微信/QQ 里一句 100 字已是整段，多数人只要 2 条。
        "reply_count": reply_count() if reply_count_n is None else max(1, min(3, int(reply_count_n))),
        "reply_chars": reply_chars() if reply_chars_n is None else max(20, min(100, int(reply_chars_n))),
        "auto_analyze": flag(auto_analyze_on, auto_analyze),
        "fill_replace": flag(fill_replace_on, fill_replace),
        "thinking": flag(thinking_on, thinking),
        "debug_view": flag(debug_view_on, debug_view),
        "hotkey": hotkey.normalize(hotkey_text) if hotkey_text else str(_read("hotkey") or hotkey.DEFAULT),
        "hotkey_enabled": flag(hotkey_on, hotkey_enabled),
        "notify_ready": flag(notify_ready_on, notify_ready),
        # 同意上传是一个独立开关：默认关，只有用户自己拨开才写 true。
        # core_consent 是它的旧名字，一起写，免得老版本或手工改过的配置出现两套说法。
        "consent_upload": flag(consent_on, consent),
        "core_consent": flag(consent_on, consent),
        "multichat_memory": flag(memory_on, multichat_memory),
        "profiles": _read("profiles", {}) if isinstance(_read("profiles", {}), dict) else {},
        "app_profiles": _read("app_profiles", {}) if isinstance(_read("app_profiles", {}), dict) else {},
    }
    data = {**existing, **data}  # 保留 fill_offsets 等不在设置页表单里的键
    for key in _LEGACY_CONFIG_KEYS:
        data.pop(key, None)
    configio.atomic_write_json(_CONFIG, data)
