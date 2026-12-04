# -*- coding: utf-8 -*-
"""消息区截图 → 谁说了什么。RapidOCR 吃 numpy，不落盘。"""
import re
import time

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from app import profiles
from core.transcript import similar


_ENGINE = None


def _engine():
    """OCR 引擎全进程共用：一个实例 ~40MB，每个会话一个 Reader，不能各带一个。
    det_limit_type 默认 'min' 会把小图放大到短边 736，裁小反而更慢；必须 'max'。"""
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = RapidOCR(intra_op_num_threads=4, det_limit_type="max", det_limit_side_len=4000)
    return _ENGINE


def strip_member_count(text: str) -> str:
    """群聊的成员数「(422)」去掉，只留名字当 key。"""
    return re.sub(r"\s*[（(]\d+[)）]\s*$", "", str(text).strip())


def read_title(header, keep_count=False):
    """面板头部那一条截图 → 会话名（numpy RGB）。取最靠上的一行，同一行里取最左的
    （右边是图标按钮，OCR 不出字；下面那行是公告）。群聊的成员数「(422)」去掉，只留名字当 key；
    keep_count=True 时不剥（QQ 用它判断当前是不是群聊）。认不出返回 ""。一次约 60ms，所以调用方只在头部像素变了时才问。"""
    res, _ = _engine()(header, use_cls=False)
    if not res:
        return ""
    first = min(res, key=lambda r: r[0][0][1])
    row = first[0][0][1] + (first[0][2][1] - first[0][0][1])  # 框底：顶在这之上的算同一行
    text = min((r for r in res if r[0][0][1] < row), key=lambda r: r[0][0][0])[1]
    text = text.strip()
    return text if keep_count else strip_member_count(text)


def title_crop(full, area, app=profiles.WECHAT):
    """给 read_title 的头部裁剪。微信 = 面板头部（现状）。QQ = Electron 自绘标题栏：
    名字后面紧跟灰色的「编辑个性签名/个性签名」，整条 OCR 会连成一串（实测），所以先按深色像素
    裁出名字段——名字是深色粗体，签名/天气是灰字；裁不出来就把整条交给 read_title 挑最上最左。"""
    x0, y0, x1, y1, _bg, y_pane = area[:6]
    if app != profiles.QQ:
        return full[y_pane:y0, x0:x1]
    titlebar = full[0:y_pane]
    scale = (y_pane / 40) if y_pane else 1.0
    luma = titlebar.astype(int) @ np.array([0.299, 0.587, 0.114])
    band = luma[max(4, int(8 * scale)): max(6, y_pane - int(2 * scale))]
    lo = int(55 * scale)
    hi = min(titlebar.shape[1], int(360 * scale))
    hits = np.where((band[:, lo:hi] < 90).any(0))[0] if hi > lo else []
    right = int(hits.max()) + lo + int(8 * scale) if len(hits) else titlebar.shape[1]
    return titlebar[:, lo:right]


def qq_pane_header(full, area):
    """QQ 聊天面板头部一条（标题栏下面、消息区上面）：群名常常只在这里出现（实测 Electron 标题栏
    在群聊下还挂着上一个会话名），单聊时这里是空的。"""
    x0, y_top, x1, y_in, _bg, y_pane = area
    return full[y_pane + 4: max(y_pane + 12, y_top - 6), x0 + 6: min(x1, x0 + 460)]


def read_chat_title(full, area, app=profiles.WECHAT, keep_count=False):
    """会话名。微信 = 面板头部（现状）。QQ = 先读聊天面板头部（群里名字在这里），没字再回退
    标题栏（单聊名字只在标题栏）——只读标题栏会「切了会话不跟随」。keep_count=True 保留「(人数)」后缀。"""
    if app != profiles.QQ:
        x0, y0, x1, y1, _bg, y_pane = area[:6]
        return read_title(full[y_pane:y0, x0:x1], keep_count=keep_count)
    name = read_title(qq_pane_header(full, area), keep_count=keep_count)
    if name:
        return name
    return read_title(title_crop(full, area, app), keep_count=keep_count)


def header_pixels(full, area, app=profiles.WECHAT):
    """「头部变了才重认标题」的像素比对区：微信 = 面板头部一段；QQ = 面板头部 + 标题栏两段
    （群里名字在面板头部、单聊名字在标题栏，两处都要盯，不然切到群聊时一处不动就漏了）。"""
    x0, y0, x1, y1, _bg, y_pane = area[:6]
    if app != profiles.QQ:
        return (full[y_pane:y0, x0:x1], np.empty(0, dtype=np.uint8))
    return (qq_pane_header(full, area), title_crop(full, area, app))


def who_said(chat, box, app=profiles.WECHAT):
    """按 OCR 框里的颜色分类，不看 x 坐标。返回 (谁, 底色, 墨高)：
    先看底色平不平：框里众数颜色占比 <45% 就是图片（头像/照片/表情包）里的字 → None 丢掉。
    me / her / gray 的判定按应用走 profiles.classify_bubble——微信绿底 = me（气泡正文对比度实测
    178~208，绿色 me 泡 142~150，灰字 ≤ 93）；QQ 高饱和度 = me（蓝泡、金黄主题泡都覆盖）。
    墨高 = 框里最长一段连续有字的行数（OCR 框对小字有固定 padding、还会蹭到上下行，不能拿框高比大小）。"""
    xs, ys = [p[0] for p in box], [p[1] for p in box]
    reg = chat[int(min(ys)):int(max(ys)), int(min(xs)):int(max(xs))].astype(int)
    if reg.size == 0:
        return None, None, 0
    vals, cnt = np.unique(reg.reshape(-1, 3), axis=0, return_counts=True)
    bg = vals[cnt.argmax()]
    if not profiles.looks_like_text_region(app, bg, float(cnt.max()) / reg.shape[0] / reg.shape[1]):
        # 文字必须落在平底色上：微信面板/气泡里众数颜色占 0.56~0.82，头像/照片/表情包里只有 0.1~0.3
        # （那是图片里的字，比如头像上的「借仲夏夜之梦」）；QQ 短句密排会把我方气泡压到 0.2 出头，
        # 高饱和底色另按 15% 放行——见 profiles.looks_like_text_region。
        # ponytail: 只对精确像素的帧成立；缩放/压缩过的截图（比如拿预览窗再截一次的图）底色会糊成几百种颜色，全会被当图片。
        return None, bg, 0
    diff = np.abs(reg @ [0.299, 0.587, 0.114] - bg @ [0.299, 0.587, 0.114])
    ink_h = best = 0
    for r in (diff > 60).any(axis=1):
        best = best + 1 if r else 0
        ink_h = max(ink_h, best)
    return profiles.classify_bubble(app, bg, float(diff.max())), bg, ink_h


def similar(a, b):  # 兼容旧引用（worker 从 core.transcript 取，这里保留同名再导出）
    from core.transcript import similar as _similar
    return _similar(a, b)


class Reader:
    """一个会话一个 Reader：lh/seen 各自算各自的，切走再切回来不会把旧消息当新的重报一遍。"""

    def __init__(self, app=profiles.WECHAT):
        self.ocr = _engine()
        self.app = app  # 说话人判定按应用走（微信绿主导 / QQ 高饱和度）
        self.lh = None  # 正常气泡字高，头一帧定
        self.seen = []  # [(who, text)]，累计，封顶 500
        self.last_boxes = []  # 调试视图用：[(x0,y0,x1,y1,kind,text)]，消息区裁剪坐标
        self.last_ms = 0  # 上一帧 OCR 耗时

    def read(self, chat):
        """→ [(who, text, y)]，同一气泡的多行已合并。who ∈ me/her。
        顺带把每个框的分类记进 self.last_boxes（调试视图画框用，几十个 tuple，不开也不亏）。"""
        t0 = time.perf_counter()
        res, _ = self.ocr(chat, use_cls=False)
        self.last_ms = int((time.perf_counter() - t0) * 1000)
        self.last_boxes = []
        raw = []
        for box, text, _ in sorted(res or [], key=lambda r: r[0][0][1]):
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            rect = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))
            # TT PC 把手机端专属消息渲染成一条浅字气泡，颜色上像对方；平台提示不能当聊天内容。
            if profiles.is_platform_notice(self.app, text):
                self.last_boxes.append(rect + ("notice", text))
                continue
            if profiles.is_system_notice(self.app, text):
                self.last_boxes.append(rect + ("system", text))
                continue
            kind, bg, h = who_said(chat, box, self.app)
            if kind == "gray":
                # 灰色字：时间戳、引用块、链接卡片说明。不是气泡正文，不进对话记录。
                self.last_boxes.append(rect + ("gray", text))
                continue
            if kind is None or (self.lh and h < 0.6 * self.lh):
                # 字比正常气泡小得多 = 图片消息（截图/表情包）里的字，不是气泡
                self.last_boxes.append(rect + ("image" if kind is None else "tiny", text))
                continue
            self.last_boxes.append(rect + (kind, text))
            raw.append((kind, text, box[0][1], box[2][1], h))
        if not self.lh and len(raw) >= 3:
            self.lh = float(np.median([r[4] for r in raw]))
        # 同一气泡的多行合并：同人、上一行底到这一行顶的间距不到半个字高（不同气泡之间至少隔一个字高）
        lines = []
        for who, text, top, bottom, h in raw:
            if lines and lines[-1][0] == who and top - lines[-1][3] < 0.6 * (self.lh or h):
                lines[-1][1] += text
                lines[-1][3] = bottom
            else:
                lines.append([who, text, top, bottom])
        return [(w, t, y) for w, t, y, _ in lines]

    def new_lines(self, lines):
        """去重（滚动不重复）→ 这一帧里真正新出现的 [(who, text)]。
        本帧有已知行时只要已知行下方的：往上滚翻出来的旧消息在已知行上方，不算。
        本帧一行已知的都没有（大图把旧文字全顶出去了、切了聊天、滚远了）：全算，宁可多算不能漏。
        ponytail: 同一人连发两句一模一样的会吞一句——对触发分析无害。"""
        known_y = [y for w, t, y in lines if self._seen(w, t)]
        floor = max(known_y) if known_y else -1
        new = [(w, t) for w, t, y in lines if y > floor and not self._seen(w, t)]
        self.seen.extend((w, t) for w, t, _ in lines if not self._seen(w, t))
        del self.seen[:-500]
        return new

    def _seen(self, who, text):
        return any(w == who and similar(t, text) for w, t in self.seen)
