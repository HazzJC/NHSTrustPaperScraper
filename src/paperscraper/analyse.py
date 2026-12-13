"""Keyword and rule based tagging of page text against config/taxonomy.yaml."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from . import settings

_B, _E = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"
MONEY = re.compile(r"£\s?\d[\d,]*(?:\.\d+)?\s?(?:bn|billion|million|m|k|thousand)?(?![A-Za-z])", re.IGNORECASE)
MAX_COUNT = 5  # repeats of one term on one page stop adding to the score after this


@dataclass(frozen=True)
class Term:
    theme: str
    label: str
    regex: re.Pattern
    weight: float
    guarded: bool  # only counts when the page has another, unguarded hit


@dataclass(frozen=True)
class Theme:
    key: str
    label: str
    weight: float
    why: str
    capture_money: bool


@dataclass
class Hit:
    theme: str
    term: str
    count: int
    weight: float
    snippet: str
    money: str | None


def _phrase(term: str) -> str:
    """Case-insensitive phrase; spaces match any whitespace or hyphen; simple plurals allowed."""
    body = r"[\s\-‐-―]+".join(re.escape(w) for w in term.split())
    return f"{_B}{body}(?:s|es)?{_E}"


class Taxonomy:
    def __init__(self, raw: dict):
        self.themes: dict[str, Theme] = {}
        self.terms: list[Term] = []
        self.signals: dict[str, dict] = raw.get("signals") or {}
        self.priority: dict = raw.get("priority") or {}
        for key, t in raw["themes"].items():
            w = float(t.get("weight", 1.0))
            self.themes[key] = Theme(key, t.get("label", key), w, t.get("why", ""), bool(t.get("capture_money")))
            boost = {k.lower(): float(v) for k, v in (t.get("boost") or {}).items()}
            guarded = {g.lower() for g in t.get("needs_context") or []}
            for term in t.get("terms") or []:
                self.terms.append(
                    Term(key, term, re.compile(_phrase(term), re.IGNORECASE), w * boost.get(term.lower(), 1.0), term.lower() in guarded)
                )
            for acr in t.get("acronyms") or []:
                self.terms.append(
                    Term(key, acr, re.compile(f"{_B}{re.escape(acr)}s?{_E}"), w * boost.get(acr.lower(), 1.0), acr.lower() in guarded)
                )
            for label, pattern in (t.get("patterns") or {}).items():
                self.terms.append(Term(key, label, re.compile(pattern, re.IGNORECASE), w * boost.get(label.lower(), 1.0), False))

    def match_page(self, text: str, snippet_chars: int = 220) -> list[Hit]:
        flat = re.sub(r"\s+", " ", text)
        if len(flat) < 20:
            return []
        found: list[tuple[Term, list[re.Match]]] = []
        for term in self.terms:
            ms = list(term.regex.finditer(flat))
            if ms:
                found.append((term, ms))
        unguarded = any(not t.guarded for t, _ in found)
        hits: list[Hit] = []
        for term, ms in found:
            if term.guarded and not unguarded:
                continue
            m = ms[0]
            a, b = max(0, m.start() - snippet_chars), min(len(flat), m.end() + snippet_chars)
            snippet = ("…" if a else "") + flat[a:b].strip() + ("…" if b < len(flat) else "")
            money = None
            if self.themes[term.theme].capture_money:
                figures: list[str] = []
                for mm in ms[:MAX_COUNT]:
                    window = flat[max(0, mm.start() - 110) : mm.end() + 110]
                    figures += [f.strip() for f in MONEY.findall(window)]
                money = "; ".join(dict.fromkeys(figures))[:200] or None
            hits.append(Hit(term.theme, term.label, len(ms), term.weight, snippet, money))
        return hits


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> Taxonomy:
    return Taxonomy(yaml.safe_load(Path(path).read_text()))


def load_taxonomy(path: Path | None = None) -> Taxonomy:
    path = Path(path or settings.TAXONOMY_YAML)
    return _load(str(path), path.stat().st_mtime)


def score(count: int, weight: float) -> float:
    return min(count, MAX_COUNT) * weight
