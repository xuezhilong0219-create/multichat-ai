# -*- coding: utf-8 -*-
"""按场景检索知识：只加载当前问题需要的 1–3 份参考，绝不整库塞进上下文。

来源就是仓库现有的 ``SKILL.md`` 与 ``references/``；索引写死在这里，改索引
要同步改测试，避免"知识库悄悄漂移"。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .errors import CoreError
from .models import Scene

SKILL_PATH = "SKILL.md"

SCENE_FILES: dict[Scene, tuple[str, ...]] = {
    Scene.DAILY: (
        "references/practical/实战话术编排器：从一句回复到后续分支.md",
        "references/knowledge/09-在线约会与数字关系.md",
    ),
    Scene.INVITE: (
        "references/practical/主动表达、第一次见面与自然接触.md",
        "references/practical/实战话术编排器：从一句回复到后续分支.md",
    ),
    Scene.CONFLICT: (
        "references/knowledge/07-沟通冲突与修复.md",
        "references/practical/实战话术编排器：从一句回复到后续分支.md",
    ),
    Scene.INVEST_EXIT: (
        "references/practical/关系投入失衡：互惠判断、降级投入与退出决策.md",
        "references/practical/实战话术编排器：从一句回复到后续分支.md",
    ),
}

TRUNCATED = "\n…（参考已截断，只保留与当前场景最相关的部分）"


@dataclass(frozen=True)
class KnowledgeBundle:
    text: str
    files: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    chars: int = 0
    truncated: bool = False

    @property
    def empty(self) -> bool:
        return not self.text.strip()


def _within(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise CoreError("INVALID_KNOWLEDGE_PATH", "参考路径不能为空")
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise CoreError("INVALID_KNOWLEDGE_PATH", "参考路径必须位于项目目录内")
    resolved = (root / candidate).resolve()
    base = root.resolve()
    if resolved != base and base not in resolved.parents:
        raise CoreError("INVALID_KNOWLEDGE_PATH", "参考路径越出项目目录")
    return resolved


def clip(text: str, limit: int) -> tuple[str, bool]:
    """按段落边界截断，避免把一句话砍成两半；返回值不超过 limit。"""
    text = text.strip()
    if len(text) <= limit:
        return text, False
    keep = max(1, limit - len(TRUNCATED))
    cut = text.rfind("\n\n", 0, keep)
    if cut < keep // 2:
        cut = keep
    return text[:cut].rstrip() + TRUNCATED, True


def read_reference(root: Path, relative: str, limit: int) -> tuple[str | None, bool]:
    path = _within(Path(root), relative)
    if not path.is_file():
        return None, False
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        raise CoreError("KNOWLEDGE_UNREADABLE", f"读不到参考文件：{relative}") from None
    return clip(raw, limit)


def retrieve(root: Path, scene: Scene, *, budget_chars: int = 9_000,
             skill_chars: int = 2_600, per_reference_chars: int = 3_200,
             include_skill: bool = True) -> KnowledgeBundle:
    """返回可拼进系统提示的知识块；预算按字符计，超了就按段落截断。"""
    if not isinstance(scene, Scene):
        raise CoreError("INVALID_SCENE", "场景不受支持")
    if not 1_000 <= budget_chars <= 30_000:
        raise CoreError("INVALID_BUDGET", "知识预算必须在 1000~30000 字符")
    root = Path(root)
    if not root.is_dir():
        raise CoreError("KNOWLEDGE_ROOT_MISSING", "知识库目录不存在")

    parts: list[str] = []
    used: list[str] = []
    missing: list[str] = []
    truncated = False
    remaining = budget_chars

    if include_skill:
        skill, cut = read_reference(root, SKILL_PATH, min(skill_chars, remaining))
        if skill:
            parts.append("【技能规则】\n" + skill)
            used.append(SKILL_PATH)
            remaining -= len(skill)
            truncated = truncated or cut
        else:
            missing.append(SKILL_PATH)

    for relative in SCENE_FILES[scene]:
        if remaining <= 400:
            truncated = True
            break
        limit = min(per_reference_chars, remaining)
        text, cut = read_reference(root, relative, limit)
        if not text:
            missing.append(relative)
            continue
        parts.append(f"【参考 · {relative}】\n{text}")
        used.append(relative)
        remaining -= len(text)
        truncated = truncated or cut

    body = "\n\n".join(parts)
    return KnowledgeBundle(text=body, files=tuple(used), missing=tuple(missing),
                           chars=len(body), truncated=truncated)


def describe(bundle: KnowledgeBundle) -> str:
    if bundle.empty:
        return "未加载参考"
    return f"{len(bundle.files)} 份参考 · {bundle.chars} 字" + (" · 已截断" if bundle.truncated else "")
