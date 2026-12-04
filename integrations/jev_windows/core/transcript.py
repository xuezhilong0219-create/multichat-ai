"""聊天记录窗口合并：把「当前可见的一段」并进累计记录，平台无关、可离线测试。"""
from __future__ import annotations

import difflib
import re


def similar(a: str, b: str) -> bool:
    """同一段像素挪个位置 OCR 会抖（「傻逼了」↔「傻逼」、「不好意思」↔「不好竟思」），按相似度判同一条。"""
    if a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75:
        return True
    return len(a) == len(b) >= 3 and sum(x != y for x, y in zip(a, b)) <= 1  # 短句错一个字


def looks_like_group_title(title: str) -> bool:
    """QQ 群聊：会话名带成员数后缀「（1835）」（面板头部/标题栏都带）；单聊一般没有这个后缀。
    当前只保留单聊，识别到群就整帧跳过（回退成单聊自动恢复）。"""
    return bool(re.search(r"[（(]\d+[)）]\s*$", str(title or "").strip()))


def same_row(a, b) -> bool:
    """两行是不是同一条消息：说话人一致、正文相似。"""
    return a[0] == b[0] and similar(str(a[1]), str(b[1]))


def format_review_rows(rows: list) -> list[str]:
    """核对弹窗的文本行：我：… / 对方：…"""
    out = []
    for row in rows:
        who, text = row[0], row[1]
        prefix = "" if not who else "我：" if who == "me" else "对方："
        out.append(prefix + str(text))
    return out


def parse_review_rows(lines: list) -> list[tuple]:
    """核对弹窗文本行 → [(who, text)]；不以「我：/对方：」开头的行 who 留空原样保留。"""
    parsed = []
    for row in lines:
        row = row.strip()
        if not row:
            continue
        if row.startswith("我："):
            parsed.append(("me", row[2:].strip()))
        elif row.startswith("对方："):
            parsed.append(("her", row[3:].strip()))
        else:
            parsed.append(("", row))
    return parsed


_BRACKET_TIME = re.compile(
    r"^\[\s*(?:(?:\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}月\d{1,2}日|昨天|今天|前天)"
    r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?|\d{1,2}:\d{2}(?::\d{2})?)\s*\]\s*"
)
_LEAD_TIME = re.compile(
    r"^(?:(?:\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}月\d{1,2}日|昨天|今天|前天)"
    r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?|\d{1,2}:\d{2}(?::\d{2})?)\s+"
)
_ME_LABEL = re.compile(r"^我\s*[：:]\s*(.*)$")
_PEER_LABEL = re.compile(r"^对方(?:（.+?）)?\s*[：:]\s*(.*)$")


def normalize_pasted_rows(text: str) -> tuple[list[str], int]:
    """把手机端复制来的聊天记录整理成核对页的「我：/对方：」行。

    TT/微信/QQ 的复制文本常带「[2026/11/2 14:53]」这类时间前缀，也可能用半角冒号。
    只转换**明确标了说话人**的行；没有标签的行原样保留并计入 unknown，交给用户补标签，
    绝不按奇偶顺序猜「我/对方」。返回 (整理后的文本行, 未识别标签的行数)。
    """
    rows, unknown = [], 0
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        line = _BRACKET_TIME.sub("", line)
        line = _LEAD_TIME.sub("", line)
        line = line.strip()
        me = _ME_LABEL.match(line)
        peer = _PEER_LABEL.match(line)
        if me:
            body = me.group(1).strip()
            rows.append("我：" + body if body else "我：")
        elif peer:
            body = peer.group(1).strip()
            rows.append("对方：" + body if body else "对方：")
        else:
            rows.append(line)
            unknown += 1
    return rows, unknown


def as_peer_message(text: str) -> str:
    """把一整段「对方刚说的话」变成一条可提交的对方消息；用于只复制到一句的场景。"""
    body = " ".join(str(text or "").split())
    if not body:
        return ""
    body = _BRACKET_TIME.sub("", body)
    body = _LEAD_TIME.sub("", body).strip()
    peer = _PEER_LABEL.match(body)
    if peer:
        body = peer.group(1).strip()
    return "对方：" + body if body else ""


def is_scrollback(known_ys: list, unknown_rows: list) -> bool:
    """滑动回看检测：可见内容里出现了「已知消息上方」的未知行（翻上去露出来的旧消息），
    或者整屏都是没见过的（新会话刚打开）。命中时调用方按「重扫」处理，把整屏并进累计记录。
    known_ys：可见行里已认识行的 y；unknown_rows：可见行里未知行的 (who, text, y)。"""
    floor = max(known_ys) if known_ys else None
    return any(floor is None or y < floor for _w, _t, y in unknown_rows)


def merge_transcript(old: list, scan: list, *, unmatched="older") -> list:
    """Merge overlapping, oldest-first windows; keep the engine's latest row last.

    Matching rows anchor the two windows in time. With no overlap a scan is
    treated as older scrollback unless the caller is resuming current capture.
    Only adjacent duplicate OCR rows are collapsed inside the scanned window.
    """
    old = [tuple(row) for row in old]
    scanned = []
    for row in scan:
        row = tuple(row)
        if not scanned or not same_row(row, scanned[-1]):
            scanned.append(row)
    n, m = len(old), len(scanned)
    lengths = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            lengths[i][j] = (1 + lengths[i + 1][j + 1] if same_row(old[i], scanned[j])
                             else max(lengths[i + 1][j], lengths[i][j + 1]))
    if not lengths[0][0]:
        return old + scanned if unmatched == "newer" else scanned + old
    merged, i, j = [], 0, 0
    while i < n and j < m:
        if same_row(old[i], scanned[j]):
            merged.append(old[i])  # retain the user's existing spelling/identity
            i, j = i + 1, j + 1
        elif lengths[i + 1][j] >= lengths[i][j + 1]:
            merged.append(old[i])
            i += 1
        else:
            merged.append(scanned[j])
            j += 1
    return merged + old[i:] + scanned[j:]


def merge_reviewed_transcript(reviewed: list, source: list, latest: list) -> list:
    """Reapply user corrections/deletions while incorporating new captured rows."""
    def rows(items):
        return [(r[0], r[1]) for r in items]

    reviewed, source, latest = rows(reviewed), rows(source), rows(latest)
    merged = merge_transcript(source, latest, unmatched="newer")
    replacements, insertions = {}, {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, source, reviewed, autojunk=False).get_opcodes():
        if tag == "insert":
            insertions[i1] = reviewed[j1:j2]
        elif tag == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                replacements[i] = [reviewed[j]]
        else:
            for i in range(i1, i2):
                replacements[i] = reviewed[j1:j2] if i == i1 else []
    result, index = [], 0
    for row in merged:
        if index < len(source) and row == source[index]:
            result.extend(insertions.get(index, []))
            result.extend(replacements[index])
            index += 1
        else:
            result.append(row)
    result.extend(insertions.get(len(source), []))
    return result
