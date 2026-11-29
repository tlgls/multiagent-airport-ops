"""Loads data/policies/*.md into chunks, one chunk per `## <ID> | <title>` section."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

from recovery import config

_HEADER = re.compile(r"^##\s+([A-Z]+-[A-Z]+-\d+)\s*\|\s*(.+?)\s*$")
_FIELD = re.compile(r"^(kind|applies_when|summary):\s*(.*)$")


@dataclass(frozen=True)
class PolicyChunk:
    id: str
    title: str
    kind: str                  # "entitlement" | "info"
    applies_when: str
    summary: str
    body: str
    source: str                # file name
    doc_title: str = ""

    @property
    def text(self) -> str:
        """What the retriever indexes."""
        return f"{self.title}. {self.summary} {self.body}"

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "kind": self.kind, "applies_when": self.applies_when,
                "summary": self.summary, "source": self.source}


def parse_policy_file(path: Path) -> list[PolicyChunk]:
    chunks, current, doc_title = [], None, ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# ") and not doc_title:
            doc_title = line[2:].strip()
            continue
        if m := _HEADER.match(line):
            if current:
                chunks.append(current)
            current = {"id": m[1], "title": m[2], "kind": "info", "applies_when": "always",
                       "summary": "", "body": [], "source": path.name, "doc_title": doc_title}
            continue
        if current is None:
            continue
        if (m := _FIELD.match(line)) and not current["body"]:
            current[m[1]] = m[2].strip()
        elif line.strip():
            current["body"].append(line.strip())
    if current:
        chunks.append(current)
    return [PolicyChunk(**{**c, "body": " ".join(c["body"])}) for c in chunks]


@lru_cache(maxsize=4)
def load_corpus(policy_dir: Optional[Path] = None) -> tuple[PolicyChunk, ...]:
    policy_dir = Path(policy_dir or config.POLICY_DIR)
    chunks = []
    for path in sorted(policy_dir.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue
        chunks += parse_policy_file(path)
    ids = [c.id for c in chunks]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate policy ids: {sorted(dupes)}")
    return tuple(chunks)


def by_id(chunks=None) -> dict[str, PolicyChunk]:
    return {c.id: c for c in (chunks or load_corpus())}
