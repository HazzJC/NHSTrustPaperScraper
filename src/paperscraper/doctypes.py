"""Document types (board papers, annual reports, strategies ...), defined in config/document_types.yaml."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

from . import settings

BOARD = "board"
PUBLICATIONS = "publications"  # listing type: classify each link against every non-board type
# Board-meeting material that happens to mention an annual report or strategy is not that document.
_MEETING = re.compile(r"\b(agenda|minutes|board (pack|papers?|meeting)|committee|item \d|enc(losure)?\b)", re.IGNORECASE)


@dataclass(frozen=True)
class DocType:
    key: str
    label: str
    match: re.Pattern | None
    routes: re.Pattern | None
    prefer: re.Pattern | None
    months: int | None
    keep: int | None
    trend: bool

    def since(self, today: date | None = None) -> date:
        if self.key == BOARD:
            return settings.SINCE
        if self.months is None:
            return date.min  # no time limit: the newest edition is wanted however old it is
        return settings.months_ago(today or date.today(), self.months)


class DocTypes:
    def __init__(self, raw: dict):
        self.types: dict[str, DocType] = {}
        self.ignore = re.compile(raw["ignore"], re.IGNORECASE) if raw.get("ignore") else None
        self.lesser = re.compile(raw["lesser"], re.IGNORECASE) if raw.get("lesser") else None
        for key, t in (raw.get("types") or {}).items():
            t = t or {}
            self.types[key] = DocType(
                key, t.get("label", key.replace("_", " ").capitalize()),
                re.compile(t["match"], re.IGNORECASE) if t.get("match") else None,
                re.compile(t["routes"], re.IGNORECASE) if t.get("routes") else None,
                re.compile(t["prefer"], re.IGNORECASE) if t.get("prefer") else None,
                t.get("months"), t.get("keep"), bool(t.get("trend", key == BOARD)),
            )
        self.types.setdefault(BOARD, DocType(BOARD, "Board papers", None, None, None, None, None, True))

    def get(self, key: str | None) -> DocType:
        return self.types.get(key or BOARD) or DocType(key, key.replace("_", " ").capitalize(), None, None, None, None, 1, False)

    def label(self, key: str | None) -> str:
        return self.get(key).label

    @property
    def publication_types(self) -> list[DocType]:
        return [t for t in self.types.values() if t.key != BOARD and t.match]

    @property
    def trend_keys(self) -> list[str]:
        return [t.key for t in self.types.values() if t.trend]

    def classify(self, text: str) -> str | None:
        """Type of a publication link, from its text and file name; None if it is none of them."""
        flat = re.sub(r"[_%+]+", " ", text)
        if _MEETING.search(flat) or (self.ignore and self.ignore.search(flat)):
            return None
        for t in self.publication_types:
            if t.match.search(flat):
                return t.key
        return None

    def rank(self, key: str | None, text: str) -> int:
        """How strongly a link looks like the main document of its type: 1 the full, named document;
        0 an ordinary match; -1 a cut-down version. Used before dates when choosing what to keep."""
        flat = re.sub(r"[_%+]+", " ", text).strip()
        t = self.get(key)
        return int(bool(t.prefer and t.prefer.search(flat))) - int(bool(self.lesser and self.lesser.search(flat)))

    def routes(self) -> re.Pattern:
        parts = [t.routes.pattern for t in self.publication_types if t.routes]
        return re.compile("|".join(parts) or r"publications", re.IGNORECASE)


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> DocTypes:
    return DocTypes(yaml.safe_load(Path(path).read_text()) or {})


def load_doctypes(path: Path | None = None) -> DocTypes:
    path = Path(path or settings.DOCTYPES_YAML)
    if not path.exists():
        return DocTypes({})
    return _load(str(path), path.stat().st_mtime)
