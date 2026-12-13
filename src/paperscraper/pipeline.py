"""The stages after discovery: fetch, ingest, extract, analyse. Each is safe to re-run."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

from . import corpus, settings
from .analyse import Taxonomy
from .dates import date_from_url, parse_date, too_far_ahead
from .discover import classify
from .doctypes import BOARD, load_doctypes
from .extract import extract
from .http import Blocked, Fetcher, FetchError, sniff_ext
from .models import Document, Mention, Organisation, Page, utcnow
from .signals import rebuild_signals

STAGING = "staging"
HELD = ("fetched", "extracted", "analysed")


def staging_dir() -> Path:
    d = settings.DATA_DIR / STAGING
    d.mkdir(parents=True, exist_ok=True)
    return d


def _staged(doc: Document) -> Path:
    return staging_dir() / f"{doc.id}.{doc.file_ext}"


def _is_duplicate(session, doc: Document, sha: str) -> Document | None:
    return (
        session.query(Document)
        .filter(Document.ods_code == doc.ods_code, Document.sha256 == sha, Document.id != doc.id)
        .first()
    )


def _to_fetch(session, org: Organisation, limit: int) -> list[Document]:
    """Choose what to download: board papers inside the rolling window, newest meetings first, then the
    newest few of each other document type."""
    doctypes = load_doctypes()
    waiting = session.query(Document).filter_by(ods_code=org.ods_code, status="discovered")
    types = [t for (t,) in waiting.with_entities(Document.doc_type).distinct()]
    chosen: list[Document] = []
    for key in sorted(types, key=lambda k: k != BOARD):
        dt = doctypes.get(key)
        of_type = waiting.filter(Document.doc_type == key)
        # The cut-off rolls forward, so documents listed on an earlier run can fall outside it.
        of_type.filter(Document.meeting_date < dt.since()).update(
            {"status": "skipped", "error": f"dated before {dt.since().isoformat()}"}, synchronize_session=False
        )
        dated = of_type.filter(Document.meeting_date.isnot(None)).order_by(Document.meeting_date.desc(), Document.id).all()
        undated = of_type.filter(Document.meeting_date.is_(None)).order_by(Document.id).all()
        if dt.keep is None:
            chosen += dated[:limit] + undated[: settings.MAX_UNDATED_PER_ORG]
            continue
        # Annual documents: only the best `keep`, counting those already held. The main document of the
        # type beats side documents and summaries; among equals the newest wins; undated ones come last.
        def rank(d: Document, key: str = key) -> tuple:
            return (doctypes.rank(key, f"{d.title} {d.url.rsplit('/', 1)[-1]}"), d.meeting_date or date.min)

        held = [rank(d) for d in session.query(Document).filter(
            Document.ods_code == org.ods_code, Document.doc_type == key, Document.status.in_(HELD))]
        undated_taken = 0
        for doc in sorted(dated + undated, key=rank, reverse=True):
            better = sum(1 for h in held if h >= rank(doc))
            if better < dt.keep and (doc.meeting_date or undated_taken < settings.MAX_UNDATED_PER_ORG):
                chosen.append(doc)
                held.append(rank(doc))
                undated_taken += doc.meeting_date is None
            else:
                doc.status, doc.error = "skipped", "a better or newer edition is already held"
    session.commit()  # release the write lock before any download starts
    return chosen[:limit]


def fetch_org(session, fetcher: Fetcher, org: Organisation, log=lambda *a: None, limit: int | None = None) -> int:
    """Download newly discovered documents."""
    docs = _to_fetch(session, org, limit or settings.MAX_FETCH_PER_ORG)
    fetched = blocked = 0
    for doc in docs:
        tmp = staging_dir() / f"{doc.id}.part"
        try:
            dl = fetcher.download(doc.url, tmp)
        except Blocked as e:
            doc.status, doc.error = "blocked", str(e)
            blocked += 1
            log("warn", f"blocked: {doc.url}")
            session.commit()
            if blocked >= 2:  # do not keep knocking on a closed door
                log("warn", "site is refusing downloads; use the manual inbox for this organisation")
                break
            continue
        except FetchError as e:
            doc.status, doc.error = "failed", str(e)
            log("error", f"download failed: {doc.url} ({e})")
            session.commit()
            continue
        doc.sha256, doc.bytes, doc.fetched_at = dl.sha256, dl.size, utcnow()
        if dl.ext not in ("pdf", "docx"):
            tmp.unlink(missing_ok=True)
            doc.status = "failed"
            doc.error = "old .doc format is not supported" if dl.ext == "doc" else "link did not return a PDF or Word file"
            session.commit()
            continue
        twin = _is_duplicate(session, doc, dl.sha256)
        if twin:
            tmp.unlink(missing_ok=True)
            doc.status, doc.error = "duplicate", f"same file as document {twin.id}"
            session.commit()
            continue
        doc.file_ext, doc.status, doc.error = dl.ext, "fetched", None
        tmp.rename(_staged(doc))
        fetched += 1
        session.commit()
    log("info", f"{fetched} downloaded")
    return fetched


def ingest_inbox(session, log=lambda *a: None) -> int:
    """File papers a person has saved into data/inbox/<ODS code>/."""
    n = 0
    if not settings.INBOX_DIR.exists():
        return 0
    for folder in sorted(p for p in settings.INBOX_DIR.iterdir() if p.is_dir()):
        org = session.get(Organisation, folder.name.upper())
        if not org:
            log("warn", f"inbox folder {folder.name} is not a known ODS code")
            continue
        for f in sorted(folder.iterdir()):
            if not f.is_file() or f.name.startswith("."):
                continue
            data = f.read_bytes()
            ext = sniff_ext(data[:2048])
            if ext not in ("pdf", "docx"):
                log("warn", f"{f.name}: not a PDF or Word file, left in the inbox")
                continue
            sha = hashlib.sha256(data).hexdigest()
            if session.query(Document).filter_by(ods_code=org.ods_code, sha256=sha).first():
                f.unlink()
                continue
            title = f.stem.replace("_", " ").replace("-", " ").strip()
            when = date_from_url(f.name)
            doc = Document(
                ods_code=org.ods_code, url=f"manual://{org.ods_code}/{f.name}", title=title, kind=classify(title),
                meeting_date=when, date_source="url" if when else None, status="fetched", sha256=sha,
                bytes=len(data), file_ext=ext, fetched_at=utcnow(),
            )
            session.add(doc)
            session.flush()
            f.rename(_staged(doc))
            n += 1
    session.commit()
    return n


DATE_TOLERANCE = 45  # days a listing's date may differ from the date printed in the paper


def check_date(doc: Document, pages: list[str]) -> bool:
    """Set or correct a board paper's meeting date from its first pages. A date read off the listing's
    surroundings (not the link itself) is replaced when the pack or agenda prints a clearly different
    one: listing pages often show the next meeting's date beside older papers. Returns True if changed."""
    if (doc.doc_type or BOARD) != BOARD:
        return False
    found = parse_date("\n".join(pages[:2])[:4000])
    if too_far_ahead(doc.meeting_date):
        doc.meeting_date, doc.date_source = None, None
    if not found or too_far_ahead(found):
        return False
    if doc.meeting_date is None:
        doc.meeting_date, doc.date_source = found, "content"
        return True
    weak = doc.date_source in ("context", "hint") and doc.kind in ("pack", "agenda")
    if weak and abs((doc.meeting_date - found).days) > DATE_TOLERANCE:
        doc.meeting_date, doc.date_source = found, "content"
        return True
    return False


def extract_doc(session, doc: Document) -> None:
    org = session.get(Organisation, doc.ods_code)
    refiling = doc.path is not None
    src = corpus.doc_dir(doc) / f"source.{doc.file_ext}" if refiling else _staged(doc)
    try:
        ex = extract(src, doc.file_ext)
    except Exception as e:  # a corrupt file should not stop the run
        doc.status, doc.error = "failed", f"could not read file: {e}"[:500]
        return
    check_date(doc, ex.pages)
    doc.page_count, doc.ocr_pages = len(ex.pages), ex.ocr_pages
    session.query(Page).filter_by(document_id=doc.id).delete()
    session.add_all(
        Page(document_id=doc.id, page_no=i, section=ex.section_for(i), text=text)
        for i, text in enumerate(ex.pages, start=1)
    )
    if not refiling:
        doc.path = f"{org.folder}/{corpus.doc_folder_name(doc)}"
        corpus.file_source(src, doc)
    corpus.write_document(doc, org, ex)
    doc.status, doc.error = "extracted", None


def analyse_doc(session, doc: Document, tax: Taxonomy) -> int:
    org = session.get(Organisation, doc.ods_code)
    mentions: list[Mention] = []
    # Matching a long pack takes a while: do it before any write so the database is not held locked.
    for page in session.query(Page).filter_by(document_id=doc.id).order_by(Page.page_no).all():
        for hit in tax.match_page(page.text):
            mentions.append(
                Mention(
                    document_id=doc.id, ods_code=doc.ods_code, meeting_date=doc.meeting_date, page_no=page.page_no,
                    theme=hit.theme, term=hit.term, count=hit.count, weight=hit.weight, snippet=hit.snippet,
                    money=hit.money,
                )
            )
    session.query(Mention).filter_by(document_id=doc.id).delete()
    session.add_all(mentions)
    corpus.write_mentions(doc, org, mentions, tax)
    doc.status, doc.analysed_at = "analysed", utcnow()
    return len(mentions)


def process_org(session, org: Organisation, tax: Taxonomy, log=lambda *a: None, reanalyse: bool = False) -> dict:
    """Extract and analyse everything waiting for one organisation, then refresh its signals and README."""
    out = {"extracted": 0, "analysed": 0, "signals": 0}
    for doc in session.query(Document).filter_by(ods_code=org.ods_code, status="fetched").all():
        extract_doc(session, doc)
        out["extracted"] += doc.status == "extracted"
        session.commit()
    statuses = ["extracted", "analysed"] if reanalyse else ["extracted"]
    for doc in session.query(Document).filter(Document.ods_code == org.ods_code, Document.status.in_(statuses)).all():
        analyse_doc(session, doc, tax)
        out["analysed"] += 1
        session.commit()
    if out["extracted"] or out["analysed"] or reanalyse:
        out["signals"] = rebuild_signals(session, org.ods_code, tax)
        session.flush()
        corpus.write_org_readme(session, org, tax)
        session.commit()
    if out["extracted"] or out["analysed"]:
        log("info", f"{out['extracted']} extracted, {out['analysed']} analysed, {out['signals']} signals")
    return out
