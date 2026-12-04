# -*- coding: utf-8 -*-
"""填入之后，确认那句话真的到了输入框里。

为什么需要这一层：填入靠的是「窗口像素坐标 + 点击 + 粘贴」，而目标应用（尤其 TT 的
Flutter 自绘输入框）在最大化、换缩放、换布局时坐标会漂。以前「漂了」的后果是静默的：
界面说「已尝试填入」，输入框里其实是空的、或者还是上一句旧草稿——用户一回车就把旧话
发出去了。这是整个产品唯一会直接影响真实聊天的动作，必须可验证。

做法特意选最朴素的一种：

- **不 OCR**：不认字就不会认错字。只比较「填入前后输入框那一块像素有没有变」。
- **不删任何东西**：判定「没变化」时绝不替用户清空输入框（万一只是同一句重复、或者
  窗口被遮挡导致没拍到），只把候选转存剪贴板并明确提示「先看一眼再发」。
- **纯函数可测**：坐标折算、差异比例、判定阈值都不碰屏幕，屏幕上那一步只有 `sample`。

调用点在 `app/fill.py::fill()`：点完输入框、粘贴之前记一次，粘贴之后等 0.15 秒再记一次。
"""
import numpy as np

BAND_HALF = 42      # 输入框纵向半高：一行文字的输入框大约 40–60px，42 能盖住光标行
MIN_RATIO = 0.006   # 变化像素占比低于 0.6% 视为「没变化」：光标闪烁约 0.07%，远低于它
MIN_SIDE = 40       # 太窄的取样框没有统计意义，两边各撑到 120px
TOL = 12            # 单像素灰度差小于它算「没变」：抗 JPEG 噪声与亚像素抖动


class Unconfirmed(RuntimeError):
    """粘贴执行了，但没能确认文字进了输入框。单独一类，因为处理方式和「填入失败」不同：
    这里不报错给用户看错误码，只把候选转存剪贴板并提醒先看一眼再发送。"""


def _clip(v, low, high):
    return int(max(low, min(high, v)))


def plan(rect, area, point, half=BAND_HALF):
    """算出两个取样框（屏幕坐标）：输入框行内的一条窄带，和整个输入区的大块。

    `area` 是采集给的消息区 `(x0, y0, x1, y1, ..., frame_w, frame_h)`，帧坐标；
    输入框和消息区同属一个聊天面板，所以横向直接用消息区的左右缘折算到屏幕。
    窄带先看；窄带没变化再看大块——多行草稿的末行可能不在窄带里，不能因此误判成「没填」。
    """
    left, top, right, bottom = (int(v) for v in rect[:4])
    x0, x1 = float(area[0]), float(area[2])
    frame_w = float(area[6]) if len(area) >= 8 else 0.0
    frame_h = float(area[7]) if len(area) >= 8 else 0.0
    width, height = right - left, bottom - top
    kx = width / frame_w if frame_w > 0 else 1.0
    ky = height / frame_h if frame_h > 0 else 1.0
    cx, cy = int(point[0]), int(point[1])

    band_l = int(left + x0 * kx) + 2
    band_r = int(left + x1 * kx) - 2
    if band_r - band_l < MIN_SIDE:
        band_l, band_r = cx - 120, cx + 120
    band_l = _clip(band_l, left, right - 2)
    band_r = _clip(band_r, band_l + 2, right)

    narrow = (band_l, _clip(cy - half, top, bottom - 2), band_r, _clip(cy + half, top + 2, bottom))
    wide_top = int(top + float(area[3]) * ky) + 2
    if wide_top >= bottom - 4:  # 消息区几乎占满窗口（不太可能）：退回点击点上下各两倍半高
        wide_top = _clip(cy - 2 * half, top, bottom - 4)
    wide = (band_l, wide_top, band_r, bottom - 1)
    return narrow, wide


def sample(box):
    """截一块屏，返回灰度数组；截不到（锁屏、远程桌面断开、权限不足）就返回 None。"""
    from PIL import ImageGrab

    left, top, right, bottom = (int(v) for v in box)
    if right - left < 2 or bottom - top < 2:
        return None
    try:
        shot = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
        return np.asarray(shot.convert("L"), dtype=np.int16)
    except Exception:
        return None


def union(boxes):
    """两框合成一个外接框：一次截图就够，窄带和大块各自再切出来。

    为什么在乎这一下：单次 ImageGrab 实测 60ms 左右，拍四次就是 260ms，
    全部挂在「用户点了填入、正在等」这段时间里；合成一次只剩两拍。
    """
    left = min(int(b[0]) for b in boxes)
    top = min(int(b[1]) for b in boxes)
    right = max(int(b[2]) for b in boxes)
    bottom = max(int(b[3]) for b in boxes)
    return (left, top, right, bottom)


def crop(img, box, outer):
    """从 outer 那张图里切出 box 这一块；切不出来返回 None（上层会按「没拍到」处理）。"""
    if img is None:
        return None
    left, top = int(outer[0]), int(outer[1])
    x0, y0 = int(box[0]) - left, int(box[1]) - top
    x1, y1 = int(box[2]) - left, int(box[3]) - top
    if x0 < 0 or y0 < 0 or x1 > img.shape[1] or y1 > img.shape[0] or x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return img[y0:y1, x0:x1]


def changed_ratio(before, after, tol=TOL):
    """两块同尺寸灰度图里「变了」的像素占比。尺寸不一致按 0 处理（说明窗口布局变了）。"""
    if before is None or after is None:
        return None
    if before.shape != after.shape:
        return 0.0
    diff = np.abs(before - after)
    return float((diff > tol).mean())


def flat(img):
    """整块几乎一个颜色：锁屏、窗口被全黑遮挡、截图拿成空白时都是这样，判不了就别判。"""
    if img is None:
        return True
    return bool(img.size == 0 or float(img.std()) < 3.0)


def judge(before, after, narrow_ratio=None, wide_ratio=None, min_ratio=MIN_RATIO):
    """判定：filled / unchanged / unknown。

    `narrow_ratio` / `wide_ratio` 可传入已算好的值（测试与日志复用），否则由 before/after 现算。
    """
    before_narrow, before_wide = (before + [None, None])[:2]
    after_narrow, after_wide = (after + [None, None])[:2]
    nr = changed_ratio(before_narrow, after_narrow) if narrow_ratio is None else narrow_ratio
    wr = changed_ratio(before_wide, after_wide) if wide_ratio is None else wide_ratio
    ratios = [r for r in (nr, wr) if r is not None]

    if not ratios:  # 一张都没截到：不猜，交给上层说「没确认到」
        return {"state": "unknown", "narrow": nr, "wide": wr}
    if flat(after_narrow) and flat(after_wide):  # 截到的是一片死色：屏幕被挡/锁屏，不判
        return {"state": "unknown", "narrow": nr, "wide": wr}
    if max(ratios) >= min_ratio:
        return {"state": "filled", "narrow": nr, "wide": wr}
    return {"state": "unchanged", "narrow": nr, "wide": wr}


class NotLive(RuntimeError):
    """这条候选不属于当前采集的会话：不是故障，只是不能往这个输入框里填。

    以前这种情况一律报「会话已切换」，用户会以为是自己点错了。其实「在看别的会话的记录、
    顺手分析一下」是很正常的操作；填入只对当前会话成立，复制永远可用。
    """

    def __init__(self, chat, app_name="聊天应用"):
        self.chat = chat or ""
        super().__init__(f"候选属于「{self.chat}」，不是当前{app_name}会话" if self.chat
                         else f"候选不属于当前{app_name}会话")

