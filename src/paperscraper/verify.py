"""Checks on what the tool has been told and what it has collected.

`audit_listings` reads every listing page and says whether it still does its job, so that pages found
automatically do not have to be opened one by one. `tidy` re-applies the current document-type and
date rules to documents already recorded, so a rule change reaches the existing collection.
"""

from __future__ import annotations

import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import urlsplit

from . import corpus, registry, settings
from .dates import publication_date, title_hint, too_far_ahead
from .discover import BOARD_PAGE, _title_from_url, discover_source
from .doctypes import BOARD, PUBLICATIONS, load_doctypes
from .http import Blocked, Fetcher, FetchError
from .models import Document, Mention, Organisation, Page, Source
from .pipeline import HELD, check_date

RECENT_DAYS = 365  # a board-paper listing should show a meeting from the last year
_BOARD_ADDRESS = re.compile(r"board|meeting|agenda|governing", re.IGNORECASE)
_PAPER_WORDS = re.compile(r"board|governing|meeting|papers|agenda|minutes|\benc\b|\bitem\b", re.IGNORECASE)


@dataclass
class Check:
    code: str
    url: str
    type: str
    verdict: str = ""  # ok | retype | redundant | stale | empty | error | blocked | disabled
    detail: str = ""
    urls: set[str] = field(default_factory=set)
    recent: int = 0

    @property
    def working(self) -> bool:
        return self.verdict in ("ok", "retype")


def _read(fetcher: Fetcher, code: str, url: str, options: dict) -> list:
    return discover_source(fetcher, Source(ods_code=code, url=url, options=options))


def check_listing(fetcher: Fetcher, code: str, listing: dict, today: date | None = None) -> Check:
    today = today or date.today()
    options = {k: v for k, v in listing.items() if k != "url"}
    kind = options.get("type") or BOARD
    out = Check(code, listing["url"], kind)
    if options.get("disabled"):
        out.verdict, out.detail = "disabled", "switched off in sources.yaml"
        return out
    try:
        cands = _read(fetcher, code, out.url, options)
    except Blocked as e:
        out.verdict, out.detail = "blocked", str(e)
        return out
    except FetchError as e:
        out.verdict, out.detail = "error", str(e)
        return out
    out.urls = {c.url for c in cands}
    if kind != BOARD:
        out.verdict = "ok" if cands else "empty"
        out.detail = ", ".join(sorted({load_doctypes().label(c.doc_type) for c in cands})) or "no wanted documents on the page"
        return out
    def boardish(c) -> bool:
        return c.kind in ("pack", "agenda", "minutes") or bool(_PAPER_WORDS.search(c.title))

    cutoff = today - timedelta(days=RECENT_DAYS)
    papers = [c for c in cands if boardish(c)]
    out.recent = sum(1 for c in papers if c.meeting_date and c.meeting_date >= cutoff)
    if out.recent:
        out.verdict, out.detail = "ok", f"{out.recent} board papers dated in the last year"
        return out
    # No current board papers. A page saved as a board-paper listing may really be a publications
    # page: see whether it yields annual documents when read as one.
    board_address = bool(BOARD_PAGE.search(out.url) or _BOARD_ADDRESS.search(urlsplit(out.url).path))
    try:
        as_pubs = [] if board_address else _read(fetcher, code, out.url, {**options, "type": PUBLICATIONS})
    except (Blocked, FetchError):
        as_pubs = []
    if as_pubs:
        out.verdict, out.urls = "retype", {c.url for c in as_pubs}
        out.detail = "is a publications page: " + ", ".join(sorted({load_doctypes().label(c.doc_type) for c in as_pubs}))
    elif any(c.meeting_date for c in papers):
        out.verdict, out.detail = "stale", f"{len(papers)} board papers but none dated in the last year"
    elif papers:
        out.verdict, out.detail = "ok", f"{len(papers)} board papers, none with a date on the listing"
    else:
        out.verdict, out.detail = "empty", "no board papers" if cands else "no document links"
    return out


def audit_listings(fetcher: Fetcher, codes: list[str] | None = None, workers: int | None = None, today: date | None = None) -> dict[str, list[Check]]:
    """Read every listing of every active organisation. Returns checks per organisation, with listings
    that add nothing over a better one marked redundant."""
    sources = registry.load_sources_yaml()
    active = {r["ods_code"] for r in registry.load_orgs_csv() if (r["status"] or "active") == "active"}
    todo = [(code, l) for code, entry in sources.items() if code in active and (not codes or code in codes) for l in entry.get("listings") or []]
    with ThreadPoolExecutor(max_workers=max(1, workers or settings.WORKERS)) as pool:
        checks = list(pool.map(lambda t: check_listing(fetcher, t[0], t[1], today), todo))
    out: dict[str, list[Check]] = {}
    for c in checks:
        out.setdefault(c.code, []).append(c)
    for group in out.values():
        for board in (True, False):
            seen: set[str] = set()
            same = [c for c in group if c.working and ((c.type == BOARD and c.verdict == "ok") == board)]
            for c in sorted(same, key=lambda c: -len(c.urls)):
                if c.urls and c.urls <= seen:
                    c.verdict, c.detail = "redundant", "lists nothing that another listing does not"
                seen |= c.urls
    return out


def apply_audit(results: dict[str, list[Check]], today: date | None = None) -> list[str]:
    """Write the audit back to sources.yaml: retype publications pages, drop redundant and dead listings
    where a working one of the same kind remains, and record the check. Returns a line per change."""
    today = today or date.today()
    changes: list[str] = []
    with registry._FILES:
        sources = registry.load_sources_yaml()
        for code, checks in results.items():
            entry = sources.get(code)
            if not entry:
                continue
            by_url = {c.url: c for c in checks}
            board_ok = any(c.verdict == "ok" and c.type == BOARD for c in checks)
            pubs_ok = any(c.verdict == "retype" or (c.verdict == "ok" and c.type != BOARD) for c in checks)
            kept = []
            for l in entry.get("listings") or []:
                c = by_url.get(l["url"])
                if c is None:
                    kept.append(l)
                    continue
                is_board = c.type == BOARD and c.verdict != "retype"
                if c.verdict == "retype":
                    l["type"] = PUBLICATIONS
                    changes.append(f"{code}: {c.url} now read as a publications page")
                elif c.verdict == "redundant" or (c.verdict in ("error", "empty", "stale") and (board_ok if is_board else pubs_ok)):
                    changes.append(f"{code}: removed {c.url} ({c.detail})")
                    continue
                kept.append(l)
            entry["listings"] = kept
            left = [by_url[l["url"]] for l in kept if l["url"] in by_url]
            trouble = [c for c in left if c.verdict in ("error", "empty", "stale", "blocked")]
            entry["checked"] = today.isoformat()
            if not board_ok:
                entry["notes"] = "Automatic check found no working board-paper listing: " + "; ".join(f"{c.url} ({c.detail})" for c in trouble)[:400]
            elif trouble:
                entry["notes"] = "Automatic check: board papers found, but check " + "; ".join(f"{c.url} ({c.detail})" for c in trouble)[:400]
            else:
                entry["notes"] = "Checked automatically: every listing returns current documents."
        registry.write_sources_yaml(sources)
    return changes


# ------------------------------------------------------------------------------------ tidy --
def set_aside(session, doc: Document, reason: str) -> None:
    """Take a collected document out of the analysis without deleting the file: its folder moves to
    data/set-aside/ and its pages and mentions are dropped."""
    if doc.path:
        folder = corpus.doc_dir(doc)
        if folder.exists():
            dest = settings.DATA_DIR / "set-aside" / doc.path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                shutil.rmtree(dest)
            shutil.move(str(folder), dest)
    session.query(Mention).filter_by(document_id=doc.id).delete()
    session.query(Page).filter_by(document_id=doc.id).delete()
    doc.status, doc.error, doc.path = "skipped", reason[:500], None


def refile(session, doc: Document) -> None:
    """Rename a held document's folder after its date or type changed, and bring its files into line."""
    org = session.get(Organisation, doc.ods_code)
    session.query(Mention).filter_by(document_id=doc.id).update({"meeting_date": doc.meeting_date})
    if not doc.path:
        return
    old, new_path = corpus.doc_dir(doc), f"{org.folder}/{corpus.doc_folder_name(doc)}"
    if new_path != doc.path and old.exists():
        target = settings.CORPUS_DIR / new_path
        target.parent.mkdir(parents=True, exist_ok=True)
        old.rename(target)
        doc.path = new_path
    folder = corpus.doc_dir(doc)
    meta = folder / "metadata.json"
    themes = json.loads(meta.read_text()).get("themes", {}) if meta.exists() else {}
    if folder.exists():
        corpus.write_metadata(doc, org, None, themes)
        md = folder / "document.md"
        if md.exists():
            text = md.read_text()
            stamp = doc.meeting_date.isoformat() if doc.meeting_date else "unknown"
            md.write_text(re.sub(r"(?m)^- Meeting date: .*$", f"- Meeting date: {stamp}", text, count=1))


def tidy(session, tax=None) -> dict:
    """Re-apply the current rules to documents already recorded:
    - document types (a link that no longer counts as an annual report is set aside),
    - publication dates and board meeting dates,
    - how many of each annual document are kept."""
    from .signals import rebuild_signals

    doctypes = load_doctypes()
    out = {"retyped": 0, "set_aside": 0, "redated": 0, "reopened": 0}
    touched: set[str] = set()
    retyped_sources = {s.id for s in session.query(Source) if (s.options or {}).get("type")}

    for doc in session.query(Document).filter(Document.status != "duplicate").all():
        held = doc.status in HELD
        from_pubs = doc.source_id in retyped_sources
        if (doc.doc_type or BOARD) != BOARD or from_pubs:
            wording = f"{doc.title} {_title_from_url(doc.url)}"
            new = doctypes.classify(wording)
            if new is None:
                if held:
                    set_aside(session, doc, "not one of the documents collected (see document_types.yaml)")
                    out["set_aside"] += 1
                    touched.add(doc.ods_code)
                elif doc.status == "discovered":
                    doc.status, doc.error = "skipped", "not one of the documents collected"
                continue
            when = publication_date(doc.title) or publication_date(_title_from_url(doc.url))
            if new != doc.doc_type or (when and when != doc.meeting_date):
                out["retyped"] += new != doc.doc_type
                out["redated"] += bool(when and when != doc.meeting_date)
                doc.doc_type, doc.kind = new, "report"
                if when:
                    doc.meeting_date, doc.date_source = when, "title"
                if held:
                    refile(session, doc)
                    touched.add(doc.ods_code)
            continue
        if not held:
            if doc.status == "discovered" and too_far_ahead(doc.meeting_date):
                doc.meeting_date, doc.date_source = None, None
            continue
        before = doc.meeting_date
        if doc.date_source == "context":
            hint = title_hint(doc.title)
            if hint and not too_far_ahead(hint[0]) and (before is None or (before.year, before.month) != (hint[0].year, hint[0].month)):
                doc.meeting_date, doc.date_source = hint[0], "hint"
        pages = [t for (t,) in session.query(Page.text).filter(Page.document_id == doc.id, Page.page_no <= 2).order_by(Page.page_no)]
        check_date(doc, pages)
        if doc.meeting_date != before:
            out["redated"] += 1
            refile(session, doc)
            touched.add(doc.ods_code)
    session.flush()

    # Choices made under the old rules are made again: reopen what was passed over, then keep the best.
    for key, dt in doctypes.types.items():
        if dt.keep is None:
            continue
        passed = session.query(Document).filter(Document.doc_type == key, Document.status == "skipped",
                                                Document.error.like("%edition%"))
        out["reopened"] += passed.update({"status": "discovered", "error": None}, synchronize_session=False)
    session.flush()
    out["set_aside"] += prune(session, touched)
    session.flush()
    if tax is not None:
        for code in touched:
            org = session.get(Organisation, code)
            rebuild_signals(session, code, tax)
            session.flush()
            corpus.write_org_readme(session, org, tax)
    return out


def prune(session, touched: set[str] | None = None) -> int:
    """Where more of an annual document type is held than `keep` allows, set the weakest aside."""
    doctypes = load_doctypes()
    n = 0
    for key, dt in doctypes.types.items():
        if dt.keep is None:
            continue
        by_org: dict[str, list[Document]] = {}
        for doc in session.query(Document).filter(Document.doc_type == key, Document.status.in_(HELD)):
            by_org.setdefault(doc.ods_code, []).append(doc)
        for code, docs in by_org.items():
            docs.sort(key=lambda d: (doctypes.rank(key, f"{d.title} {d.url.rsplit('/', 1)[-1]}"), d.meeting_date or date.min), reverse=True)
            for doc in docs[dt.keep:]:
                set_aside(session, doc, "a better or newer edition is already held")
                n += 1
                if touched is not None:
                    touched.add(code)
    return n
