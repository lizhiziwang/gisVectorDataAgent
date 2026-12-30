"""分层技能目录：GIS 通用 / 业务场景 / 第三方。

技能仍是 Markdown 文件（frontmatter + 正文），但按目录分层：
    skills/gis/**.md
    skills/business/**.md
    skills/third_party/**.md
根目录下已有的旧技能继续按 GIS 通用处理，向后兼容。

本模块只读文件、做召回，不写配置；启用状态由平台配置或旧 settings 决定。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)
CATEGORY_DIRS = ("gis", "business", "third_party")
CATEGORY_LABELS = {"gis": "GIS 通用", "business": "业务场景", "third_party": "第三方"}


@dataclass
class SkillSpec:
    id: str
    name: str
    category: str
    description: str
    body: str
    path: str = ""
    keywords: list[str] = field(default_factory=list)
    enabled: bool = True

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category, self.category)

    @property
    def summary(self) -> str:
        return (self.description or self.body or "").strip().splitlines()[0][:120]


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse(path: Path, root: Path) -> SkillSpec | None:
    if not path.is_file() or path.suffix.lower() not in (".md", ".markdown"):
        return None
    if path.name.lower() in ("readme.md", "index.md"):
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:                       # noqa: BLE001
        return None
    meta: dict[str, str] = {}
    body = text
    m = FRONT.match(text)
    if m:
        body = text[m.end():]
        for line in m.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip().lower()] = _unquote(value)
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = Path(path.name)
    top = rel.parts[0].lower() if len(rel.parts) > 1 else ""
    category = (meta.get("category") or top or "gis").lower()
    if category not in CATEGORY_DIRS:
        category = "gis"
    name = (meta.get("name") or path.parent.name if path.name.lower() == "skill.md"
            else meta.get("name") or path.stem)
    desc = (meta.get("description") or meta.get("desc") or "").strip()
    keywords = [x.strip() for x in re.split(r"[,，、;；\s]+", meta.get("keywords", ""))
                if x.strip()]
    return SkillSpec(
        id=f"skill:{rel.as_posix()}",
        name=str(name).strip() or path.stem,
        category=category,
        description=desc,
        body=body.strip(),
        path=str(path),
        keywords=keywords or _derive_keywords(name, desc, body),
        enabled=True,
    )


def _derive_keywords(name: str, desc: str, body: str) -> list[str]:
    text = f"{name} {desc} {body[:800]}"
    words = re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z][A-Za-z0-9_\-]{2,}", text)
    stop = {"我们", "可以", "需要", "使用", "如果", "一个", "这个", "进行", "以及",
            "通过", "用于", "支持", "相关", "工作", "分析"}
    seen: list[str] = []
    for word in words:
        if word in stop or word in seen:
            continue
        seen.append(word)
        if len(seen) >= 24:
            break
    return seen


class SkillCatalog:
    def __init__(self, root: Path | str, disabled: set[str] | None = None):
        self.root = Path(root)
        self.disabled = set(disabled or set())
        self._skills: list[SkillSpec] | None = None

    def refresh(self) -> list[SkillSpec]:
        out: list[SkillSpec] = []
        if self.root.is_dir():
            for path in sorted(self.root.rglob("*"), key=lambda p: str(p).lower()):
                skill = _parse(path, self.root)
                if skill is None:
                    continue
                skill.enabled = ("*" not in self.disabled
                                 and skill.name not in self.disabled
                                 and skill.id not in self.disabled)
                out.append(skill)
        out.sort(key=lambda s: (CATEGORY_DIRS.index(s.category)
                                if s.category in CATEGORY_DIRS else 9, s.name))
        self._skills = out
        return out

    def all(self) -> list[SkillSpec]:
        return self._skills if self._skills is not None else self.refresh()

    def by_category(self) -> dict[str, list[SkillSpec]]:
        out: dict[str, list[SkillSpec]] = {key: [] for key in CATEGORY_DIRS}
        for skill in self.all():
            out.setdefault(skill.category, []).append(skill)
        return out

    def selected(self, ids: list[str] | None) -> list[SkillSpec]:
        ids = [str(x) for x in (ids or [])]
        if not ids or "*" in ids:
            return [s for s in self.all() if s.enabled]
        wanted = set(ids)
        return [s for s in self.all()
                if s.enabled and (s.id in wanted or s.name in wanted)]

    @staticmethod
    def _score(skill: SkillSpec, query: str) -> int:
        q = (query or "").lower()
        if not q:
            return 0
        score = 0
        for kw in skill.keywords:
            if kw and kw.lower() in q:
                score += 3
        for token in re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z0-9_\-]{2,}", q):
            if token in skill.name or token in skill.description or token in skill.body:
                score += 1
        return score

    def context(self, query: str, ids: list[str] | None = None,
                limit: int = 4, max_chars: int = 4200) -> str:
        skills = self.selected(ids)
        ranked = sorted(((self._score(s, query), s) for s in skills),
                        key=lambda x: (-x[0], x[1].name))
        chosen = [s for score, s in ranked if score > 0][:limit]
        if not chosen:
            chosen = [s for _score, s in ranked[:min(limit, 2)]]
        if not chosen:
            return ""
        parts: list[str] = []
        used = 0
        for skill in chosen:
            block = f"### 技能：{skill.name}（{skill.category_label}）\n{skill.body}"
            if used + len(block) > max_chars:
                block = block[: max(0, max_chars - used)]
            if not block:
                break
            parts.append(block)
            used += len(block)
            if used >= max_chars:
                break
        return "\n\n".join(parts)
