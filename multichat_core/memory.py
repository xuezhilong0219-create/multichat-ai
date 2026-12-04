# -*- coding: utf-8 -*-
"""记忆与授权：先问能不能存，再问存什么，最后才问怎么加密。

三条硬规则：
1. 没有生效授权（granted 且未 paused）时，读写记忆一律拒绝，删除永远允许；
2. 记忆只存"用户明确让记"的内容，不存整段聊天、不存密钥、不存对方隐私；
3. 字段加密优先用系统能力（Windows DPAPI）；没有可用加密时，除非调用方
   显式 ``allow_plaintext=True``，否则拒绝创建库，而不是悄悄明文落盘。

SQLite 本身不做全库加密（需要 SQLCipher 之类的外部依赖），所以敏感文本逐字段
加密；库文件在 POSIX 上 chmod 0600。这是"够用且诚实"的方案，不宣称整库加密。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from .errors import CoreError
from .models import ConsentState

VALID_SOURCES = ("manual_entry", "user_explicit", "analysis_summary", "profile_note")
SOURCE_CONFIDENCE = {"user_explicit": 1.0, "manual_entry": 0.9,
                     "profile_note": 0.8, "analysis_summary": 0.6}
MAX_TEXT_CHARS = 500
MAX_TAGS = 6
MAX_TAG_CHARS = 24


class Protector(Protocol):
    name: str

    def seal(self, text: str) -> str: ...

    def open(self, blob: str) -> str: ...


class NullProtector:
    """仅用于测试或用户显式接受明文；不提供任何保密性。"""

    name = "plaintext"

    def seal(self, text: str) -> str:
        return text

    def open(self, blob: str) -> str:
        return blob


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


class DpapiProtector:
    """Windows DPAPI：密文只能被当前用户解开，换机器/换用户都失效。"""

    name = "dpapi"
    _UI_FORBIDDEN = 0x01

    def __init__(self) -> None:
        if not sys.platform.startswith("win"):
            raise CoreError("ENCRYPTION_UNAVAILABLE", "DPAPI 只在 Windows 可用")
        self._crypt = ctypes.windll.crypt32
        self._free = ctypes.windll.kernel32.LocalFree

    def _call(self, func, raw: bytes) -> bytes:
        buffer = ctypes.create_string_buffer(raw, len(raw))
        source = _Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        target = _Blob()
        ok = func(ctypes.byref(source), None, None, None, None,
                  self._UI_FORBIDDEN, ctypes.byref(target))
        if not ok:
            raise CoreError("DPAPI_FAILED", "系统加密接口调用失败")
        try:
            return ctypes.string_at(target.pbData, target.cbData)
        finally:
            self._free(target.pbData)

    def seal(self, text: str) -> str:
        return base64.b64encode(self._call(self._crypt.CryptProtectData,
                                           text.encode("utf-8"))).decode("ascii")

    def open(self, blob: str) -> str:
        try:
            raw = base64.b64decode(blob.encode("ascii"), validate=True)
            return self._call(self._crypt.CryptUnprotectData, raw).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            raise CoreError("MEMORY_CORRUPTED", "记忆密文损坏，无法读取") from None


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: int
    contact_id: str
    text: str
    source_type: str
    tags: tuple[str, ...] = ()
    created_at: str = ""
    confidence: float = 0.8

    def to_dict(self) -> dict[str, object]:
        return {"memory_id": self.memory_id, "contact_id": self.contact_id, "text": self.text,
                "source_type": self.source_type, "confidence": self.confidence,
                "tags": list(self.tags), "created_at": self.created_at}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _clean_text(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise CoreError("INVALID_MEMORY", "记忆内容不能为空")
    text = text.strip()
    if len(text) > MAX_TEXT_CHARS:
        raise CoreError("MEMORY_TOO_LONG", f"单条记忆不超过 {MAX_TEXT_CHARS} 字")
    return text


def _clean_contact(contact_id: str) -> str:
    if not isinstance(contact_id, str) or ":" not in contact_id:
        raise CoreError("INVALID_CONTACT", "联系人必须是 platform:id 形式")
    platform, _, rest = contact_id.partition(":")
    if not platform or not rest or len(contact_id) > 64:
        raise CoreError("INVALID_CONTACT", "联系人必须是 platform:id 形式")
    return contact_id


def _clean_tags(tags: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(tags, tuple) or len(tags) > MAX_TAGS:
        raise CoreError("INVALID_MEMORY", f"标签最多 {MAX_TAGS} 个")
    out = []
    for tag in tags:
        if not isinstance(tag, str) or not tag.strip() or len(tag.strip()) > MAX_TAG_CHARS:
            raise CoreError("INVALID_MEMORY", "标签必须是非空短文本")
        out.append(tag.strip())
    return tuple(dict.fromkeys(out))


class MemoryStore:
    def __init__(self, path: Path | str, *, protector: Protector | None = None,
                 allow_plaintext: bool = False, max_items_per_contact: int = 200,
                 clock: Callable[[], str] = _now) -> None:
        if isinstance(max_items_per_contact, bool) or not 10 <= max_items_per_contact <= 2_000:
            raise CoreError("INVALID_MEMORY", "单个联系人记忆上限必须在 10~2000")
        self.path = str(path)
        self.clock = clock
        self.max_items = max_items_per_contact
        self.protector = protector or self._default_protector(allow_plaintext)
        if self.path != ":memory:":
            parent = Path(self.path).expanduser().resolve().parent
            parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        if self.path != ":memory:" and os.name == "posix":
            os.chmod(self.path, 0o600)
        self._init_schema()

    def _default_protector(self, allow_plaintext: bool) -> Protector:
        if sys.platform.startswith("win"):
            return DpapiProtector()
        if allow_plaintext:
            return NullProtector()
        raise CoreError("ENCRYPTION_UNAVAILABLE",
                        "当前平台没有字段加密能力；如只存非敏感文本，请显式允许明文")

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS consent (
              id INTEGER PRIMARY KEY CHECK (id = 1),
              granted INTEGER NOT NULL DEFAULT 0,
              paused INTEGER NOT NULL DEFAULT 0,
              policy_version TEXT NOT NULL DEFAULT '1',
              token TEXT NOT NULL DEFAULT '',
              updated_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS memories (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              contact_id TEXT NOT NULL,
              cipher TEXT NOT NULL,
              source_type TEXT NOT NULL,
              tags TEXT NOT NULL DEFAULT '[]',
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memories_contact ON memories(contact_id, id);
            CREATE TABLE IF NOT EXISTS audit (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              action TEXT NOT NULL,
              at TEXT NOT NULL,
              detail TEXT NOT NULL DEFAULT ''
            );
            INSERT OR IGNORE INTO consent (id) VALUES (1);
            """
        )
        self._conn.commit()

    # ---- 授权 ----

    def consent(self) -> ConsentState:
        row = self._conn.execute("SELECT * FROM consent WHERE id = 1").fetchone()
        return ConsentState(granted=bool(row["granted"]), paused=bool(row["paused"]),
                           policy_version=row["policy_version"], token=row["token"],
                           granted_at=row["updated_at"])

    def _write_consent(self, granted: bool, paused: bool, token: str, version: str) -> None:
        self._conn.execute(
            "UPDATE consent SET granted=?, paused=?, token=?, policy_version=?, updated_at=? WHERE id=1",
            (int(granted), int(paused), token, version, self.clock()))
        self._conn.commit()

    def _audit(self, action: str, detail: str = "") -> None:
        self._conn.execute("INSERT INTO audit (action, at, detail) VALUES (?, ?, ?)",
                           (action, self.clock(), detail))
        self._conn.commit()

    def grant(self, *, policy_version: str = "1") -> ConsentState:
        if not isinstance(policy_version, str) or not policy_version.strip() \
                or len(policy_version) > 16:
            raise CoreError("INVALID_CONSENT", "授权策略版本号不合法")
        token = secrets.token_urlsafe(24)
        self._write_consent(True, False, token, policy_version)
        self._audit("grant", policy_version)
        return self.consent()

    def pause(self) -> ConsentState:
        state = self.consent()
        if not state.granted:
            raise CoreError("CONSENT_REQUIRED", "尚未授权，无法暂停")
        self._write_consent(True, True, state.token, state.policy_version)
        self._audit("pause")
        return self.consent()

    def resume(self) -> ConsentState:
        state = self.consent()
        if not state.granted:
            raise CoreError("CONSENT_REQUIRED", "授权已撤回，需要重新授权")
        self._write_consent(True, False, state.token, state.policy_version)
        self._audit("resume")
        return self.consent()

    def revoke(self) -> ConsentState:
        self._write_consent(False, False, "", self.consent().policy_version)
        self._audit("revoke")
        return self.consent()

    def _require(self, action: str) -> None:
        state = self.consent()
        if not state.granted:
            raise CoreError("CONSENT_REQUIRED", f"{action}需要先授权记忆")
        if state.paused:
            raise CoreError("CONSENT_PAUSED", "记忆已暂停，恢复后再操作")

    # ---- 记忆 ----

    def remember(self, contact_id: str, text: str, *, source_type: str = "manual_entry",
                 tags: tuple[str, ...] = ()) -> MemoryRecord:
        self._require("写入记忆")
        contact_id = _clean_contact(contact_id)
        text = _clean_text(text)
        if source_type not in VALID_SOURCES:
            raise CoreError("INVALID_MEMORY", f"source_type 必须是 {'/'.join(VALID_SOURCES)}")
        tags = _clean_tags(tags)
        count = self._conn.execute("SELECT COUNT(*) FROM memories WHERE contact_id = ?",
                                   (contact_id,)).fetchone()[0]
        if count >= self.max_items:
            raise CoreError("MEMORY_LIMIT", f"该联系人已有 {count} 条记忆，请先清理")
        created = self.clock()
        cursor = self._conn.execute(
            "INSERT INTO memories (contact_id, cipher, source_type, tags, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (contact_id, self.protector.seal(text), source_type,
             json.dumps(list(tags), ensure_ascii=False), created))
        self._conn.commit()
        self._audit("remember", contact_id)
        return MemoryRecord(memory_id=int(cursor.lastrowid), contact_id=contact_id, text=text,
                            source_type=source_type, tags=tags, created_at=created,
                            confidence=SOURCE_CONFIDENCE[source_type])

    def list(self, contact_id: str | None = None, *, limit: int = 50) -> tuple[MemoryRecord, ...]:
        self._require("读取记忆")
        if contact_id is not None:
            contact_id = _clean_contact(contact_id)
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise CoreError("INVALID_MEMORY", "limit 必须在 1~500")
        if contact_id is None:
            rows = self._conn.execute(
                "SELECT * FROM memories ORDER BY id ASC LIMIT ?", (limit,)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM memories WHERE contact_id = ? ORDER BY id ASC LIMIT ?",
                (contact_id, limit)).fetchall()
        return tuple(self._row(row) for row in rows)

    def _row(self, row: sqlite3.Row) -> MemoryRecord:
        try:
            text = self.protector.open(row["cipher"])
            tags = tuple(json.loads(row["tags"] or "[]"))
        except CoreError:
            raise
        except (ValueError, TypeError):
            raise CoreError("MEMORY_CORRUPTED", "记忆读取失败，密文或标签可能已损坏") from None
        return MemoryRecord(memory_id=int(row["id"]), contact_id=row["contact_id"], text=text,
                            source_type=row["source_type"], tags=tags, created_at=row["created_at"],
                            confidence=SOURCE_CONFIDENCE.get(row["source_type"], 0.5))

    def forget(self, memory_id: int) -> bool:
        """删除单条不需要授权：撤回同意后也必须能删。"""
        if isinstance(memory_id, bool) or not isinstance(memory_id, int):
            raise CoreError("INVALID_MEMORY", "memory_id 必须是整数")
        cursor = self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        self._conn.commit()
        if cursor.rowcount:
            self._audit("forget", str(memory_id))
        return bool(cursor.rowcount)

    def clear(self, contact_id: str | None = None) -> int:
        if contact_id is not None:
            contact_id = _clean_contact(contact_id)
            cursor = self._conn.execute("DELETE FROM memories WHERE contact_id = ?", (contact_id,))
        else:
            cursor = self._conn.execute("DELETE FROM memories")
        self._conn.commit()
        self._audit("clear", contact_id or "all")
        return int(cursor.rowcount)

    def contacts(self) -> tuple[str, ...]:
        self._require("读取记忆")
        rows = self._conn.execute("SELECT DISTINCT contact_id FROM memories ORDER BY contact_id").fetchall()
        return tuple(row["contact_id"] for row in rows)

    def export(self, contact_id: str | None = None) -> dict[str, object]:
        self._require("导出记忆")
        return {"exported_at": self.clock(), "protection": self.protector.name,
                "consent": {"policy_version": self.consent().policy_version},
                "memories": [record.to_dict() for record in self.list(contact_id, limit=500)]}

    def audit_tail(self, limit: int = 20) -> tuple[dict[str, str], ...]:
        rows = self._conn.execute(
            "SELECT action, at, detail FROM audit ORDER BY id DESC LIMIT ?", (min(limit, 200),)
        ).fetchall()
        return tuple(dict(row) for row in rows)

    def describe_security(self) -> str:
        return (f"字段加密：{self.protector.name}；单联系人上限 {self.max_items} 条；"
                f"库文件：{self.path}")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
