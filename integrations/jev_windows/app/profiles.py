# -*- coding: utf-8 -*-
"""目标聊天应用档案：窗口筛选、说话人气泡判定、填入锚点的纯逻辑。不碰 win32，CI 可离线测试。
颜色阈值按真实客户端标定（微信 4.0 / QQNT 9.x，100% DPI）；调参先改这里的数字。"""
from __future__ import annotations

WECHAT, QQ, TT = "wechat", "qq", "tt"
TARGET_APPS = (WECHAT, QQ, TT)

APP_NAMES = {WECHAT: "微信", QQ: "QQ", TT: "TT语音"}

# 我方气泡的饱和度下限：QQ 默认蓝泡 ~237、金黄主题 ~150、深色主题品牌色也过；对方浅灰白泡 <25。
# 微信仍用绿色主导规则，不共用这个阈值。
_QQ_ME_CHROMA = 60
_TT_ME_CHROMA = 50  # TT 深色输入区/灰泡 chroma ~10；自己发出去的青蓝泡 ~70 以上

# 消息区下缘（y1）往下多少像素是输入框文字区，填草稿点这里。
# QQ 实测：输入区上边线（含边界线）下面 17~40px 是表情/截图/文件那一排图标，78 落在图标下方的大块打字区
# TT：消息区下缘就是输入框上边线，40 落在占位文字上方的可编辑区
FILL_DROP = {WECHAT: 40, QQ: 78, TT: 30}
FILL_SIDE = 60  # 输入框文字区从消息区左缘往里多少像素（两边都靠左，避开表情/工具按钮）

# 上面两个数字是 100% 缩放、微信 4.0 / QQNT 9.x 标定出来的默认值。换了缩放比例、换了客户端版本，
# 输入框位置会漂；用户可以在设置页「填入位置校准」里用当前鼠标位置覆盖掉，存进 config.json。
# 上限 400：再大就落不进聊天窗口了，一定是标错了。
OFFSET_LIMIT = 400


def default_offset(app: str) -> tuple[int, int]:
    """某个应用没校准过时的 (side, drop)。"""
    return FILL_SIDE, FILL_DROP.get(app, FILL_DROP[WECHAT])


def clamp_offset(offset):
    """把外部传进来的偏移收成 0~OFFSET_LIMIT 的整数二元组；不合法返回 None（回默认值）。"""
    if not offset or len(offset) != 2:
        return None
    try:
        side, drop = int(offset[0]), int(offset[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= side <= OFFSET_LIMIT and 0 <= drop <= OFFSET_LIMIT):
        return None
    return side, drop

# 灰字框的底色与面板底色的容差：群聊发言人名字靠这个判定「印在面板底色上」。
# 微信 6（现状）；QQ 皮肤整窗渐变，名字所在的左侧和采样用的右侧底色差 ~14，用 6 会把群里发言人全滤掉。
# TT 的聊天面板和联系人栏是两块相近的深色面板，给 10 防止把面板底色误当成气泡。
_PANE_TOL = {WECHAT: 6, QQ: 20, TT: 10}


def on_pane(app: str, box_bg, pane_bg) -> bool:
    return sum(abs(int(box_bg[i]) - int(pane_bg[i])) for i in range(3)) <= _PANE_TOL.get(app, _PANE_TOL[WECHAT])


def app_name(app: str) -> str:
    return APP_NAMES.get(app, APP_NAMES[WECHAT])


def window_error(app: str) -> str:
    if app == QQ:
        return "没找到 QQ 的可见窗口，把 QQ 主面板打开再试"
    if app == TT:
        return "没找到 TTVoice.exe 的完整主窗口，把 TT语音从托盘恢复并打开聊天再试"
    return "没找到 Weixin.exe / WeChat.exe 的可见窗口，微信开着吗？"


def pick_window(app: str, candidates: list[dict]):
    """按应用规则挑窗口，没有返回 None。candidates 只收可见顶层窗口，键：hwnd/exe/cls/title/area。
    QQ：可见的 qq.exe Chrome_WidgetWin_1（Electron）里挑最大；微信：标题「微信」优先，否则第一个。
    TT：TTVoice.exe 的 Flutter 主窗口（FLUTTER_RUNNER_WIN32_WINDOW）里挑最大，排除托盘窗。"""
    if app == QQ:
        windows = [c for c in candidates if c["exe"] == "qq.exe" and c["cls"] == "Chrome_WidgetWin_1"]
        return max(windows, key=lambda c: c["area"])["hwnd"] if windows else None
    if app == TT:
        windows = [c for c in candidates
                   if c["exe"] == "ttvoice.exe" and c["cls"] == "FLUTTER_RUNNER_WIN32_WINDOW"]
        return max(windows, key=lambda c: c["area"])["hwnd"] if windows else None
    windows = [c for c in candidates if c["exe"] in ("weixin.exe", "wechat.exe")]
    if not windows:
        return None
    return next((c["hwnd"] for c in windows if c["title"] == "微信"), windows[0]["hwnd"])


def _chroma(bg) -> int:
    r, g, b = int(bg[0]), int(bg[1]), int(bg[2])
    return max(r, g, b) - min(r, g, b)


def classify_bubble(app: str, bg, diff_max: float) -> str:
    """气泡底色 + 文字对底色的最大对比度 → me / her / gray。
    微信：绿色主导 = me（现状规则，不动）；QQ/TT：高饱和度 = me（主题无关）。
    非 me 里摘要算 her，灰字/时间戳（对比度低）算 gray。"""
    r, g, b = int(bg[0]), int(bg[1]), int(bg[2])
    if app == QQ:
        me = _chroma(bg) >= _QQ_ME_CHROMA
    elif app == TT:
        me = _chroma(bg) >= _TT_ME_CHROMA
    else:
        me = g > r + 40 and g > b + 40
    if me:
        return "me"
    return "her" if diff_max >= 150 else "gray"


def looks_like_text_region(app: str, bg, mode_frac: float) -> bool:
    """OCR 框里的字是不是落在「平底色」上（否则是头像/照片/表情包里的字，要丢掉）。
    微信：众数颜色占比 >= 45%（现状）。QQ：短句密排把金黄气泡的占比压到 0.2 出头，光看占比会误杀，
    所以高饱和底色（chroma 达标）放宽到 >= 15%；中性底色（照片里的浅色区域）仍按 45% 卡。
    TT：深色界面里自己发出去的青蓝泡也是短句密排，按同样规则放宽；灰色对方泡仍按 45%。"""
    if mode_frac >= 0.45:
        return True
    if app == QQ and mode_frac >= 0.15 and _chroma(bg) >= _QQ_ME_CHROMA:
        return True
    return app == TT and mode_frac >= 0.15 and _chroma(bg) >= _TT_ME_CHROMA


_TT_NOTICES = ("当前暂不支持查看此消息", "请在手机端查看", "TT语音倡导绿色互动")
_TT_SYSTEM = ("我关注了你", "关注了你，让我们成为玩伴", "撤回了一条消息", "以下为新消息", "对方正在输入")


def is_platform_notice(app: str, text: str) -> bool:
    """TT PC 会把手机端专属消息渲染成一条浅字气泡，颜色上像「对方」但其实是平台提示，不能进对话。"""
    text = str(text).strip()
    return app == TT and any(part in text for part in _TT_NOTICES)


def is_system_notice(app: str, text: str) -> bool:
    """TT 的关注提示、撤回提示、送达状态不是聊天内容；尤其「送达」只有两个字，容易被当成对方回复。"""
    text = str(text).strip()
    if app != TT:
        return False
    if text in ("送达", "已送达", "已读"):
        return True
    return any(part in text for part in _TT_SYSTEM)


def fill_point(area, app: str, offset=None) -> tuple[int, int]:
    """消息区 (x0, y0, x1, y1) → 输入框文字区点击坐标（窗口坐标系内）。

    offset 是用户校准过的 (side, drop)，不传/不合法就用默认值。
    """
    x0, _, _, y1 = area[:4]
    side, drop = clamp_offset(offset) or default_offset(app)
    return x0 + side, y1 + drop
