# -*- coding: utf-8 -*-
"""知识检索：场景映射、预算截断、路径穿越防护。"""
import tempfile
import unittest
from pathlib import Path

from multichat_core.errors import CoreError
from multichat_core.knowledge import (SCENE_FILES, clip, describe, read_reference, retrieve)
from multichat_core.models import Scene


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "SKILL.md").write_text("技能总纲。" * 200, encoding="utf-8")
        for files in SCENE_FILES.values():
            for relative in files:
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"{relative} 的内容。" * 400, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_scene_mapping(self):
        daily = retrieve(self.root, Scene.DAILY, budget_chars=9_000)
        self.assertEqual(len(daily.files), 3)  # SKILL + 2 份参考
        self.assertEqual(retrieve(self.root, Scene.DAILY, include_skill=False).files,
                         SCENE_FILES[Scene.DAILY])

    def test_budget_is_respected(self):
        bundle = retrieve(self.root, Scene.CONFLICT, budget_chars=1_000, skill_chars=500,
                          per_reference_chars=300)
        self.assertLessEqual(bundle.chars, 1_000)
        self.assertTrue(bundle.truncated)

    def test_missing_files_are_reported_not_faked(self):
        (self.root / SCENE_FILES[Scene.CONFLICT][0]).unlink()
        bundle = retrieve(self.root, Scene.CONFLICT)
        self.assertIn(SCENE_FILES[Scene.CONFLICT][0], bundle.missing)
        self.assertNotIn(SCENE_FILES[Scene.CONFLICT][0], bundle.files)

    def test_empty_when_root_has_nothing(self):
        with tempfile.TemporaryDirectory() as empty:
            bundle = retrieve(Path(empty), Scene.DAILY)
            self.assertTrue(bundle.empty)
            self.assertEqual(describe(bundle), "未加载参考")

    def test_path_traversal_rejected(self):
        for bad in ("../secret.md", "/etc/passwd", ""):
            with self.subTest(path=bad):
                with self.assertRaises(CoreError) as ctx:
                    read_reference(self.root, bad, 100)
                self.assertEqual(ctx.exception.code, "INVALID_KNOWLEDGE_PATH")

    def test_missing_root(self):
        with self.assertRaises(CoreError) as ctx:
            retrieve(self.root / "nope", Scene.DAILY)
        self.assertEqual(ctx.exception.code, "KNOWLEDGE_ROOT_MISSING")

    def test_clip_cuts_at_paragraph(self):
        text, cut = clip("第一段" * 50 + "\n\n" + "第二段" * 50, 200)
        self.assertTrue(cut)
        self.assertTrue(text.startswith("第一段"))
        self.assertLessEqual(len(text), 200)
        self.assertIn("已截断", text)
        short, no_cut = clip("短", 10)
        self.assertFalse(no_cut)

    def test_describe(self):
        bundle = retrieve(self.root, Scene.DAILY)
        self.assertIn("份参考", describe(bundle))


if __name__ == "__main__":
    unittest.main()
