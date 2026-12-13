"""Add, change and remove themes in the taxonomy file without disturbing the rest of it.

Only the block of the theme being edited is rewritten, so the comments, the other themes, the signal
rules and the priority settings stay exactly as they were. Every change first copies the file to
data/backups/.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

import yaml

from . import settings
from .analyse import Taxonomy

ORDER = ["label", "weight", "why", "capture_money", "terms", "acronyms", "patterns", "needs_context", "boost"]
_THEME_KEY = re.compile(r"^  ([A-Za-z0-9_]+):\s*$")
_TOP_KEY = re.compile(r"^[A-Za-z_]+:")


def _path(path: Path | None) -> Path:
    return Path(path or settings.TAXONOMY_YAML)


def pending_marker() -> Path:
    """Exists while the themes have changed but the papers have not been read again."""
    return settings.DATA_DIR / "themes-changed"


def load_raw(path: Path | None = None) -> dict:
    return yaml.safe_load(_path(path).read_text())


def slug(label: str, existing) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:30] or "theme"
    key, n = base, 2
    while key in existing:
        key, n = f"{base}_{n}", n + 1
    return key


def references(raw: dict, key: str) -> list[str]:
    """Signal rules and priority settings that name this theme."""
    out = []
    for name, rule in (raw.get("signals") or {}).items():
        used = [rule.get("theme"), rule.get("anchor_theme"), rule.get("with_theme"), *(rule.get("with_themes") or []), *(rule.get("thresholds") or {})]
        if key in used:
            out.append(f"signal rule '{rule.get('label', name)}'")
    if key in ((raw.get("priority") or {}).get("themes") or {}):
        out.append("priority weights")
    return out


def clean(data: dict) -> dict:
    """A theme with its fields in a fixed order and empty ones left out."""
    out = {}
    for k in ORDER + [k for k in data if k not in ORDER]:
        v = data.get(k)
        if v in (None, "", [], {}, False):
            continue
        if k == "weight" and float(v).is_integer():
            v = int(v)
        out[k] = v
    return out


def render(key: str, data: dict) -> list[str]:
    body = yaml.safe_dump({key: clean(data)}, sort_keys=False, allow_unicode=True, width=1000, default_flow_style=False)
    return ["  " + line if line else line for line in body.splitlines()]


def _section(lines: list[str]) -> tuple[int, int]:
    """Line numbers of the first theme and of the end of the themes section."""
    start = next(i for i, line in enumerate(lines) if line.startswith("themes:")) + 1
    end = next((i for i in range(start, len(lines)) if _TOP_KEY.match(lines[i])), len(lines))
    while end > start and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1  # comments directly above the next section belong to it
    return start, end


def _block(lines: list[str], key: str) -> tuple[int, int] | None:
    start, end = _section(lines)
    heads = [(i, m.group(1)) for i in range(start, end) if (m := _THEME_KEY.match(lines[i]))]
    for n, (i, name) in enumerate(heads):
        if name == key:
            return i, heads[n + 1][0] if n + 1 < len(heads) else end
    return None


def _write(path: Path, lines: list[str]) -> Path:
    text = "\n".join(lines).rstrip("\n") + "\n"
    Taxonomy(yaml.safe_load(text))  # raises if a pattern or the layout is wrong; nothing is written then
    backups = settings.DATA_DIR / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / f"taxonomy-{datetime.now():%Y%m%d-%H%M%S}.yaml"
    shutil.copy2(path, backup)
    path.write_text(text)
    pending_marker().parent.mkdir(parents=True, exist_ok=True)
    pending_marker().write_text(datetime.now().isoformat())
    return backup


def save_theme(key: str, data: dict, path: Path | None = None) -> Path:
    """Replace the theme `key`, or add it after the last theme. Returns the backup that was taken."""
    if not re.fullmatch(r"[A-Za-z0-9_]+", key):
        raise ValueError("A theme's short name can only use letters, numbers and underscores.")
    path = _path(path)
    lines = path.read_text().splitlines()
    new = [*render(key, data), ""]
    found = _block(lines, key)
    if found:
        lines[found[0]:found[1]] = new
    else:
        _, end = _section(lines)
        lines[end:end] = ([""] if lines[end - 1].strip() else []) + new
    return _write(path, lines)


def remove_theme(key: str, path: Path | None = None) -> Path:
    path = _path(path)
    used = references(load_raw(path), key)
    if used:
        raise ValueError("This theme is still used by " + ", ".join(used) + ".")
    lines = path.read_text().splitlines()
    found = _block(lines, key)
    if not found:
        raise ValueError(f"There is no theme called {key}.")
    del lines[found[0]:found[1]]
    return _write(path, lines)
