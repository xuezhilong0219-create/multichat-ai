# -*- coding: utf-8 -*-
"""找目标聊天窗口（微信 / QQNT / TT语音）+ Windows Graphics Capture 盯着它 + 从帧里定位消息区。帧全程内存，绝不落盘。"""
import ctypes
import ctypes.wintypes as wt
import os
import time

import numpy as np

from app import profiles

u32 = ctypes.windll.user32


def find_app_hwnd(app="wechat"):
    """枚举可见顶层窗口，交给 profiles.pick_window 按应用规则挑：
    微信 = Weixin.exe/WeChat.exe 里标题「微信」的（主窗口），没有就取第一个（同进程还有 'Weixin'（工具窗）、
    '图片和视频'（看图窗）等，面积可能更大，所以不能按面积挑）；
    QQ = qq.exe 的 Electron 窗口（Chrome_WidgetWin_1）里挑最大的——QQNT 是多进程，同进程还有一堆 0 尺寸
    和弹层窗口，全靠可见性 + 类名过滤；TT = TTVoice.exe 的 Flutter 主窗口（排除托盘窗）。没有可用窗口时抛 RuntimeError。"""
    k32 = ctypes.windll.kernel32
    found = []

    def exe_of(pid):
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint(1024)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        k32.CloseHandle(h)
        return os.path.basename(buf.value).lower() if ok else ""

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = exe_of(pid.value)
        if exe not in ("weixin.exe", "wechat.exe", "qq.exe", "ttvoice.exe"):
            return True
        title = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, title, 256)
        cls = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, cls, 256)
        rect = wt.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(rect))
        found.append({"hwnd": hwnd, "exe": exe, "cls": cls.value, "title": title.value,
                      "area": (rect.right - rect.left) * (rect.bottom - rect.top)})
        return True

    u32.EnumWindows(cb, 0)
    hwnd = profiles.pick_window(app, found)
    if hwnd is None:
        raise RuntimeError(profiles.window_error(app))
    return hwnd


def window_rect(hwnd):
    """目标窗口在屏幕上的位置（含边框）。拿不到就返回 None，调用方当没有处理。

    用 DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS) 而不是 GetWindowRect：
    后者在 Windows 10/11 上会把看不见的阴影边框算进去，挪屏判断会偏几像素。
    """
    rect = wt.RECT()
    try:
        ok = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect))
        if ok == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        pass
    try:
        if ctypes.windll.user32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rect)):
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        pass
    return None


def monitor_name(hwnd):
    """目标窗口在哪块显示器上：返回设备名（`\\\\.\\DISPLAY1`），拿不到返回空串。

    为什么不拿坐标折算：笔记本 150% + 外接 100% 时，各屏倍率和原点都不同，
    物理像素除以一个倍率只对其中一块屏成立；猜错的那次会把悬浮窗甩到另一块屏上。
    MonitorFromWindow + 设备名是系统给的确定答案，且和 Qt 的 QScreen.name() 同一套写法。
    """
    try:
        hmon = u32.MonitorFromWindow(wt.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST：窗口被挪到屏幕外也能给出最近的
        if not hmon:
            return ""

        class _MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT),
                        ("rcWork", wt.RECT), ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]

        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if not u32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return ""
        return str(info.szDevice or "")
    except Exception:  # 远程会话/奇怪的多屏驱动：宁可不跟随，也不要抛到采集循环里
        return ""


def unminimize(hwnd):
    """Windows 不渲染最小化的窗口，什么截图法都拿不到画面。发现被最小化就无激活还原，再压到所有窗口最底下——
    看着跟收起来一样，但 DWM 继续画。不抢焦点、不动大小位置。返回是否动了手。"""
    if not u32.IsIconic(hwnd):
        return False
    u32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
    u32.SetWindowPos(hwnd, 1, 0, 0, 0, 0, 0x13)  # HWND_BOTTOM, SWP_NOSIZE|SWP_NOMOVE|SWP_NOACTIVATE
    return True


def chat_area(full, app="wechat"):
    """按应用分派定位消息区；认不出返回 None。"""
    if app == profiles.QQ:
        return chat_area_qq(full)
    if app == profiles.TT:
        return chat_area_tt(full)
    return chat_area_wechat(full)


def _wechat_input_top(full, x0, x1, y0, y1):
    """输入框顶边：优先找面板下半部最后一组整行亮度台阶。

    输入框上边线横跨几乎整个面板，圆角/主题色也不会消失；消息气泡只有局部边缘，
    占比低。找不到时返回 None，调用方再回退到分隔线算法。
    """
    band = full[y0:y1, x0:x1].astype(np.int16)
    if band.shape[0] < 80:
        return None
    diff = np.abs(band[1:] - band[:-1])
    edge = diff.mean(axis=(1, 2))
    frac = (diff.sum(-1) > 12).mean(axis=1)
    start = int(0.40 * (y1 - y0))
    strong = [i for i in range(start, len(edge)) if edge[i] >= 3 and frac[i] >= 0.80]
    if not strong:
        return None
    i = max(strong)
    while i - 1 >= start:
        # 上边线常常是「底色→线→白底」两三条边，中间隔着线本身的零梯度；
        # 往回找同一条线的上沿，不能把输入框上沿多算一行。
        step = next((n for n in (1, 2, 3)
                     if i - n >= start and edge[i - n] >= 2 and frac[i - n] >= 0.70), None)
        if step is None:
            break
        i -= step
    return y0 + i + 1


def looks_like_media(last, current, min_rows=80):
    """无文字帧里，消息区出现一大块新画面 → 大概率是图片/表情包。"""
    if last is None or current is None or last.shape != current.shape:
        return False
    changed = np.abs(current.astype(np.int16) - last.astype(np.int16)).mean(axis=2)
    rows = np.where((changed > 12).mean(axis=1) > 0.10)[0]
    return bool(len(rows) and rows[-1] - rows[0] >= min_rows)


def chat_area_wechat(full, header_h=60):
    """消息列表区 (x0, y_top, x1, y_in, 面板底色, y_pane)，全靠像素锚点，不写死坐标，深浅主题通用：
    - 面板底色 = 右半边最常见的颜色（抽样算，全量 np.unique 在 2560 宽的图上要半秒）
    - 面板左/右边界 = 第一/最后一根「底色占比 > 30%」的列（联系人列表是另一种底色，占比 0）
    - y_pane = 面板第一行；会话名就印在 y_pane~y_top 这条头部里（公告条也在里面）
    - 横向分隔线 = 整行单色且非底色；输入框顶 y_in = 面板 45% 高度以下第一根；
      公告条下面那根（有的话）= 消息区顶 y_top，没有就用 header_h
    认不出（窗口太小 / 拖到一半布局没铺好）返回 None。
    ponytail: 输入框拉高超过面板一半会认错；header_h 按 100% DPI 给的，缩放了按比例调。"""
    H, W = full.shape[:2]
    right = full[::8, W // 2::8].reshape(-1, 3)
    vals, cnt = np.unique(right, axis=0, return_counts=True)
    bg = vals[cnt.argmax()]
    isbg = np.abs(full.astype(int) - bg).sum(-1) <= 6
    col = isbg[H // 4: H * 3 // 4].mean(0)
    x0 = int(np.argmax(col > 0.3))
    x1 = W - int(np.argmax(col[::-1] > 0.3))
    row = isbg[:, x0:x1].mean(1)
    y0 = int(np.argmax(row > 0.9))
    y1 = H - int(np.argmax(row[::-1] > 0.9))
    band = full[y0:y1, x0:x1].astype(int)
    seps = y0 + np.where((band.std(axis=(1, 2)) < 4) & (row[y0:y1] < 0.1))[0]
    seps = [int(s) for i, s in enumerate(seps) if i == 0 or s - seps[i - 1] > 3]
    below = [s for s in seps if s > y0 + 0.45 * (y1 - y0)]
    y_in = below[0] if below else y1
    edge_top = _wechat_input_top(full, x0, x1, y0, y1)
    if edge_top is not None:
        y_in = edge_top
    above = [s for s in seps if y0 + header_h < s < y_in - 50]
    y_top = above[-1] if above else y0 + header_h
    if x1 - x0 < 100 or y_in - y_top < 40:
        return None
    return x0, y_top, x1, y_in, bg, y0, W, H


def chat_area_qq(full):
    """QQNT 主面板锚点 (x0, y_top, x1, y_in, 面板底色, y_pane)。QQ 皮肤是整窗渐变、列表和面板
    颜色几乎一样，没有可用的色块边界，全靠结构台阶（标定：浅色皮肤、100% DPI、默认列表宽度）：
    - y_pane = 标题栏下边线：>=50% 的列出现 +2 亮度台阶的第一行（Electron 自绘标题栏，下面才是内容）
    - y_top = y_pane + 50：消息区顶（头部只有右上角一排工具图标，整行跳过）
    - x0 = 会话列表搜索框右缘 + 10：跟着列表宽度走，拖过列表也不会把列表文字切进消息区；框认不出按 240px 兜底
    - x1 = 发送按钮（QQ 品牌蓝实心块）右缘 + 23：群里开「群成员/群公告」侧栏时聊天面板只占左边一大半，
      按整窗宽会把侧栏吃进消息区（实测会让消息区直接认不出）；发送按钮永远贴着输入框右下角，侧栏开不开都稳
    - y_in = 输入框上边线：在面板列内从上往下 >=85% 的列同时 +2 台阶、下一行整行平整，取最后一个
      （图片/宽气泡的上缘也是台阶，取最后一个就能跳过它们）
    - 底色 = 面板内右侧的竖条带取中位数：渐变皮肤也不会被采样成渐变，也不会采到侧栏
    认不出（窗口太小 / 布局没铺好）返回 None。
    ponytail: 深色皮肤台阶可能反向、禁言群的发送按钮是灰的（回退整窗宽），认不出就等下一帧。"""
    H, W = full.shape[:2]
    if H < 320 or W < 480:
        return None
    pixels = full.astype(int)
    luma = pixels @ np.array([0.299, 0.587, 0.114])
    xl, xr = W // 3, W - max(8, W // 40)
    dc = luma[1:, xl:xr] - luma[:-1, xl:xr]
    d, frac = dc.mean(1), (dc >= 2).mean(1)
    y_tb = next((i + 1 for i in range(5, min(150, H - 150)) if d[i] >= 1.5 and frac[i] >= 0.5), None)
    scale = (y_tb / 40) if y_tb else 1.0
    if y_tb is None:
        y_tb = int(40 * scale)
    y_top = y_tb + int(50 * scale)
    # 面板右缘：找发送按钮 = 输入区那条最长的连续蓝色横条（QQ 品牌蓝实心块，~90px 宽）。
    # 群里侧栏的成员徽章也是蓝的（实测「最右蓝像素」能到 795，但按钮并不在那儿），按最长横条才区分得开：
    # 按钮一条就 ~90px，徽章只有 40px 上下。
    blue = np.abs(pixels - np.array([11, 184, 243])).sum(-1) <= 45
    band = blue[max(0, H - int(66 * scale)): max(1, H - int(4 * scale))]
    best_run, run_end = 0, None
    for row in band:
        run = 0
        for x, v in enumerate(row):
            run = run + 1 if v else 0
            if run > best_run:
                best_run, run_end = run, x
    x1 = W - 2
    if run_end is not None and best_run >= int(40 * scale):
        x1 = min(W - 2, int(run_end) + int(23 * scale))
    if x1 - int(240 * scale) < 200:  # 面板窄得不像话（可能把别的小蓝块当成了按钮），回退整窗宽
        x1 = W - 2
    # 会话列表搜索框右缘 → 面板左边界（搜索框 + 右边的「+」按钮是一组，中间小缝合并；
    # 聊天面板顶部的「对方正在输入」之类窄元素离得远，不会被合进来）
    band = pixels[y_tb + int(15 * scale): y_tb + int(38 * scale), : W // 2]
    x0 = None
    if band.size:
        colc = np.median(band, axis=0)
        hit = np.abs(colc - colc[max(4, int(6 * scale))]).sum(1) >= 15
        run = best = 0
        edge = -1
        gap = 10 ** 9
        for x, v in enumerate(hit):
            if v:
                run = run + 1 if gap <= int(14 * scale) else 1
                gap = 0
                if run > best:
                    best, edge = run, x
            else:
                gap += 1
        if best >= int(40 * scale):  # 至少 40px 宽的命中段才算搜索框，窄元素（未读点等）不算
            x0 = int(edge + 10 * scale)
    if not x0 or x0 < 60:
        x0 = int(240 * scale)
    # 输入框上边线：只在面板列里找台阶（不含会话列表和右侧栏）
    xl2, xr2 = x0 + int(20 * scale), max(x0 + 60, x1 - int(20 * scale))
    dc2 = luma[1:, xl2:xr2] - luma[:-1, xl2:xr2]
    d2, frac2 = dc2.mean(1), (dc2 >= 2).mean(1)
    y_in = None
    for i in range(H - 20, y_top + 40, -1):
        if frac2[i] >= 0.85 and d2[i] >= 1.5 and luma[i + 1, xl2:xr2].std() <= 8:
            y_in = i + 1
            break
    if y_in is None or y_in - y_top < 60 or x1 - x0 < 200:
        return None
    strip = full[y_top:y_in, max(x0 + 10, x1 - int(48 * scale)): x1 - int(4 * scale)]
    bg = np.median(strip.reshape(-1, 3), axis=0).astype(np.uint8)
    return x0, y_top, x1, y_in, bg, y_tb, W, H


def _mode_color(pixels):
    """一小块区域里出现最多的颜色。TT 的面板是纯色，文字/圆角只占少量像素。
    小区域（输入框条带）不抽样，避免输入框和工具条两色把众数抽偏；大区域才隔行抽样省时间。"""
    step = 1 if pixels.shape[0] * pixels.shape[1] <= 100_000 else 2
    flat = pixels[::step, ::step].reshape(-1, 3)
    vals, cnt = np.unique(flat, axis=0, return_counts=True)
    return vals[cnt.argmax()]


def chat_area_tt(full):
    """TT语音 PC（Flutter 单窗口）锚点 (x0, y_top, x1, y_in, 面板底色, y_pane, 原帧宽, 原帧高)。

    TT 不像微信/QQ 那样有独立聊天窗：整窗左边是主页、右边是聊天面板，最右还有联系人栏。
    只截聊天面板，不能把主页卡片/联系人栏 OCR 进来：
    - 聊天面板底色 = 右侧中部竖条带的众数色（(31,33,42) 这类深灰）
    - 面板左右缘 = 该底色在竖直方向上占比 >= 60% 的最长连续列段；宽度约窗口 20%~45%，
      太靠左说明认成了主页，直接放弃
    - y_pane = 面板顶部第一行；y_top = y_pane + 头部高度（名字/玩伴标签那一行）
    - y_in = 聊天面板下部输入框顶：按窗口宽高比选 0.836H/0.886H 附近最接近的同色块，避开消息气泡和底部按钮条
    认不出（窗口太小 / 没打开会话 / 聊天面板收起）返回 None。
    """
    H, W = full.shape[:2]
    if H < 480 or W < 720:
        return None
    sample = full[int(H * 0.25):int(H * 0.75), int(W * 0.60):int(W * 0.88)]
    if sample.size == 0:
        return None
    bg = _mode_color(sample)
    band = full[int(H * 0.18):int(H * 0.82)]
    mask = np.abs(band.astype(int) - bg.astype(int)).sum(-1) <= 6
    frac = mask.mean(0)
    runs, start = [], None
    for x, hit in enumerate(frac >= 0.60):
        if hit and start is None:
            start = x
        elif not hit and start is not None:
            if x - start >= int(W * 0.06):
                runs.append((start, x - 1))
            start = None
    if start is not None and W - start >= int(W * 0.06):
        runs.append((start, W - 1))
    if not runs:
        return None
    x0, x1 = max(runs, key=lambda r: r[1] - r[0])
    x1 += 1
    if x0 < int(W * 0.35) or not (int(W * 0.18) <= x1 - x0 <= int(W * 0.50)):
        return None

    # 标题栏底：聊天面板底色第一次连续铺满面板宽度的行。
    y_pane = None
    for y in range(int(H * 0.03), int(H * 0.25)):
        row = full[y, x0:x1]
        if np.abs(row.astype(int) - bg.astype(int)).sum(-1).mean() <= 9:
            y_pane = y
            break
    if y_pane is None:
        return None
    scale = y_pane / 48.0 if y_pane else 1.0
    y_top = y_pane + int(52 * scale)

    # 输入框底色：面板底部右侧一小块。TT 的输入框和工具条同色，中间可能被空白隔开。
    strip = full[int(H * 0.90):int(H * 0.97), x0 + 20:x1 - 20]
    if strip.size == 0:
        return None
    ibg = _mode_color(strip)
    if np.abs(ibg.astype(int) - bg.astype(int)).sum() <= 8:
        return None
    rows = np.where((np.abs(full[:, x0:x1].astype(int) - ibg.astype(int)).sum(-1) <= 6).mean(1) > 0.35)[0]
    # 输入框在底部，但占位文字/按钮会把连续行打断。先按行分成连续块，再按下面的布局锚点挑输入框顶：
    # 不能取最下面那一行，否则会把整块消息区裁掉，只剩输入框底部工具条。
    gap = int(20 * scale)
    blocks, start, prev = [], None, None
    for y in rows:
        if y < int(H * 0.60):
            continue
        if start is None or y - prev > gap:
            if start is not None:
                blocks.append((start, prev))
            start = int(y)
        prev = int(y)
    if start is not None:
        blocks.append((start, prev))
    # TT 输入区高度随窗口布局变：最大化时（16:9 宽高比）输入框顶约在 0.836H，
    # 普通窗口约在 0.886H。按这个锚点挑最近的块，避免把上方同色的消息气泡当成输入框。
    target = 0.836 if W / H >= 1.75 else 0.886
    y_in = None
    best = None
    for start, end in blocks:
        if end - start < int(20 * scale):
            continue
        d = abs(start / H - target)
        if best is None or d < best:
            best, y_in = d, start
    if y_in is None or y_in - y_top < int(80 * scale) or x1 - x0 < int(240 * scale):
        return None
    return x0, y_top, x1, y_in, bg, y_pane, W, H


def frame_digest(crop):
    """把一块画面压成一个短指纹。只用来回答「这一帧以前出现过没有」。

    为什么不是感知哈希：动图每一轮解码出来的像素是完全一致的，逐字节相同就够了；
    引入相似度阈值反而会把「对方把同一条消息又发了一遍」误判成动画。
    缩小后再哈希：整段聊天区 700×800 缩到长边 96，一次不到 1ms。
    """
    import hashlib

    k = max(1, int(max(crop.shape[:2]) / 96))
    small = np.ascontiguousarray(crop[::k, ::k])
    return hashlib.blake2b(small.tobytes(), digest_size=16).hexdigest()


class LoopGuard:
    """动图防抖：画面在循环播放时，别每秒把整段聊天区重新 OCR 一遍。

    病根在 `Capture.settled()`：动图永远停不稳，最多等 `max_wait` 就交帧，于是
    「一秒一帧、一帧一次全量 OCR」。识别本身是本地 ONNX 推理，不上传画面，但一个
    表情包挂在那儿就是每秒白烧一次 CPU 和电量。

    动图每轮都会回到一模一样的像素，所以记下最近出现过的指纹：见过 = 这一帧没有新内容，
    直接跳过本次 OCR；真正的新消息一定带来没见过的指纹，照常读。
    `floor` 是兜底：万一某次识别读错字、画面又一直循环，也不能一直不读，
    最多沉默这么久强制读一次。
    """

    def __init__(self, keep=96, floor=6.0):
        import collections

        self.recent = collections.deque(maxlen=max(8, int(keep)))
        self.floor = float(floor)
        self.last_read = 0.0
        self.skipped = 0  # 连续跳过几次：只用于日志与诊断包

    def should_read(self, digest, now):
        seen = digest in self.recent
        self.recent.append(digest)
        if not seen or now - self.last_read >= self.floor:
            return True
        self.skipped += 1
        return False

    def mark_read(self, now):
        self.last_read = float(now)
        self.skipped = 0


class Capture:
    """WGC 盯窗口。采集线程只做「跟上一帧比」；settled() 在画面停稳后交出整帧，中间帧（滚动动画、
    新消息滑入的半截气泡）全跳过。动图表情永远停不稳，所以最多等 max_wait 秒照样交。"""

    def __init__(self, hwnd, app="wechat", settle=0.25, max_wait=1.0):
        from windows_capture import WindowsCapture

        self.settle, self.max_wait = settle, max_wait
        self.app = app
        self.shape = self.area = self.last = self.pending = None
        self.t = self.t0 = 0.0
        cap = WindowsCapture(window_hwnd=hwnd)  # cursor_capture/draw_border 留默认，老版 Win10 不支持切换会抛异常
        cap.event(self.on_frame_arrived)
        cap.event(self.on_closed)
        self.ctl = cap.start_free_threaded()

    def on_frame_arrived(self, frame, control):
        full = np.ascontiguousarray(frame.frame_buffer[:, :, :3][:, :, ::-1])  # BGRA → RGB；缓冲区回调后就没了，必须拷
        if full.max() == 0:
            return
        if self.area is None or full.shape != self.shape:
            self.shape, self.area = full.shape, chat_area(full, self.app)
        if self.area is None:
            return
        x0, y0, x1, y1 = self.area[:4]  # 拿上一次的消息区做 diff 就够了，光标闪烁在输入框里，不算变化
        # ponytail: diff 不含头部——公告条会滚动，带上它就永远停不稳。切会话时消息区必然也变，照样出帧。
        chat = full[y0:y1, x0:x1]
        if self.last is not None and np.array_equal(chat, self.last):
            return
        self.last = chat
        if self.pending is None:
            self.t0 = time.perf_counter()
        self.pending, self.t = full, time.perf_counter()

    def on_closed(self):
        pass

    def settled(self):
        """停稳了就返回整帧，否则 None。"""
        if self.pending is None:
            return None
        now = time.perf_counter()
        if now - self.t < self.settle and now - self.t0 < self.max_wait:
            return None
        full, self.pending = self.pending, None
        return full

    def alive(self):
        return not self.ctl.is_finished()

    def stop(self):
        self.ctl.stop()

    def wait(self):
        self.ctl.wait()  # 采集线程若是报错死的，这里把错误抛出来
