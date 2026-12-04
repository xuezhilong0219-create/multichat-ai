# -*- coding: utf-8 -*-
"""父进程：只管界面。截图 + OCR 在 app/worker.py 的子进程里跑，队列里收新消息 →
冒出新的对方消息才调 engine → 悬浮窗给 3 条候选 → 人点「填入」。发送永远手动。静默期零调用。
上下文、结果、聊天记录按应用和会话名分开存，切会话或应用时不混用。

    pip install -r requirements.txt
策略判断和回复起草都走 OpenAI 兼容的开源权重模型，来源和 key 在设置页填写，不用改代码。IDE 里直接 Run。
"""
import importlib.util
import multiprocessing
import os
import queue
import sys
import threading
import time
import traceback
from collections import deque

from app import focus, icon, jobobj, logbook, profiles, settings, single, verify, watch, worker
from app.capture import find_app_hwnd
from app.fill import fill, offset_from_point
from app.overlay import Overlay
from app.review import ReviewDialog
from core import windows_runtime
from core.experience import details as generate_details, explain as explain_candidate, rewrite as rewrite_candidates
from core.transcript import merge_transcript, similar

from PySide6.QtGui import QCursor

# {(应用, 会话名): {history, result, rev}}
# history 里是 [(who, text)]，只认 her/me；只是缓冲区，实际喂模型几条由设置里的「参考上下文」决定
chats = {}
state = {"area": None, "busy": False, "rerun": None, "pending": None, "hwnd": None, "chat": "",
         "reviewing": False, "app": None, "worker_stop": None, "epoch": 0,
         "session_mode": "idle", "run_token": None, "want_capture": False,
         # 专注时段：暂停期间不采集、不调模型；到点由 tick 自己接上
         "paused": False, "pause_until": None, "resume_capture": False}
capture_on = debug_on = rescan_on = None  # 采集/调试/重读开关；由 spawn_worker 每次重启时换新，见那里的注释
results = queue.Queue()
extras = queue.Queue()

# 分析失败分三个出口，以前只有一个：不管什么错都说「可点重试」。
# 结果「还没同意上传对话」这类改设置才能修的问题也配了重试按钮，用户点十次还是同一句。
# 下面两张表把错误码映射到出口；表外的码（意料之外的异常）按可重试处理——
# 那时我们确实不知道重试有没有用，留个按钮比断言「重试没用」更诚实。
_SETUP_SECTIONS = {
    # 错误码: 设置页栏位（0 回复 / 1 采集 / 2 模型 / 3 记忆 / 4 自检）
    "CONSENT_REQUIRED": 2,        # 同意上传对话没打开
    "KEY_REQUIRED": 2,            # 密钥没填或没读出来
    "MODEL_REQUIRED": 2,          # 来源没有默认模型 / 策略模型没填
    "INVALID_PROVIDER": 2,        # 起草来源没配 / 自定义来源缺 Base URL
    "JUDGE_PROVIDER_MISSING": 2,  # 选了策略判断却没配判断模型
    "STRATEGY_DISABLED": 2,       # 策略引擎关了
    "INVALID_MODE": 2,            # 策略引擎取值不认识
    "INVALID_OPTIONS": 0,         # 参考上下文 / 候选条数 / 字数越界
    "MEMORY_DISABLED": 3,         # 长期记忆没开：开关在「记忆」栏
}
_DATA_CODES = {
    # 这批记录本身分析不了：重跑同一批还是同一个结果，得改记录或等下一句
    "NEEDS_OCR", "INVALID_FIELD", "FIELD_TOO_LONG", "TOO_MANY_MESSAGES",
    "INVALID_MESSAGES", "TRANSCRIPT_TOO_LONG",
    "UNCERTAIN_SPEAKERS", "CONTACT_MISMATCH",
}


# 这几个 HTTP 状态码说明「请求本身没问题，是密钥/地址/模型名不对」：改设置才能好。
# 429 和 5xx 不在此列——那是对方忙，等一等真的有用。
_HTTP_SETUP = {"401": "请检查密钥", "402": "请检查余额", "403": "请检查账号访问权限",
               "404": "接口地址或模型名不存在"}


def failure_kind(code):
    """错误码 → ("setup", 栏位) / ("data", None) / ("retry", None)。

    空码也归 retry：那是老版本队列消息或没带 code 的异常，宁可给个按钮。
    """
    code = code or ""
    if code in _SETUP_SECTIONS:
        return "setup", _SETUP_SECTIONS[code]
    if code.startswith("HTTP_") and code[5:] in _HTTP_SETUP:
        # 401/403 是密钥不对，402 是余额，404 是地址或模型名写错——都在「模型」栏改
        return "setup", 2
    if code in _DATA_CODES:
        return "data", None
    return "retry", None


def _plain(text):
    """去掉 analyze_bg 拼上的「分析失败: 」前缀。

    配置问题和数据问题不是「分析失败」——分析压根没开始或没必要开始，
    顶着这三个字会让人以为模型坏了。
    """
    return text[len("分析失败: "):] if text.startswith("分析失败: ") else text


# 采集断了之后的重连节奏；只有用户自己没关采集时才会走这条线（见 arm_revive）
revive = watch.Watch()


def log_error(text, detail=""):
    """错误落盘，界面只显示一行；下次失败不用再靠截图猜。detail 一般是 traceback。"""
    logbook.write(text, detail=detail)


def set_session_state(mode, title=""):
    """把“已连接/空/只有手机端提示/只有图片”同步给界面；状态只影响文案和入口，不影响采集。"""
    state["session_mode"] = mode
    ov.set_session_mode(mode, title or state["chat"], profiles.app_name(state["app"] or settings.target_app()))


def chat_of(title, app=None):
    key = (app or state["app"] or settings.target_app(), title)
    return chats.setdefault(key, {"history": deque(maxlen=60), "result": None, "rev": 0})


def invalidate_capture():
    """Revoke fill permission and reject late model results from the old capture."""
    state["area"], state["chat"], state["rerun"], state["pending"] = None, "", None, None
    state["session_mode"] = "idle"
    state["epoch"] += 1
    state["busy"] = False
    for chat in chats.values():
        chat["rev"] += 1
    ov.invalidate_replies(disable=True)
    ov.set_busy(False)
    ov.set_session_mode("idle", "")


def fill_reply(text):
    app = state["app"] or settings.target_app()
    name = profiles.app_name(app)
    if state["hwnd"] is None:  # 子进程重开过，hwnd 可能换了，用最新的
        raise RuntimeError(f"未找到{name}窗口，请确认{name}已打开")
    if state["area"] is None:
        raise RuntimeError(f"{name}输入区域尚不可用，请确认{name}聊天窗口可见（不要最小化）")
    if state["chat"] and ov.current_chat() != state["chat"]:
        # 分析的是「界面上正在看、但不是采集中的那个会话」的记录：填不进去是设计，不是坏了。
        # 单独分类，界面才能说清「这条属于哪个会话，复制过去粘」而不是含糊的「会话已切换」。
        raise verify.NotLive(ov.current_chat() or "", name)
    if not state["chat"]:
        raise RuntimeError(f"还没有连上{name}会话，先打开会话并采集，再把候选复制过去")
    if find_app_hwnd(app) != state["hwnd"]:
        raise RuntimeError(f"{name}窗口已变化，等待采集更新后重试")
    outcome = fill(state["hwnd"], state["area"], text, app, replace=settings.fill_replace(),
                   offset=settings.fill_offset(app)) or {}
    if outcome.get("state") == "unchanged":
        # 填了，但输入框一个像素都没变：可能是同一句已经在框里，也可能是坐标漂了根本没粘进去。
        # 分不清就明说分不清——最怕的是用户以为填好了，一回车把旧草稿发出去。
        raise verify.Unconfirmed(
            f"填入后{profiles.app_name(app)}输入框没有变化（变化率 {outcome.get('narrow')} / {outcome.get('wide')}）："
            "可能是这句已经在框里，也可能是输入坐标漂了")
    return outcome


def clear_chat_history(title=None):
    """用户主动清除单个会话的运行时识别记录；聊天软件消息、关系档案都不动。"""
    title = title or state["chat"] or ov.current_chat()
    if not title:
        return
    app = state["app"] or settings.target_app()
    chats.pop((app, title), None)
    ov.clear_chat(title)
    if state["chat"] == title:
        # 清缓存时也把正在跑的旧结果作废：否则旧线程回来仍会按同标题/同版本把候选放回界面。
        state["epoch"] += 1
        state["busy"], state["rerun"], state["pending"] = False, None, None
        ov.invalidate_replies(disable=True)
        ov.set_busy(False)
        set_session_state("empty", title)
        ov.set_status("已清除本会话的识别记录；下次采集会重新读取，不会删除聊天软件里的消息", "success")


def spawn_worker(active=True):
    """开一个采集子进程。每次重启都换一套全新的同步对象（capture_on/debug_on/stop）：
    被停掉的旧子进程就算死在信号量操作的中间，也污染不到新一代进程用的对象。
    这里踩过大坑：旧代码在运行时共享同一组 Event，强杀子进程后打坏了它的内部计数，
    下一次 capture_on.set() 会把主线程永久卡在 Condition 里（AppHang 实测，Windows 事件日志可见）。"""
    global capture_on, debug_on, rescan_on, q
    was_debug = settings.debug_view() or (debug_on is not None and debug_on.is_set())
    capture_on = multiprocessing.Event()
    debug_on = multiprocessing.Event()
    rescan_on = multiprocessing.Event()
    stop = multiprocessing.Event()
    q = multiprocessing.Queue()
    if active:
        capture_on.set()
    if was_debug:
        debug_on.set()
    p = multiprocessing.Process(target=worker.run,
                                args=(q, state["hwnd"], capture_on, debug_on, stop, state["app"], rescan_on),
                                daemon=True)
    p.start()
    # 塞进 Job Object：主进程被强杀/崩掉时，内核会连子进程一起收掉，不留后台截屏的孤儿
    _bind_job(p)
    state["worker_stop"] = stop
    state["worker_rescan"] = rescan_on
    return p


_JOB = None  # 句柄必须活到进程结束；被 GC 就等于提前把所有采集子进程杀掉


def _bind_job(process):
    global _JOB
    try:
        if _JOB is None:
            _JOB = jobobj.create()
        if _JOB is not None:
            jobobj.assign(_JOB, process.pid)
    except Exception:
        pass  # 只是少一层保护，不影响采集


def quit_app():
    """托盘点「退出」时走这里：先把采集子进程收干净，再让窗口关闭结束事件循环。

    放在子进程还在跑的时候直接 close 窗口，子进程会变成孤儿继续截屏，
    用户以为退了其实后台还在占 CPU。
    """
    state["want_capture"] = False
    revive.stop()
    if state.get("worker_stop") is not None:
        state["worker_stop"].set()
    stop_worker()


def stop_worker():
    """先礼后兵地停掉采集子进程：stop 事件让它在循环里自己收摊（锁都在可控点释放），3 秒还不走
    才 terminate。以前上来就 terminate，子进程可能死在共享信号量里把父进程的下一次 Event 操作卡死。"""
    global child
    if child is None:
        return
    stop = state.get("worker_stop")
    if stop is not None:
        stop.set()
    child.join(timeout=3)
    if child.is_alive():
        child.terminate()
        child.join(timeout=2)
    child = None
    state["worker_stop"] = None
    state["worker_rescan"] = None
    q.cancel_join_thread()
    q.close()


def set_debug(on):
    """调试视图开关：开 → 开窗 + 置位（子进程这才开始送帧，一帧 2~3MB）；关 → 清掉 + 收窗。"""
    global dbg
    if not on:
        if debug_on is not None:
            debug_on.clear()
        if dbg is not None:
            dbg.hide()
        return
    if dbg is None:
        from app.debugwin import DebugWindow

        dbg = DebugWindow(on_close=on_debug_closed)
    dbg.show()
    if debug_on is not None:
        debug_on.set()


def on_debug_closed():
    """用户直接关了调试窗 = 把开关也关了，否则设置页显示开着但没窗。"""
    if debug_on is not None:
        debug_on.clear()
    ov.set_debug_switch(False)
    settings.save(debug_view_on=False)


def on_toggle_capture(on):
    """标题栏开关。开着再点=重新找一次目标窗口：换了窗口就顺势接过去（重启采集子进程），
    窗口没变就只是恢复采集；没开过就找窗口后开起来。"""
    global child
    if on and state.get("paused"):
        # 用户自己把采集拨回来了 = 他不想再暂停：先解掉专注状态，别让倒计时又把它关掉
        _clear_pause()
    if not on:
        # 用户自己关掉的采集不许自己活过来：这是「安静」和「抽风」的分界线
        state["want_capture"] = False
        revive.stop()
        if capture_on is not None:
            capture_on.clear()
        return
    state["want_capture"] = True
    revive.reset()
    if child is None:
        try:
            state["hwnd"] = find_app_hwnd(state["app"])
        except RuntimeError:
            ov.set_capture(False, f"未找到{profiles.app_name(state['app'])}窗口，打开后再开启采集")
            arm_revive()  # 用户拨回开关=他想要采集：找不到窗口就自己等，别让他再来拨一次
            return
        child = spawn_worker(True)
        return
    try:
        hwnd = find_app_hwnd(state["app"])
    except RuntimeError:
        hwnd = state["hwnd"]  # 找不到就维持现状（窗口可能只是暂时被挡住/收起来）
    if hwnd != state["hwnd"]:
        state["hwnd"] = hwnd
        invalidate_capture()
        stop_worker()
        child = spawn_worker(True)
    else:
        capture_on.set()


def arm_revive(reason=""):
    """采集断了但用户没关开关：排一次自动重连，并且说清「它会自己接上」。

    目标应用被关掉再打开是每天都会发生的事。以前这里只是把开关拨回去，
    用户得自己想起来再拨一次；忘了就一整天以为助手坏了，日志里也没有线索。
    """
    state["want_capture"] = True
    delay = revive.arm(time.monotonic())
    name = profiles.app_name(state["app"] or settings.target_app())
    head = (reason or f"没找到{name}窗口").rstrip("。；; ")
    ov.waiting_for_app(head)  # 空态卡片一起说清「在等它出现」，别只改状态行
    ov.set_status(f"{head}；{int(delay)} 秒后自动再找一次，打开应用就会接上", "warning")
    if revive.loud:
        ov.log(f"[自动重连] {head}，{int(delay)} 秒后再试")


def revive_once():
    """自动重连跑一次：窗口回来了就重开采集子进程，没有就按退避再排。"""
    global child
    name = profiles.app_name(state["app"] or settings.target_app())
    try:
        hwnd = find_app_hwnd(state["app"])
    except Exception:
        hwnd = None
    if not hwnd:
        _more, delay = revive.failed(time.monotonic())
        ov.waiting_for_app(f"没找到{name}窗口")
        ov.set_status(f"还没找到{name}窗口；{int(delay)} 秒后再试，打开应用就会接上", "warning")
        if revive.loud:
            ov.log(f"[自动重连] 第 {revive.tries} 次没找到{name}，{int(delay)} 秒后再试")
        return
    state["hwnd"] = hwnd
    try:
        child = spawn_worker(True)
    except Exception as exc:
        log_error(f"自动重连失败：{exc}", detail=traceback.format_exc())
        _more, delay = revive.failed(time.monotonic())
        ov.set_status(f"找到{name}了，但没能重新开始采集；{int(delay)} 秒后再试", "warning")
        return
    revive.reset()
    invalidate_capture()  # 换了个窗口：旧坐标、旧会话一律作废
    ov.clear_waiting_app()  # 接上了：清掉「在等应用」，否则空态会一直停在等它出现
    ov.set_capture(True)
    ov.set_status(f"已经重新接上{name}，继续采集", "success")
    ov.log(f"[自动重连] 找到{name}窗口，采集已恢复")


def rescan_now():
    """让采集子进程重新读一遍当前窗口；不暂停采集开关，也不清空已累计记录。

    子进程若已退出（目标应用关了），就按“打开采集”重来，把找窗口的错误显示给用户。
    """
    if child is None:
        on_toggle_capture(True)
        return
    if capture_on is not None and not capture_on.is_set():
        capture_on.set()
        ov.set_capture(True)
    event = state.get("worker_rescan")
    if event is None:
        ov.set_status("采集还没准备好，请先打开目标聊天窗口", "warning")
        return
    event.set()
    ov.set_status("正在重新读取当前窗口…", "busy")


def pause_for(minutes=30):
    """进入专注时段：停采集、停模型调用，到点自己接上。

    为什么不只是「不生成」：截图 + OCR 虽然在本地，但一直跑着照样占 CPU、
    还让 Windows 一直挂着采集边框；用户说「我要安静一会儿」，最彻底的安静就是停掉采集。
    停的顺序有讲究：先记下「暂停前在不在采集」，否则恢复时无从判断该不该接回去。
    """
    global child
    was_on = capture_on is not None and capture_on.is_set()
    if state.get("paused"):
        was_on = state.get("resume_capture", True)  # 再按一次暂停=只延长，别忘了原本该恢复成什么
    state["paused"] = True
    state["pause_until"] = focus.deadline(time.time(), minutes)
    state["resume_capture"] = was_on
    state["want_capture"] = False  # 自愈别把刚停掉的采集又拉起来
    revive.stop()
    if capture_on is not None:
        capture_on.clear()
    state["pending"], state["rerun"] = None, None
    cancel_analyze()  # 在途的那轮也作废：暂停的语义就是「别再给我出东西」
    ov.set_pause(True, state["pause_until"])
    ov.set_status(focus.summary(time.time(), state["pause_until"]), "idle")
    ov.log(f"[专注] {focus.summary(time.time(), state['pause_until'])}")


def _clear_pause():
    """只清状态，不碰采集；恢复动作用 resume_pause()。"""
    state["paused"] = False
    state["pause_until"] = None
    ov.set_pause(False, None)


def resume_pause(auto=False):
    """退出专注时段：按暂停前的开关状态把采集接回去。

    auto=True 是倒计时到点，manual 是用户点了恢复/拨了开关；两者文案不同，
    但都要重新读一遍当前窗口——暂停期间对方可能发了好几条，用户回来要看的是现在。
    """
    if not state.get("paused"):
        return
    was_on = state.get("resume_capture", True)
    _clear_pause()
    state["resume_capture"] = False
    if was_on:
        state["want_capture"] = True
        on_toggle_capture(True)  # 子进程还活着就恢复采集，死了就重新找窗口开一个
        if child is None and state.get("want_capture"):
            arm_revive("专注结束，还没找到聊天窗口")  # 暂停期间把聊天软件关掉了：交给自愈
        else:
            ov.set_status("专注时段结束，已恢复采集，正在重新读取当前会话" if auto
                          else "已恢复分析，正在重新读取当前会话", "success")
    else:
        ov.set_status("专注时段结束；采集开关本来就是关的，需要时自己打开", "idle")
    ov.log("[专注] " + ("到点自动恢复" if auto else "用户手动恢复"))


def on_settings_saved():
    """Refresh the child so newly saved OCR credentials are read immediately.
    目标应用换过（微信 ↔ QQ ↔ TT语音）：旧窗口句柄和会话状态全部作废，重找窗口再重启采集。"""
    global child
    active = capture_on is not None and capture_on.is_set()
    invalidate_capture()
    if settings.target_app() != state["app"]:
        state["app"] = settings.target_app()
        ov.reset_chat_state()
        try:
            state["hwnd"] = find_app_hwnd(state["app"])
        except RuntimeError:
            state["hwnd"] = None
            if capture_on is not None:
                capture_on.clear()
            stop_worker()
            ov.set_capture(False, f"未找到{profiles.app_name(state['app'])}窗口，打开后再开启采集")
            if active:  # 换过来的应用还没打开：打开的那一刻自己接上，不用再回来拨开关
                arm_revive()
            return
    if child is None:
        if state["hwnd"] is not None and active:
            child = spawn_worker(True)
        return
    stop_worker()
    child = spawn_worker(active)
    ov.set_status("设置已保存；采集已重新连接", "success")


def analyze_bg(msgs, title, revision, epoch=None, relationship=None, token=None):
    """后台线程只跑网络调用，结果丢队列；UI 只在主线程的 tick 里动（Qt 不能跨线程碰）。

    快速失败（空返回/截断/429/5xx）自动重试一次；已经等了很久的超时不再重试，
    避免用户再等一个 90 秒。重试保留同一策略，不降质量。
    """
    transient = {"EMPTY_OUTPUT", "OUTPUT_TRUNCATED", "BAD_OUTPUT", "NETWORK",
                 "HTTP_429", "HTTP_500", "HTTP_502", "HTTP_503", "HTTP_504"}
    stage = lambda name: results.put(("stage", name, title, revision, epoch, token))

    def stopped():
        """用户点了「停止」：在途的那次请求拦不住，但它的结果一律不要。"""
        if token is not None and token.is_set():
            results.put(("stopped", "已停止本轮分析。", title, revision, epoch, token))
            return True
        return False

    for attempt in range(2):
        if stopped():
            return
        started = time.monotonic()
        try:
            result = windows_runtime.analyze(msgs, title, relationship,
                                             revision=revision, progress=stage)
            if stopped():
                return
            result["reviewed_messages"] = msgs
            results.put(("ok", result, title, revision, epoch, token))
            return
        except Exception as e:
            code = getattr(e, "code", "") or type(e).__name__
            fast = time.monotonic() - started < 20
            if attempt == 0 and fast and code in transient and not (token and token.is_set()):
                log_error(f"分析快速失败（{code}），自动重试一次: {e}")
                time.sleep(0.8)
                continue
            text = "已停止本轮分析。" if (token is not None and token.is_set()) else f"分析失败: {e}"
            if text.startswith("分析失败"):
                log_error(text, detail=traceback.format_exc())
            # 第 7 位带上错误码：tick 要靠它决定「去设置改」还是「点重试」
            results.put(("stopped" if not text.startswith("分析失败") else "err",
                         text, title, revision, epoch, token, code))
            return


def start_analyze(title, msgs, interactive=True, browsing=False):
    """interactive=True 走核对弹窗；False 是自动模式，直接分析当前累计历史。

    `browsing=True` 表示分析的是「界面上翻出来看的另一段记录」而不是采集中的会话：
    内容由核对弹窗确认，所以不再要求它等于 `state["chat"]`；结果只允许复制，填入会被
    `fill_reply` 按 `verify.NotLive` 挡掉并说清原因。
    """
    if state["reviewing"] or state["busy"]:
        return  # 已经有一轮在跑：这是它的结果要作废，不是我们该收尾

    def _abort():
        """这一轮不会有结果了：把进度条收掉。

        自动模式下 tick 在调过来之前就 set_busy(True) 了（drain 收到新消息时先摆出
        「正在确认完整内容」）。下面任何一个 return 若不收尾，进度条就一直转、
        状态行被每秒的「正在整理回复… Ns」盖住，用户根本看不到刚写下的那句原因。
        """
        state["pending"] = None
        ov.set_busy(False)

    if _paused_block():
        _abort()
        return
    state["pending"] = None  # 这轮分析已经接手最新消息，别让 debounce 再补跑一次
    epoch, app = state["epoch"], state["app"]
    revision_of = lambda: chat_of(title, app)["rev"]
    if interactive:
        state["reviewing"] = True
        try:
            dialog = ReviewDialog(title, msgs, ov.win,
                                  history_of=lambda: list(chat_of(title, app)["history"]),
                                  revision_of=revision_of,
                                  app_name=profiles.app_name(app),
                                  browsing=browsing)
            if not dialog.exec():
                ov.set_status("已取消本轮分析")
                _abort()
                return
            if (epoch != state["epoch"] or dialog.reviewed_revision != revision_of()
                    or (not browsing and state["chat"] != title)):
                ov.set_status("会话内容已变化，请重新核对后分析", "warning")
                _abort()
                return
            msgs = dialog.messages
        finally:
            state["reviewing"] = False
    elif title != state["chat"] and not browsing:
        ov.set_status("会话已切换，先等当前会话的新消息", "warning")
        _abort()
        return
    # 缺配置不是「分析失败」，重试一万次也还是缺。直接说缺什么、把他送到那一栏。
    if not settings.has_strategy_key() or not settings.has_llm_key():
        if not settings.has_strategy_key():
            text = "还没配开源策略模型和密钥，先在设置里补上"
        else:
            text = f"起草来源 {settings.draft_provider_name()} 没填密钥，先在设置里补上"
        ov.set_status(text, "warning")
        ov.show_setup_needed(2)
        if interactive:
            # 自动模式弹设置页会一轮一轮地骚扰；用户主动点分析时才直接跳过去
            ov.open_settings(2)
        _abort()
        return
    state["busy"] = True
    state["run_token"] = threading.Event()  # 新一轮开始，上一轮的迟到结果自动作废
    ov.set_busy(True)
    threading.Thread(target=analyze_bg, args=(msgs, title, revision_of(),
                                             epoch, settings.profile_context(title),
                                             state["run_token"]),
                     daemon=True).start()


def calibrate_fill(app):
    """设置页校准：读鼠标当前位置，换算成相对消息区的 (side, drop)。

    这里只负责取数和换算；存不存、怎么提示由设置页决定。窗口没采集到就直说，
    不要让用户对着一个「校准成功」的假提示发呆。
    """
    if state["hwnd"] is None or state["area"] is None:
        raise RuntimeError(f"还没采集到{profiles.app_name(app)}的聊天窗口，先让聊天窗口可见并等采集起来")
    point = QCursor.pos()
    offset = offset_from_point(state["hwnd"], state["area"], point.x(), point.y())
    if offset is None:
        raise RuntimeError("这个位置不在聊天窗口的合理范围内：把鼠标放进输入框的文字区再试")
    return offset


def probes():
    """给设置页「上手自检」用：只有这里知道采集窗口、子进程、本机 OCR 依赖的真实状态。

    每项都必须自己兜住异常——自检本身不能因为查不出来就崩。
    """
    try:
        window = bool(state["hwnd"]) and bool(int(state["hwnd"]))
    except Exception:
        window = False
    try:
        running = child is not None and child.is_alive()
    except Exception:
        running = False
    try:
        ready = importlib.util.find_spec("rapidocr_onnxruntime") is not None
    except Exception:
        ready = False
    return {"window": window, "worker": running, "ocr": ready}


def cancel_analyze():
    """用户主动喊停：在途的 HTTP 请求收不回来，但结果会被丢掉，界面立刻回到可用状态。"""
    if not state["busy"]:
        return
    token, state["run_token"] = state["run_token"], None
    state["rerun"] = None  # 停了就是停了，别再自动接着跑
    if token is not None:
        token.set()
    state["busy"] = False
    ov.set_busy(False)
    ov.set_status("已停止本轮分析。需要的话按「重试」重新来一次。", "idle")


def _paused_block():
    """专注时段里一律不调模型。

    暂停的承诺是「安静 + 不花钱」；手动点「分析」也不该破例——否则用户开会时
    手滑点一下，照样会发请求、照样弹候选，和他刚按下的「暂停」自相矛盾。
    """
    if not state.get("paused"):
        return False
    ov.set_status("正在专注时段（已暂停分析）；先在托盘或设置里点「恢复分析」", "warning")
    return True


def manual_analyze():
    title = ov.current_chat() or state["chat"]
    if _paused_block():
        return
    messages = list(chat_of(title)["history"]) if title else []
    if not title:
        ov.set_status("请先打开并读取要分析的会话，或粘贴一段记录", "warning")
        return
    # 翻回来看的是另一段记录（也可能是目标应用已经关了、只剩下认过的记录）：
    # 只要这段记录还在就照样能分析——旧代码在这里一律拒绝，用户会彻底卡死在
    # 「请先打开并读取要分析的会话」。填入仍然只对当前会话成立，由 fill_reply 拦。
    browsing = title != state["chat"]
    if not messages:
        # 已经连着会话但这一屏没有可读文本：不要用“请先打开会话”把用户卡死。
        # TT 常见于只显示「请在手机端查看」，微信/QQ 也可能刚打开或全是图片。
        # 统一打开空白核对页，让用户把手机/剪贴板里的记录补进来；只分析，不发送。
        app = state["app"] or settings.target_app()
        if browsing:
            set_session_state("empty", title)
            ov.set_status(f"「{title}」还没有可读记录；可在核对页粘贴手机里的内容再分析", "warning")
        elif app == profiles.TT:
            set_session_state("phone_only", title)
            ov.set_status("已连接「{}」，TT 电脑端没有正文；可在核对页粘贴手机记录".format(title), "warning")
        else:
            set_session_state("empty", title)
            ov.set_status("已连接「{}」，这一屏没有可读文字；可补一段记录再分析".format(title), "warning")
        start_analyze(title, [], interactive=True, browsing=browsing)
        return
    start_analyze(title, messages, interactive=True, browsing=browsing)


def manual_retry():
    """失败后的原地重试：不要求用户等新消息，也不重复弹核对页。"""
    title = ov.current_chat() or state["chat"]
    messages = list(chat_of(title)["history"]) if title else []
    if not messages:
        ov.set_status("当前会话还没有可重试的记录", "warning")
        return
    start_analyze(title, messages, interactive=False, browsing=title != state["chat"])


def _extra_bg(kind, title, revision, result, index=None, epoch=None, relationship=None):
    try:
        kwargs = dict(provider=settings.draft_provider(), model=settings.draft_model(),
                      key=settings.llm_key(), base_url=settings.draft_base_url() or None)
        messages = result["reviewed_messages"]
        if kind == "details":
            payload = generate_details(messages, relationship, result, **kwargs)
        elif kind == "explain":
            payload = explain_candidate(messages, relationship, result, index, **kwargs)
        else:
            payload = rewrite_candidates(messages, result, **kwargs)
        extras.put((kind, payload, title, revision, epoch))
    except Exception as exc:
        # 带上错误码：这些按需能力也可能撞上「密钥没填」「没同意上传」这类改设置才能修的问题，
        # 只有一句「操作失败」的话，用户会一直点同一个按钮。
        extras.put(("error", str(exc)[:180], title, revision, epoch,
                    getattr(exc, "code", "") or type(exc).__name__))


def _on_extra(kind, index=None):
    if _paused_block():
        return
    title = ov.current_chat()
    chat = chat_of(title) if title else None
    result = chat["result"] if chat else None
    if not result or title != state["chat"] or not result.get("reviewed_messages"):
        ov.set_status("请先核对并分析当前会话", "warning")
        return
    if kind == "rewrite" and not result.get("candidates"):
        ov.set_status("当前没有可改写的候选", "warning")
        return
    ov.set_status("正在整理分析理由…" if kind == "explain" else
                  "正在整理详细分析…" if kind == "details" else "正在按你的原话调整口吻…", "busy")
    threading.Thread(target=_extra_bg, args=(kind, title, chat["rev"], result, index,
                     state["epoch"], settings.profile_context(title)), daemon=True).start()


def drain(budget=400):
    """把子进程队列里攒的东西全收掉。

    budget 是单次最多处理几条：重扫一个翻了几千行的窗口时，队列里可能压着成百上千条
    「area/lines」小包；一口气全处理会让界面在一次 tick 里卡住好几百毫秒。
    剩下的留到下一个 50ms 再收——反正 tick 一直在跑，晚 50ms 没人看得出来。
    """
    global child
    handled = 0
    while handled < budget:
        handled += 1
        try:
            msg = q.get_nowait()
        except (queue.Empty, ValueError, OSError):
            return
        kind = msg[0]
        if kind == "area":  # 只是窗口挪了位置，坐标跟着更新，别的什么都不用动
            state["area"] = msg[1]
            place = msg[1][8] if len(msg[1]) > 8 else None
            if place:  # 用户把聊天窗口拖到别的屏幕上去了：助手跟过去
                ov.place_near_target(place, state["hwnd"])
            continue
        if kind == "chat":  # 微信切了会话，界面跟过去（用户正浏览别的会话时也跟，微信是准的）
            revive.reset()  # 能读出会话名 = 采集真的在干活，自愈的计数从头开始
            if state["chat"] != msg[1]:
                invalidate_capture()
            state["chat"] = msg[1]
            ov.set_chat(msg[1])
            continue
        if kind == "debug":  # 调试视图的一帧；窗口不在就直接丢掉
            if dbg is not None:
                dbg.show_packet(msg[1])
            continue
        if kind == "status":  # 单帧识别失败/报错，提示一下就好，别把正在跑的分析和已知坐标清掉
            # msg[1] 是一句人话，msg[2]（可选）是原始 traceback：只进日志，不摆到状态行。
            # 以前直接把 traceback 贴上去，用户看到的是文件路径和行号，还把
            # 「等待对方的新消息」盖掉了——那不是提示，是噪音。
            ov.set_status(msg[1], "warning")
            ov.log(msg[1])
            if len(msg) > 2 and msg[2]:
                log_error(msg[1], detail=msg[2])
            continue
        if kind == "blocked":
            invalidate_capture()
            ov.set_status(msg[1], "warning")
            ov.log(msg[1])
            continue
        if kind == "paused":  # 子进程确认已暂停
            ov.set_capture(False)
            continue
        if kind == "resumed":  # 子进程重新开始采集
            ov.set_capture(True)
            continue
        if kind == "dead":  # 采集彻底停了（目标应用关了之类），这才是真的要清状态
            invalidate_capture()
            ov.set_capture(False, msg[1])
            ov.log(msg[1])
            # 采集子进程是整个产品最可能「安静地停掉」的一环：不落盘的话，
            # 用户第二天只会说「它昨天还好好的」，日志里却一条线索都没有。
            log_error(f"采集子进程停了：{msg[1]}")
            if child is not None:  # 子进程已经不干活了，收掉引用，下次打开开关重开一个
                stop_worker()
            if state.get("want_capture"):
                arm_revive(msg[1])
            continue
        if kind == "rescan":  # 开/恢复采集：子进程把当前窗口可见的记录全量发来 → 并进累计历史
            _, title, rows, area = msg[:4]
            direction = msg[4] if len(msg) > 4 else "older"
            state["area"] = area
            state["chat"] = title
            ov.set_chat(title)  # 点采集立刻显示当前会话，不等下一条消息
            chat = chat_of(title)
            old = list(chat["history"])
            merged = merge_transcript(old, rows, unmatched=direction)
            added = len(merged) - len(old)
            chat["history"] = deque(merged, maxlen=60)
            chat["rev"] += 1
            if title == ov.current_chat():
                ov.invalidate_replies()
            if rows:
                set_session_state("ready", title)
                ov.set_status(f"已读取当前窗口 {len(rows)} 条记录" +
                              (f"，累计 {added} 条新内容" if added > 0 else "（与已有记录重合）"), "success")
            elif (state["app"] or settings.target_app()) == profiles.TT:
                set_session_state("phone_only", title)
                ov.set_status("TT 电脑端没有可读消息；可点「从手机粘贴并分析」", "idle")
            else:
                set_session_state("empty", title)
                ov.set_status("已连接当前会话，但这一屏没有可读文字；可等新消息或补一段记录", "idle")
            continue
        if kind == "media":  # 图片/表情包：没有文字可识别，只提示，不自动猜内容
            _, title, area = msg
            state["area"] = area
            if title == ov.current_chat():
                if not chat_of(title)["history"]:
                    set_session_state("media", title)
                ov.set_status("对方发来图片或表情，未识别到文字；可点“补一段记录并分析”补一句")
            ov.log(f"图片/表情：{title}")
            continue
        _, title, new, area = msg
        state["area"] = area
        chat = chat_of(title)
        chat["rev"] += 1  # 这个会话有新消息了，它在跑的分析作废
        if title == ov.current_chat():  # 看的是别的会话就别把人家的候选划掉
            ov.invalidate_replies()
        for who, text in new:
            if any(w == who and similar(t, text) for w, t in chat["history"]):
                continue  # 抖动重复上报 / 重扫后的增量兜底：同一条只进一次
            chat["history"].append((who, text))
            ov.log_message(who, text, chat=title)
        if new:
            set_session_state("ready", title)
        if new[-1][0] == "her":  # 只有对方最新说话才值得分析
            msgs = list(chat["history"])
            if not settings.auto_analyze():
                ov.set_status("已读取新消息，点“核对原文并分析”")
            elif state["busy"]:
                state["rerun"] = (title, msgs)
                ov.set_busy(True)
            else:
                # 聊天常连发两三条，OCR 也会分两帧上报。等 1.2 秒合并，
                # 避免先拿半句话生成一次、下一条又重跑一次。
                state["pending"] = (title, msgs, time.monotonic())
                ov.set_busy(True)
                ov.set_status("收到新消息，正在确认完整内容…", "busy")
        else:
            state["rerun"] = None
            state["pending"] = None
            ov.set_busy(False)
            ov.set_status("你已回复，等待对方的新消息")


def tick():
    try:
        drain()
        if state.get("paused"):
            # 专注时段：到点自己接上；没到点就只刷新倒计时（文案没变时不重画）
            if focus.expired(time.time(), state["pause_until"]):
                resume_pause(auto=True)
            else:
                ov.set_pause_remaining(time.time())
        if revive.due(time.monotonic()):
            revive_once()
        pending = state["pending"]
        if pending and not state["busy"] and not state["reviewing"]:
            title, msgs, seen_at = pending
            if not settings.auto_analyze():
                state["pending"] = None
                ov.set_busy(False)
            elif time.monotonic() - seen_at >= 1.2:
                state["pending"] = None
                if title == state["chat"]:
                    start_analyze(title, msgs, interactive=False)
                else:
                    ov.set_busy(False)
        while not extras.empty():
            msg = extras.get()
            kind, payload, title, revision, epoch = msg[:5]
            code = msg[5] if len(msg) > 5 else ""
            if epoch != state["epoch"]:
                continue
            if title != state["chat"] or title != ov.current_chat() or revision != chat_of(title)["rev"]:
                continue
            if kind == "error":
                # 和「分析失败」共用三个出口：要改设置的去设置，能重试的给重试，其余说清原因。
                where, section = failure_kind(code)
                if where == "setup":
                    ov.set_status(_plain(payload), "warning")
                    ov.show_setup_needed(section)
                else:
                    ov.set_status("操作失败：" + payload, "warning")
            elif kind == "details":
                ov.show_details(payload)
                ov.set_status("详细分析已生成", "success")
            elif kind == "explain":
                ov.show_details(payload, "回复理由与代价")
                ov.set_status("回复理由已生成", "success")
            else:
                result = chat_of(title)["result"]
                if result:
                    candidates, scores = payload
                    # 改写过口吻的候选是新的句子，旧的理由和代价已经对不上了：清掉，
                    # 让卡片退回「问一次模型」，总比拿上一版的说明糊弄人强。
                    updated = {**result, "candidates": candidates, "scores": scores,
                               "candidate_notes": [],
                               "best_index": max(range(len(scores)), key=scores.__getitem__) if scores else 0}
                    chat_of(title)["result"] = updated
                    ov.show(updated)
        while not results.empty():
            msg = results.get()
            kind, r, title, revision, epoch = msg[:5]
            token = msg[5] if len(msg) > 5 else None
            code = msg[6] if len(msg) > 6 else ""
            if epoch != state["epoch"]:
                continue
            # 属于别的（旧的/已被用户停掉的）那一轮：直接丢，别去动当前这轮的状态
            if token is not None and token is not state["run_token"]:
                continue
            if kind == "stage":
                if title == state["chat"] and revision == chat_of(title)["rev"]:
                    ov.set_stage(r)
                continue
            state["busy"] = False
            state["run_token"] = None
            if state["rerun"]:  # 分析期间又来了新消息，接着跑最新的
                (t, msgs), state["rerun"] = state["rerun"], None
                start_analyze(t, msgs, interactive=not settings.auto_analyze())
                continue
            if kind == "stopped":
                ov.set_busy(False)
                ov.set_status(r, "idle")
                continue
            if revision != chat_of(title)["rev"]:  # 这个会话后来又说话了，这份结果过期了
                ov.set_busy(False)
                continue
            if kind == "ok":
                chat_of(title)["result"] = r  # 先存着；正看着这个会话才立刻贴上去
                if title == ov.current_chat():
                    ov.show(r)
                else:
                    # 分析期间用户切去看别的会话了：结果收着，但得告诉他「哪一条好了」，
                    # 否则这一轮就像什么都没发生过。
                    ov.set_busy(False)
                # 窗口在托盘/后台时，这是用户唯一能知道「已经有建议了」的线索
                ov.notify_ready(len(r.get("candidates") or []), title)
            else:
                ov.set_busy(False)
                kind_of_failure, section = failure_kind(code)
                if kind_of_failure == "setup":
                    # 改设置才能修：别给重试按钮，直接把他送到该改的那一栏
                    ov.set_status(_plain(r), "warning")
                    ov.show_setup_needed(section)
                elif kind_of_failure == "data":
                    # 这批记录本身分析不了，重跑同一批还是同一句
                    ov.set_status(f"{_plain(r)}；换一段记录，或等对方再说一句再试。", "warning")
                else:
                    ov.set_status(f"{r}；可点「重试」，或等新消息再试。", "error", retryable=True)
                ov.log(r)
                if title == ov.current_chat():
                    ov.notify_failure(r)
    except Exception:
        traceback.print_exc()  # 一帧出错不退出
    ov.after(50, tick)


if __name__ == "__main__":  # Windows 的 spawn 会让子进程重新执行本文件，没这行就无限套娃开进程
    multiprocessing.freeze_support()  # 打包成 exe 后 spawn 出来的子进程会重跑一遍 exe，没这行就无限弹界面
    # 不要在这里调 SetProcessDPIAware()：Qt 6 会在 QApplication 初始化时设 per-monitor v2，
    # 先设成 system-aware 会让 Qt 的调用返回“拒绝访问”，并在高 DPI 下让界面发虚。
    # 采集子进程仍在 app/worker.py 里单独设置，互不影响。
    # 任务栏归组：不声明 AppUserModelID 时，源码运行的窗口会被并进「Python」那一组，
    # 图标是 Python 的、右键菜单也没有自己的程序名。必须在建窗口之前设。
    icon.set_app_id()
    # 只允许一个实例：两个悬浮窗会抢同一个窗口做采集，还会同时往 config.json 写。
    # 第二次双击时把已有窗口叫到前面，然后安静退出——不弹错误框吓用户。
    _instance = single.acquire()
    if _instance is None:
        single.activate_existing()
        raise SystemExit(0)
    # 清掉旧判断服务留下的配置键和 Key 槽；再启动界面，避免旧状态干扰本轮读取。
    broken = settings.repair_config()  # config.json 被写坏时先备份一份，读到的就都是默认值
    settings.purge_legacy()
    q = multiprocessing.Queue()
    ov = Overlay(on_fill=fill_reply, on_toggle_capture=on_toggle_capture,
                 on_toggle_debug=set_debug,
                 on_manual_analyze=manual_analyze,
                 on_retry=manual_retry,
                 on_rescan=rescan_now,
                 on_cancel=cancel_analyze,
                 on_clear_chat=clear_chat_history,
                 on_details=lambda: _on_extra("details"),
                 on_rewrite=lambda: _on_extra("rewrite"),
                 on_settings_saved=on_settings_saved,
                 on_explain=lambda index: _on_extra("explain", index),
                 result_of=lambda t: chat_of(t).get("result"),
                 probes=probes,
                 on_pause=pause_for,
                 on_resume=resume_pause,
                 on_calibrate=calibrate_fill,
                 on_quit=quit_app)
    child = dbg = None
    state["app"] = settings.target_app()
    try:
        state["hwnd"] = find_app_hwnd(state["app"])
    except RuntimeError:
        ov.set_capture(False, f"未找到{profiles.app_name(state['app'])}窗口，打开后再开启采集")
        arm_revive()  # 先开助手、后开聊天软件是很常见的顺序：等它出现，别让用户再点一次
    else:
        child = spawn_worker(True)
        state["want_capture"] = True
    if settings.debug_view():  # 上次开着就直接开回来
        set_debug(True)
    if broken:
        # 设置被写坏这件事必须说出来：不说的话用户只会觉得「我的配置怎么全没了」，
        # 而且下一轮保存就把坏文件盖掉了。告诉他备份叫什么名字，还能自己捞回来。
        name = os.path.basename(str(broken))
        ov.set_status(f"设置文件读不出来，已备份为 {name} 并恢复默认；模型密钥需要重新填写", "warning")
        ov.log(f"[配置] 原文件已备份：{broken}")
        log_error(f"config.json 损坏，已备份到 {broken}")
    if not settings.has_strategy_key():
        if not broken:  # 损坏时上面那行更具体，别再盖成一句「请先配置模型」
            ov.set_status("请先在设置中配置模型", "warning")
            ov.show_setup_needed(2)
        ov.after(0, ov.open_settings)
    ov.after(50, tick)
    try:
        ov.run()
    finally:
        if child is not None:
            if state.get("worker_stop") is not None:
                state["worker_stop"].set()  # 先请子进程自己退，退不掉就 terminate
            child.join(timeout=1.5)
            if child.is_alive():
                child.terminate()
