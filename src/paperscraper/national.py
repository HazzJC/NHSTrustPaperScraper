"""National datasets: download the latest release of each and load organisation-level figures.

Everything about a dataset (where it is published, which file, which measures) is in
config/national.yaml, so a moved page or a new dataset is a config change.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import yaml
from bs4 import BeautifulSoup
from sqlalchemy.dialects.sqlite import insert

from . import settings
from .dates import parse_date, publication_date
from .http import Blocked, Fetcher, FetchError
from .models import Metric, NationalFile, utcnow

DATA_EXT = re.compile(r"\.(csv|xlsx?|zip|ods)(?:$|[?#])", re.IGNORECASE)
COLUMNS = {
    "period_start": "REPORTING_PERIOD_START", "period_end": "REPORTING_PERIOD_END", "breakdown": "BREAKDOWN",
    "org": "PRIMARY_LEVEL", "measure": "MEASURE_ID", "label": "MEASURE_NAME", "value": "MEASURE_VALUE",
}


@dataclass
class Result:
    key: str
    message: str
    error: bool = False


def load_config(path: Path | None = None) -> dict[str, dict]:
    path = Path(path or settings.NATIONAL_YAML)
    if not path.exists():
        return {}
    return (yaml.safe_load(path.read_text()) or {}).get("datasets") or {}


def _links(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    return [(urldefrag(urljoin(base, a["href"].strip()))[0], re.sub(r"\s+", " ", a.get_text(" ")).strip()) for a in soup.find_all("a", href=True)]


def release_date(text: str, url: str) -> date:
    """When a release is for, from its name: "Performance September 2026", "Q2 2026-27", "2025-26"."""
    for s in (text, unquote(urlsplit(url).path.rsplit("/", 1)[-1]).replace("-", " ")):
        m = re.search(r"\bq([1-4])\s+(20\d{2})", s, re.IGNORECASE)
        if m:
            q, y = int(m.group(1)), int(m.group(2))
            return date(y + (q == 4), (6, 9, 12, 3)[q - 1], 28)
        d = parse_date(s) or publication_date(s)
        if d:
            return d
    return date.min


def find_file(fetcher: Fetcher, cfg: dict, tries: int = 5) -> tuple[str, str, str | None, str | None]:
    """Return (file URL, file link text, release name, release URL) for the newest release with a matching file."""
    want = re.compile(cfg.get("file") or DATA_EXT.pattern, re.IGNORECASE)

    def pick(page_url: str) -> tuple[str, str] | None:
        final, html = fetcher.get_html(page_url)
        for url, text in _links(html, final):
            if DATA_EXT.search(url) and want.search(f"{text} {unquote(url)}"):
                return url, text
        return None

    if cfg.get("page"):
        hit = pick(cfg["page"])
        if not hit:
            raise FetchError("no matching file on the page")
        return hit[0], hit[1], None, cfg["page"]
    final, html = fetcher.get_html(cfg["series"])
    root = urlsplit(cfg["series"]).path.rstrip("/") + "/"
    rel = re.compile(cfg.get("release") or ".", re.IGNORECASE)
    releases: dict[str, str] = {}
    for url, text in _links(html, final):
        if urlsplit(url).path.startswith(root) and rel.search(url):
            releases.setdefault(url, text)
    if not releases:
        raise FetchError("no releases listed on the series page")
    # Publishers list forthcoming releases too; those pages have no files yet, so work back from the newest.
    newest = sorted(releases.items(), key=lambda kv: release_date(kv[1], kv[0]), reverse=True)
    for url, text in newest[:tries]:
        try:
            hit = pick(url)
        except FetchError:
            continue
        if hit:
            return hit[0], hit[1], text, url
    raise FetchError(f"none of the {min(tries, len(newest))} newest releases has a matching file yet")


def _rows(path: Path):
    """Rows of every CSV in a file (a CSV, or a zip of CSVs)."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for member in z.infolist():
                if member.filename.lower().endswith(".csv"):
                    with z.open(member) as fh:
                        yield from csv.DictReader(io.TextIOWrapper(fh, "utf-8-sig", errors="replace"))
    elif path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
            yield from csv.DictReader(fh)


def _month_end(start: str, end: str) -> str | None:
    """ISO period end for a row covering a single month; None for rolling quarters and years.
    Month-ends are always day-first; some older files give the start month-first."""
    try:
        e = datetime.strptime(end.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None
    for fmt in ("%d/%m/%Y", "%m/%d/%Y"):
        try:
            if 26 <= (e - datetime.strptime(start.strip(), fmt).date()).days <= 31:
                return e.isoformat()
        except ValueError:
            continue
    return None


def period_end(text: str | None) -> str | None:
    """ISO end date of a period written the ways NHS files write them: "Q1 26/27", "Q1 2026-27",
    "Jun-26", "2025/26", "2025", or a full date."""
    s = (text or "").strip()
    m = re.search(r"\bq([1-4])\s*(?:20)?(\d{2})\s*[/-]\s*(?:20)?\d{2}", s, re.IGNORECASE)
    if m:
        q, y = int(m.group(1)), 2000 + int(m.group(2))
        return date(y + (q == 4), (6, 9, 12, 3)[q - 1], (30, 30, 31, 31)[q - 1]).isoformat()
    m = re.fullmatch(r"([A-Za-z]{3,9})[- ](\d{2}|\d{4})", s)
    if m:
        d = parse_date(f"1 {m.group(1)} {m.group(2) if len(m.group(2)) == 4 else '20' + m.group(2)}")
        if d:
            nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
            return date.fromordinal(nxt.toordinal() - 1).isoformat()
    m = re.search(r"\b(20\d{2})\s*[/-]\s*(?:20)?(\d{2})\b", s)
    if m:
        return date(int(m.group(1)) + 1, 3, 31).isoformat()
    m = re.fullmatch(r"20\d{2}", s)
    if m:
        return f"{s}-12-31"
    d = parse_date(s)
    return d.isoformat() if d else None


def _number(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value or "").strip().replace(",", "").rstrip("%")
    if s.lower() in ("yes", "no"):
        return 1.0 if s.lower() == "yes" else 0.0
    try:
        return float(s)
    except ValueError:
        return None  # suppressed or missing


def _owner(session):
    """Function mapping an organisation's code or published name to the organisation that now holds
    its figures: a closed organisation's numbers pass to its successor."""
    from .models import Organisation
    from .registry import name_key

    orgs = session.query(Organisation).all()
    heir = {o.ods_code: o.successor_code for o in orgs if o.status != "active" and o.successor_code}
    by_name = {name_key(o.name): o.ods_code for o in orgs}

    def resolve(code: str | None = None, name: str | None = None) -> str | None:
        code = (code or "").strip().upper() or by_name.get(name_key(re.sub(r"\s+-\s+\w+$", "", name or "")))
        seen = set()
        while code in heir and code not in seen:
            seen.add(code)
            code = heir[code]
        return code or None

    return resolve


def _upsert(session, rows: dict[tuple, dict]) -> int:
    items = list(rows.values())
    for i in range(0, len(items), 2000):
        stmt = insert(Metric).values(items[i:i + 2000])
        session.execute(stmt.on_conflict_do_update(
            index_elements=["dataset", "ods_code", "measure", "period"],
            set_={"value": stmt.excluded.value, "label": stmt.excluded.label, "file_id": stmt.excluded.file_id}))
    return len(items)


def _load_long(session, key: str, spec: dict, path: Path, file_id, release: str | None) -> int:
    """One row per organisation, measure and period, with the publisher's own column names."""
    col, measures, resolve = spec.get("columns") or {}, set(spec.get("measures") or []), _owner(session)
    rows: dict[tuple, dict] = {}
    for row in _rows(path):
        measure = (row.get(col.get("measure", "")) or "").strip()
        if measures and measure not in measures:
            continue
        code, value = resolve(row.get(col.get("org", ""))), _number(row.get(col.get("value", "")))
        period = period_end(row.get(col.get("period", ""))) or period_end(release)
        if code and value is not None and period:
            label = re.sub(r"\s+", " ", row.get(col.get("label", "")) or measure).strip()
            unit = (row.get(col.get("unit", "")) or "").strip()
            rows[(code, measure, period)] = {"dataset": key, "ods_code": code, "measure": measure, "period": period, "value": value,
                                             "label": (f"{label} ({unit})" if unit and unit != "%" else label)[:300], "file_id": file_id}
    return _upsert(session, rows)


def _load_wide(session, key: str, spec: dict, path: Path, file_id, release: str | None) -> int:
    """One row per organisation; each listed column is a measure. `values` maps column -> [id, label]."""
    col, resolve = spec.get("columns") or {}, _owner(session)
    rows: dict[tuple, dict] = {}
    for row in _rows(path):
        code = resolve(row.get(col.get("org", "")))
        period = period_end(row.get(col.get("period", ""))) or period_end(release)
        if not code or not period:
            continue
        for column, (measure, label) in (spec.get("values") or {}).items():
            value = _number(row.get(column))
            if value is not None:
                rows[(code, measure, period)] = {"dataset": key, "ods_code": code, "measure": measure, "period": period,
                                                 "value": value, "label": label[:300], "file_id": file_id}
    return _upsert(session, rows)


def _load_sheet(session, key: str, spec: dict, path: Path, file_id, release: str | None) -> int:
    """A spreadsheet table read by column letter. `org` is the column holding organisation codes, or
    `org_name` one holding names; `values` maps column letter -> [id, label]. With `sum: true` rows for
    the same organisation are added up (practice-level tables)."""
    import openpyxl
    from openpyxl.utils import column_index_from_string as index

    resolve, period = _owner(session), period_end(spec.get("period")) or period_end(release)
    if not period:
        raise ValueError("no period: set `period` under load, or check the release name")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[spec["sheet"]]
    org_at = index(spec["org"]) - 1 if spec.get("org") else None
    name_at = index(spec["org_name"]) - 1 if spec.get("org_name") else None
    values = {index(letter) - 1: pair for letter, pair in (spec.get("values") or {}).items()}
    rows: dict[tuple, dict] = {}
    for r in ws.iter_rows(values_only=True):
        def cell(i, r=r):
            return r[i] if i is not None and i < len(r) else None

        raw = str(cell(org_at) or "").strip()
        code = resolve(raw if re.fullmatch(r"[A-Z0-9]{3,6}", raw) else None, str(cell(name_at) or "") if name_at is not None else None)
        if not code:
            continue
        for i, (measure, label) in values.items():
            value = _number(cell(i))
            if value is None:
                continue
            slot = rows.setdefault((code, measure, period), {"dataset": key, "ods_code": code, "measure": measure, "period": period,
                                                             "value": 0.0, "label": label[:300], "file_id": file_id})
            slot["value"] = slot["value"] + value if spec.get("sum") else value
    wb.close()
    return _upsert(session, rows)


LAYOUTS = {"long": _load_long, "wide": _load_wide, "sheet": _load_sheet}


def load_metrics(session, key: str, cfg: dict, path: Path, file_id: int | None = None, release: str | None = None) -> int:
    """Read organisation-level figures from a file into the metrics table. The default layout is NHS
    England's tidy monthly CSV; `layout: long | wide | sheet` under `load` covers other shapes."""
    spec = cfg.get("load") or {}
    if spec.get("layout") in LAYOUTS:
        return LAYOUTS[spec["layout"]](session, key, spec, path, file_id, release)
    col = COLUMNS | (spec.get("columns") or {})
    breakdowns, measures = set(spec.get("breakdowns") or []), set(spec.get("measures") or [])
    since, resolve = str(spec.get("since") or ""), _owner(session)
    rows: dict[tuple, dict] = {}
    counted: set[tuple] = set()
    for row in _rows(path):
        if row.get(col["breakdown"]) not in breakdowns or row.get(col["measure"]) not in measures:
            continue
        period = _month_end(row.get(col["period_start"], ""), row.get(col["period_end"], ""))
        value = _number(row.get(col["value"]))  # suppressed small numbers are published as "*"
        if value is None or not period or period < since:
            continue
        raw = row[col["org"]].strip().upper()
        code, measure = resolve(raw), row[col["measure"]]
        if not code or (raw, measure, period) in counted:
            continue
        counted.add((raw, measure, period))
        slot = rows.setdefault((code, measure, period), {
            "dataset": key, "ods_code": code, "measure": measure, "label": row.get(col["label"], "")[:300],
            "period": period, "value": 0.0, "file_id": file_id})
        slot["value"] += value  # a merged organisation holds the sum of its predecessors' counts
    return _upsert(session, rows)


def fetch_dataset(session, fetcher: Fetcher, key: str, cfg: dict, load: bool = True, reload: bool = False) -> Result:
    try:
        url, text, release, release_url = find_file(fetcher, cfg)
    except (Blocked, FetchError) as e:
        return Result(key, f"not fetched: {e}", True)
    have = session.query(NationalFile).filter_by(dataset=key, url=url).first()
    if have and (settings.NATIONAL_DIR / have.path).exists():
        message = f"already up to date ({have.release or Path(have.path).name})"
        if load and cfg.get("load") and (reload or not have.rows_loaded):  # downloaded before its figures could be read
            try:
                have.rows_loaded = load_metrics(session, key, cfg, settings.NATIONAL_DIR / have.path, have.id, have.release)
                message += f", {have.rows_loaded:,} figures loaded"
            except Exception as e:
                session.rollback()
                return Result(key, f"{message}; figures could not be read: {e}", True)
            session.commit()
        return Result(key, message)
    name = re.sub(r"[^\w.() -]+", "_", unquote(urlsplit(url).path.rsplit("/", 1)[-1])) or "download"
    folder = settings.NATIONAL_DIR / key / utcnow().strftime("%Y-%m-%d")
    dest = folder / name
    try:
        dl = fetcher.download(url, dest)
    except (Blocked, FetchError) as e:
        return Result(key, f"download failed: {e}", True)
    rec = have or NationalFile(dataset=key, url=url)
    rec.release, rec.release_url, rec.path = release or text, release_url, str(dest.relative_to(settings.NATIONAL_DIR))
    rec.sha256, rec.bytes, rec.fetched_at = dl.sha256, dl.size, utcnow()
    session.add(rec)
    session.flush()
    (folder / f"{name}.metadata.json").write_text(json.dumps({
        "dataset": key, "label": cfg.get("label", key), "release": rec.release, "release_page": release_url, "source_url": url,
        "fetched_at": rec.fetched_at.isoformat(timespec="seconds"), "sha256": dl.sha256, "bytes": dl.size}, indent=2))
    message = f"{rec.release or name}: {dl.size / 1e6:.1f} MB"
    if load and cfg.get("load"):
        try:
            rec.rows_loaded = load_metrics(session, key, cfg, dest, rec.id, rec.release)
            message += f", {rec.rows_loaded:,} figures loaded"
        except Exception as e:
            session.commit()
            return Result(key, f"{message}; figures could not be read: {e}", True)
    session.commit()
    return Result(key, message)


def fetch_all(session, fetcher: Fetcher, only: list[str] | None = None, load: bool = True, reload: bool = False):
    config = load_config()
    for key in only or list(config):
        if key not in config:
            yield Result(key, "not in config/national.yaml", True)
            continue
        yield fetch_dataset(session, fetcher, key, config[key], load, reload)
