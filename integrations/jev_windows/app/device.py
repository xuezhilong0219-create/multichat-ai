# -*- coding: utf-8 -*-
"""屏幕几何与悬浮窗落点。

纯函数，不 import Qt：tests/ 里没有任何 Qt 依赖，多显示器/缩放的摆放逻辑必须能离线单测。
调用方把 Qt 的 QScreen 几何转成 (x, y, w, h) 元组传进来，这里只算数。
"""
from __future__ import annotations

MARGIN = 20   # 距屏幕左右边缘
TOP = 24      # 距屏幕顶边
MIN_VISIBLE = 0.6  # 记住的位置至少要有这么大比例落在某块屏上，否则视为失效
MIN_W, MIN_H = 320, 360


def _w(rect) -> int:
    return int(rect[2])


def _h(rect) -> int:
    return int(rect[3])


def intersection(a, b) -> int:
    """两块矩形的重叠面积。"""
    left = max(a[0], b[0])
    top = max(a[1], b[1])
    right = min(a[0] + _w(a), b[0] + _w(b))
    bottom = min(a[1] + _h(a), b[1] + _h(b))
    if right <= left or bottom <= top:
        return 0
    return (right - left) * (bottom - top)


def overlap_ratio(rect, areas) -> float:
    """rect 有多少比例落在 areas 里（0~1）。"""
    box = _w(rect) * _h(rect)
    if box <= 0 or not areas:
        return 0.0
    covered = sum(intersection(rect, area) for area in areas)
    return min(1.0, covered / box)


def screen_of(areas, point):
    """point 落在哪块屏里；都没命中返回 None。"""
    x, y = point
    for index, area in enumerate(areas):
        if area[0] <= x < area[0] + _w(area) and area[1] <= y < area[1] + _h(area):
            return index
    return None


def index_by_name(names, name) -> int | None:
    """按屏幕设备名（`\\\\.\\DISPLAY1`）找下标；名字为空/没命中返回 None。

    为什么需要它：混合缩放（笔记本 150% + 外接 100%）下，物理像素和 Qt 逻辑坐标
    不是同一个倍数的换算关系——每块屏的倍率不同、原点也不同，任何「猜一个 scale」
    的做法都会在某些摆位下把窗口送到另一块屏。设备名是唯一不会算错的锚点。
    比较时忽略大小写与首尾空白：Win32 给的写法在不同系统版本上并不完全一致。
    """
    wanted = str(name or "").strip().lower()
    if not wanted:
        return None
    for index, item in enumerate(names or []):
        if str(item or "").strip().lower() == wanted:
            return index
    return None


def nearest(areas, rect):
    """离 rect 最近的一块屏：先比重叠面积，都比不出来就比中心距离。"""
    if not areas:
        return 0
    best, best_score = 0, -1
    for index, area in enumerate(areas):
        score = intersection(rect, area)
        if score > best_score:
            best, best_score = index, score
    if best_score > 0:
        return best
    cx, cy = rect[0] + _w(rect) // 2, rect[1] + _h(rect) // 2
    best, best_dist = 0, None
    for index, area in enumerate(areas):
        ax, ay = area[0] + _w(area) // 2, area[1] + _h(area) // 2
        dist = (cx - ax) ** 2 + (cy - ay) ** 2
        if best_dist is None or dist < best_dist:
            best, best_dist = index, dist
    return best


SCALES = (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0)  # Windows 显示设置里能选到的常见缩放


def edges_to_rect(rect):
    """把 (左, 上, 右, 下) 折成 (x, y, 宽, 高)。

    采集子进程用 DwmGetWindowAttribute 给的是**边界**，不是宽高——
    直接当宽高用在 1.5 倍缩放下会同时错位和撑大，落点看起来"飘"。
    """
    if not rect or len(rect) < 4:
        return None
    left, top, right, bottom = (int(v) for v in rect[:4])
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def from_physical(rect, scale):
    """把物理像素矩形折算成 Qt 逻辑坐标（Qt 的 move/resize 吃的是逻辑像素）。"""
    if not rect or len(rect) < 4:
        return None
    try:
        factor = float(scale or 1.0)
    except (TypeError, ValueError):
        factor = 1.0
    if factor <= 0:
        factor = 1.0
    left, top = int(rect[0]), int(rect[1])
    right, bottom = left + max(1, int(rect[2])), top + max(1, int(rect[3]))
    if factor == 1.0:
        return left, top, right - left, bottom - top
    scaled = (int(round(left / factor)), int(round(top / factor)),
              int(round(right / factor)), int(round(bottom / factor)))
    return scaled[0], scaled[1], max(1, scaled[2] - scaled[0]), max(1, scaled[3] - scaled[1])


def _centre(rect):
    return rect[0] + _w(rect) // 2, rect[1] + _h(rect) // 2


def fit_target(areas, edges, *, scales=SCALES):
    """把采集进程给的物理边界换成"能落在已知屏幕上"的逻辑矩形。

    显示器缩放 100% 时原样返回；150%/200% 时物理像素比逻辑坐标大，
    不折算就会把窗口摆到屏幕外（用户看到的是"跟随位置偏了一半"）。

    判定办法不用去问系统要 DPI（跨进程还会撞上 DPI 虚拟化），
    而是挨个常见缩放试：哪个折算结果的中心落在某块屏上就用哪个。
    都不命中就退回重叠面积最大的那个——总比直接放弃治疗好。
    """
    box = edges_to_rect(edges)
    if box is None:
        return None
    if not areas:
        return box
    if screen_of(areas, _centre(box)) is not None:
        return box
    best, best_score = box, -1
    for scale in scales:
        candidate = from_physical(box, scale)
        if candidate is None:
            continue
        if screen_of(areas, _centre(candidate)) is not None:
            return candidate
        score = sum(intersection(candidate, area) for area in areas)
        if score > best_score:
            best, best_score = candidate, score
    return best


def clamp(rect, areas):
    """把矩形挪回某块屏的可视范围里；比屏幕还大就先缩到屏幕内。"""
    if not areas:
        return tuple(int(v) for v in rect)
    index = nearest(areas, rect)
    area = areas[index]
    width = max(MIN_W // 2, min(_w(rect), _w(area)))
    height = max(MIN_H // 2, min(_h(rect), _h(area)))
    x = min(max(int(rect[0]), area[0]), area[0] + _w(area) - width)
    y = min(max(int(rect[1]), area[1]), area[1] + _h(area) - height)
    return x, y, width, height


def place(areas, size, *, saved=None, anchor=None, primary=0, margin=MARGIN, top=TOP):
    """算出窗口该落在哪。

    saved  —— 上次记住的位置；仍落在某块屏上（覆盖 >= MIN_VISIBLE）就沿用，否则丢弃。
    anchor —— 目标应用窗口的矩形；用它的中心决定去哪块屏（用户注意力在哪块屏就跟到哪块）。
    primary—— anchor 和 saved 都没有时用的主屏下标。

    返回 (x, y, w, h)。多显示器最常见的事故是「记住的位置在当前屏幕配置下不可见」，
    所以任何一条路径最后都过一遍 clamp()。
    """
    if not areas:
        return int(size[0]), int(size[1]), int(size[0]), int(size[1])
    width = max(MIN_W, int(size[0]))
    height = max(MIN_H, int(size[1]))
    if saved and len(saved) >= 4 and overlap_ratio(saved, areas) >= MIN_VISIBLE:
        return clamp(tuple(int(v) for v in saved[:4]), areas)
    index = primary
    if anchor and len(anchor) >= 4:
        hit = screen_of(areas, (int(anchor[0]) + _w(anchor) // 2,
                                int(anchor[1]) + _h(anchor) // 2))
        index = nearest(areas, tuple(int(v) for v in anchor[:4])) if hit is None else hit
    index = min(max(index, 0), len(areas) - 1)
    area = areas[index]
    width = max(MIN_W, min(width, _w(area) - 2 * margin))
    height = max(MIN_H, min(height, _h(area) - 2 * top))
    x = area[0] + _w(area) - width - margin
    y = area[1] + top
    return clamp((x, y, width, height), areas)
