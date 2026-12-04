# -*- coding: utf-8 -*-
"""上手自检：把「为什么没出候选」在设置页里一次性查清。

用户卡住的地方几乎都不是模型不够聪明，而是：密钥没填、模型 id 打错、
聊天窗口没打开、采集子进程没起来、本机 OCR 依赖没装。这些都能在本地判定，
只有「密钥到底有没有效」必须真去问一次接口——这里用列模型代替发对话，
不烧 token、不花用户的钱，10 秒内就有结论。

本模块不 import Qt、不自己联网：网络探测由调用方把 lister 注进来，
所以整套判定可以离线单测。
"""
from __future__ import annotations

from collections import namedtuple
from datetime import datetime

# level：ok 通过 / warn 能用但要注意 / bad 现在这样跑不起来
Check = namedtuple("Check", "level title detail")

OK, WARN, BAD = "ok", "warn", "bad"

LEVEL_TEXT = {OK: "通过", WARN: "要注意", BAD: "有问题"}


def local_checks(*, draft_key: str = "", strategy_key: str = "",
                 draft_provider_name: str = "", draft_model: str = "",
                 strategy_model: str = "",
                 target_app_name: str = "", window_found: bool = False,
                 worker_running: bool = False, ocr_ready: bool = True,
                 timeout: float | None = None) -> list:
    """不看网络也能判定的那几条。顺序就是用户该修的先后顺序。"""
    rows = []

    # 1) 两把密钥：缺了连请求都发不出去，先说这个
    if draft_key:
        rows.append(Check(OK, "起草密钥已填写", f"来源：{draft_provider_name or '未选择'}"))
    else:
        rows.append(Check(BAD, "起草密钥没填",
                          "设置页 →「起草 · 语言模型」→ 密钥，填完点保存"))

    if strategy_key:
        reuse = strategy_key == draft_key and bool(draft_key)
        rows.append(Check(OK, "策略密钥已填写", "与起草密钥相同，共用一个网关" if reuse else "单独填写的策略密钥"))
    else:
        rows.append(Check(BAD, "策略密钥没填",
                          "设置页 →「开源策略模型」→ 策略密钥；也可留空复用起草密钥"))

    # 2) 模型 id：填错会一路报 404，但错误文案很难看懂
    if draft_model:
        rows.append(Check(OK, f"起草模型：{draft_model}", ""))
    else:
        rows.append(Check(WARN, "起草模型留空", "会用所选来源的默认模型；建议「获取模型」里挑一个"))

    if strategy_model:
        rows.append(Check(OK, f"策略模型：{strategy_model}", ""))
    else:
        rows.append(Check(WARN, "策略模型留空", "会跟随起草模型；两者可以相同"))

    # 3) 采集链路：窗口在不在、子进程在不在跑
    if window_found and worker_running:
        rows.append(Check(OK, f"正在采集{target_app_name or '聊天软件'}", "切到哪个会话，这里就跟到哪个"))
    elif window_found:
        rows.append(Check(WARN, f"找到了{target_app_name or '聊天软件'}窗口，但采集没在跑",
                          "点标题栏右边的开关重新开启采集"))
    else:
        rows.append(Check(WARN, f"没找到{target_app_name or '聊天软件'}的聊天窗口",
                          "先打开目标应用的聊天窗口（不要最小化），再点标题栏开关"))

    # 4) 本机识别：本地依赖没装是装完就能好的硬伤
    if ocr_ready:
        rows.append(Check(OK, "识别：本机 OCR（RapidOCR）", "截图不出本机，不额外计费"))
    else:
        rows.append(Check(BAD, "识别：本机 OCR 不可用",
                          "缺依赖；在项目目录执行 pip install -r requirements.txt"))

    # 5) 超时：太小会频繁超时，太大等于没保护
    if timeout is not None:
        seconds = int(round(float(timeout)))
        if seconds < 60:
            rows.append(Check(WARN, f"单次请求超时 {seconds} 秒",
                              "慢网关容易误判超时；一般 90 秒够用"))
        elif seconds > 150:
            rows.append(Check(WARN, f"单次请求超时 {seconds} 秒",
                              "等这么久才发现失败会很难受；除非网关确实慢，否则调回 90"))
        else:
            rows.append(Check(OK, f"单次请求超时 {seconds} 秒", ""))
    return rows


def model_probe(protocol: str, base_url: str | None, key: str, model: str, *,
                lister, limit: int = 8) -> Check:
    """真的去问一次接口：密钥对不对、地址通不通、模型 id 在不在列表里。

    用「列模型」而不是「发一轮对话」：不产生对话费用，也不用等模型生成。
    lister(protocol, base_url, key) 由调用方注入，失败请抛异常。
    """
    if not key:
        return Check(BAD, "没法测：密钥是空的", "先在上面填好密钥再点检查")
    try:
        ids = list(lister(protocol, base_url or None, key) or [])
    except ImportError as exc:
        # 缺 SDK 和「接口没通」是两回事：前者装个包就好，后者要查地址和密钥。
        pack = {"anthropic": "anthropic", "gemini": "google-genai"}.get(protocol, "openai")
        return Check(BAD, "这台机器缺接口依赖",
                     f"{exc}；装一下就好：pip install {pack}")
    except Exception as exc:  # 网络、鉴权、地址写错都会走这里
        return Check(BAD, "接口没通", str(exc)[:180] or "没有更多信息")
    if not ids:
        return Check(WARN, "接口通了，但没返回模型列表",
                     "有些网关不支持列模型；只要模型 id 填对，仍然可以正常用")
    if model and model not in ids:
        sample = "、".join(ids[:limit]) + ("…" if len(ids) > limit else "")
        return Check(WARN, f"模型 {model} 不在可用列表里",
                     f"这个地址上可用的有：{sample}")
    return Check(OK, f"可用模型 {len(ids)} 个", f"正在用：{model or '该来源的默认模型'}")


def summary(rows) -> Check:
    """把一串检查压成一行结论，放在按钮旁边。"""
    bad = sum(1 for row in rows if row.level == BAD)
    warn = sum(1 for row in rows if row.level == WARN)
    if bad:
        return Check(BAD, f"{bad} 项要修", f"另有 {warn} 项建议看一下" if warn else "按顺序处理完再试")
    if warn:
        return Check(WARN, f"{warn} 项建议看一下", "不影响使用，但可能让你少踩坑")
    return Check(OK, "都没问题", "现在就可以用了")


REPORT_LOG_LINES = 30        # 诊断包里的日志只带最近这么多行：够看出上次失败，又不至于把整段历史贴出去
REPORT_MAX_CHARS = 6000      # 整段上限。诊断信息是贴进工单/群里的，太长没人看，也容易夹带没必要的细节


def report(*, header=(), rows=(), facts=(), log_lines=(), now=None) -> str:
    """把「自检结果 + 配置摘要 + 最近错误」拼成一段能整段复制的文本。

    刻意只收「是/否」「条数」「秒数」这种结论，不收密钥、不收聊天原文：
    诊断包经常被贴进群里或工单里，任何一次泄露都不该有机会发生。
    一个字段都没有时不编造段落——空着的段落比编出来的更像是程序出了问题。
    """
    stamp = now or datetime.now()
    lines = ["MultiChat AI · Windows 诊断信息"]
    lines += [str(item) for item in header if str(item).strip()]
    lines.append(f"导出于 {stamp:%Y-%m-%d %H:%M}")

    if rows:
        lines += ["", "[自检]"]
        for row in rows:
            mark = {"ok": "✓", "warn": "!", "bad": "×"}.get(row.level, "·")
            detail = f"：{row.detail}" if row.detail else ""
            lines.append(f"{mark}  {row.title}{detail}")
        head = summary(rows)
        lines.append(f"小结：{head.title}" + (f" · {head.detail}" if head.detail else ""))
    else:
        lines += ["", "[自检]", "还没跑过自检。先在设置页点「检查一遍」再复制，结论才有用。"]

    if facts:
        lines += ["", "[配置]"]
        lines += [f"{name}：{value}" for name, value in facts]

    lines += ["", f"[最近的错误] data/app.log 最后 {REPORT_LOG_LINES} 行"]
    kept = [str(row) for row in list(log_lines)[-REPORT_LOG_LINES:]]
    lines += kept or ["（没有记录：这一版还没写进过错误日志）"]

    text = (chr(10)).join(lines)
    if len(text) > REPORT_MAX_CHARS:
        text = text[:REPORT_MAX_CHARS - 1] + "…"
    return text


if __name__ == "__main__":
    # ponytail: 纯判定，不联网。用假 lister 跑三条主路径。
    rows = local_checks(draft_key="", strategy_key="", draft_model="", strategy_model="",
                        target_app_name="微信", window_found=False, worker_running=False,
                        ocr_ready=False, timeout=30)
    assert [row.level for row in rows].count(BAD) == 3, rows
    assert summary(rows).level == BAD

    rows = local_checks(draft_key="k", strategy_key="k", draft_provider_name="DeepSeek 官网",
                        draft_model="deepseek-flash", strategy_model="deepseek-flash",
                        target_app_name="微信", window_found=True, worker_running=True,
                        ocr_ready=True, timeout=90)
    assert all(row.level == OK for row in rows), rows
    assert summary(rows).title == "都没问题"

    ok = model_probe("openai", "https://x/v1", "k", "m", lister=lambda *a: ["m", "n"])
    assert ok.level == OK and "2" in ok.title
    missing = model_probe("openai", "", "k", "zz", lister=lambda *a: ["a", "b"])
    assert missing.level == WARN and "zz" in missing.title
    empty = model_probe("openai", "", "k", "m", lister=lambda *a: [])
    assert empty.level == WARN
    boom = model_probe("openai", "", "k", "m", lister=lambda *a: (_ for _ in ()).throw(RuntimeError("401")))
    assert boom.level == BAD and "401" in boom.detail
    assert model_probe("openai", "", "", "m", lister=lambda *a: []).level == BAD

    # 诊断包：段落在，内容不含密钥，日志只保留最后几行
    block = report(header=("MultiChat AI · Windows 0.2.0-preview", "Windows 11"),
                   rows=rows, facts=(("目标应用", "微信"), ("超时", "90 秒")),
                   log_lines=["a", "b"], now=datetime(2026, 12, 4, 15, 40))
    assert "2026-12-04 15:40" in block and "[自检]" in block and "[配置]" in block
    assert "目标应用：微信" in block and "小结：都没问题" in block
    assert "[最近的错误]" in block and block.endswith("b")
    blank = report(rows=(), facts=(), log_lines=(), now=datetime(2026, 12, 4, 15, 40))
    assert "还没跑过自检" in blank and "没有记录" in blank
    long_log = report(rows=rows, log_lines=[f"line {i}" for i in range(200)])
    assert long_log.count("line ") == REPORT_LOG_LINES
    assert len(report(rows=rows, log_lines=["x" * 200 for _ in range(REPORT_LOG_LINES)])) <= REPORT_MAX_CHARS
    print("diagnostics ok")
