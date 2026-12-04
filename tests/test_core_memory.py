# -*- coding: utf-8 -*-
"""记忆与授权：没有授权不能读，撤回后仍能删。"""
import sys
import tempfile
import unittest
from pathlib import Path

from multichat_core.errors import CoreError
from multichat_core.memory import DpapiProtector, MemoryStore, NullProtector


def clock():
    return "2026-12-03T12:00:00+08:00"


class ConsentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.tmp.name) / "mem.db", protector=NullProtector(),
                                 max_items_per_contact=10, clock=clock)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_default_is_not_granted(self):
        state = self.store.consent()
        self.assertFalse(state.granted)
        self.assertFalse(state.active)
        with self.assertRaises(CoreError) as ctx:
            self.store.remember("qq:1", "她不喜欢被追问")
        self.assertEqual(ctx.exception.code, "CONSENT_REQUIRED")
        with self.assertRaises(CoreError) as ctx:
            self.store.list()
        self.assertEqual(ctx.exception.code, "CONSENT_REQUIRED")

    def test_grant_pause_resume_revoke(self):
        state = self.store.grant()
        self.assertTrue(state.active)
        self.assertTrue(state.token)
        record = self.store.remember("qq:1", "她不喜欢被追问", tags=("沟通",))
        self.assertEqual(record.source_type, "manual_entry")

        self.store.pause()
        with self.assertRaises(CoreError) as ctx:
            self.store.list()
        self.assertEqual(ctx.exception.code, "CONSENT_PAUSED")
        self.store.resume()
        self.assertEqual(len(self.store.list()), 1)

        self.store.revoke()
        with self.assertRaises(CoreError) as ctx:
            self.store.list()
        self.assertEqual(ctx.exception.code, "CONSENT_REQUIRED")
        self.assertTrue(self.store.forget(record.memory_id))

    def test_pause_requires_grant(self):
        with self.assertRaises(CoreError):
            self.store.pause()

    def test_resume_after_revoke_needs_regrant(self):
        self.store.grant()
        self.store.revoke()
        with self.assertRaises(CoreError):
            self.store.resume()
        self.assertTrue(self.store.grant().active)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "mem.db"
        self.store = MemoryStore(self.path, protector=NullProtector(),
                                 max_items_per_contact=10, clock=clock)
        self.store.grant()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_roundtrip_and_export(self):
        first = self.store.remember("qq:1", "她周末常去攀岩", source_type="user_explicit",
                                    tags=("兴趣", "周末"))
        second = self.store.remember("qq:2", "别在晚上十点后发消息", tags=("边界",))
        records = self.store.list()
        self.assertEqual([r.text for r in records], ["她周末常去攀岩", "别在晚上十点后发消息"])
        self.assertEqual(records[0].tags, ("兴趣", "周末"))
        self.assertEqual(records[0].confidence, 1.0)
        self.assertEqual(records[1].confidence, 0.9)
        self.assertEqual(self.store.contacts(), ("qq:1", "qq:2"))
        exported = self.store.export()
        self.assertNotIn("token", exported["consent"])
        self.assertEqual(len(exported["memories"]), 2)
        self.assertTrue(self.store.forget(first.memory_id))
        self.assertFalse(self.store.forget(second.memory_id + 100))

    def test_remember_validates(self):
        cases = [
            ({"contact_id": "qq1", "text": "x"}, "INVALID_CONTACT"),
            ({"contact_id": "qq:1", "text": "  "}, "INVALID_MEMORY"),
            ({"contact_id": "qq:1", "text": "x", "source_type": "chat_log"}, "INVALID_MEMORY"),
            ({"contact_id": "qq:1", "text": "x" * 600}, "MEMORY_TOO_LONG"),
            ({"contact_id": "qq:1", "text": "x", "tags": ("好",) * 7}, "INVALID_MEMORY"),
        ]
        for kwargs, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(CoreError) as ctx:
                    self.store.remember(**kwargs)
                self.assertEqual(ctx.exception.code, code)

    def test_limit_per_contact(self):
        for index in range(10):
            self.store.remember("qq:1", f"记忆{index}")
        with self.assertRaises(CoreError) as ctx:
            self.store.remember("qq:1", "第十一条")
        self.assertEqual(ctx.exception.code, "MEMORY_LIMIT")
        self.store.remember("qq:2", "另一个联系人不占额度")

    def test_forget_and_clear(self):
        record = self.store.remember("qq:1", "会被删掉")
        self.assertTrue(self.store.forget(record.memory_id))
        self.assertFalse(self.store.forget(record.memory_id))
        self.store.remember("qq:1", "a")
        self.store.remember("qq:2", "b")
        self.assertEqual(self.store.clear("qq:1"), 1)
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(self.store.clear(), 1)
        self.assertEqual(self.store.list(), ())

    def test_deletion_does_not_need_consent(self):
        record = self.store.remember("qq:1", "撤回后也要能删")
        self.store.revoke()
        self.assertTrue(self.store.forget(record.memory_id))
        self.assertEqual(self.store.audit_tail(1)[0]["action"], "forget")

    def test_corrupted_cipher(self):
        if not sys.platform.startswith("win"):
            self.skipTest("明文保护器无法识别密文损坏")
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "dpapi.db", clock=clock)
            try:
                store.grant()
                record = store.remember("qq:1", "原文")
                store._conn.execute("UPDATE memories SET cipher='!!!' WHERE id=?",
                                    (record.memory_id,))
                store._conn.commit()
                with self.assertRaises(CoreError) as ctx:
                    store.list()
                self.assertEqual(ctx.exception.code, "MEMORY_CORRUPTED")
            finally:
                store.close()

    def test_persistence(self):
        self.store.remember("qq:1", "重启后还在")
        self.store.close()
        reopened = MemoryStore(self.path, protector=NullProtector(), clock=clock)
        try:
            self.assertEqual(reopened.list()[0].text, "重启后还在")
            self.assertTrue(reopened.consent().active)
        finally:
            reopened.close()
            self.store = reopened  # tearDown 会再 close，Sqlite 允许重复 close

    def test_security_description_is_honest(self):
        text = self.store.describe_security()
        self.assertIn("plaintext", text)
        self.assertIn("10", text)

    def test_audit(self):
        self.store.remember("qq:1", "x")
        actions = [row["action"] for row in self.store.audit_tail()]
        self.assertIn("grant", actions)
        self.assertIn("remember", actions)


@unittest.skipUnless(sys.platform.startswith("win"), "DPAPI 只在 Windows")
class DpapiTests(unittest.TestCase):
    def test_roundtrip(self):
        protector = DpapiProtector()
        sealed = protector.seal("她不喜欢被追问")
        self.assertNotIn("她", sealed)
        self.assertEqual(protector.open(sealed), "她不喜欢被追问")

    def test_store_uses_dpapi_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "mem.db", clock=clock)
            try:
                self.assertEqual(store.protector.name, "dpapi")
                store.grant()
                store.remember("qq:1", "密文落盘")
                self.assertEqual(store.list()[0].text, "密文落盘")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
