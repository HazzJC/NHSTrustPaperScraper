"""Find board-paper documents on an organisation's listing pages.

One configurable adapter covers the platforms NHS sites use (WordPress, VerseOne, Concrete CMS,
Umbraco, Drupal): they all publish a page of links, differing only in what a document URL looks
like and whether meetings sit on one page, on paged listings, or on a page per meeting.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

from . import settings
from .dates import combine_with_year, date_from_url, parse_date, parse_day_month, publication_date, title_hint, too_far_ahead
from .doctypes import BOARD, PUBLICATIONS, load_doctypes
from .http import Blocked, Fetcher, FetchError
from .models import Document, Source, utcnow

DOC_EXT = re.compile(r"\.(pdf|docx?)(?:$|[?#])", re.IGNORECASE)
# Download endpoints that carry no file extension.
DOC_PLATFORM = re.compile(
    r"/download_file/(?:view/|view_inline/|force/)?[0-9a-f][0-9a-f-]*(?:/|$)"  # Concrete CMS (numeric or UUID ids)
    r"|/download\.cfm\?.*doc="  # VerseOne (older)
    r"|/download/[^?]*\?(?:.*&)?doc=doc"  # VerseOne
    r"|/documents/\d+/[^/]+/?$"  # various document libraries
    r"|/\d+-[\w-]+/file/?$"  # Joomla document libraries
    r"|/download-attachment/\d+"  # WordPress Download Attachments
    r"|[?&]wpdmdl=\d+"  # WordPress Download Manager
    r"|[?&]format=pdf",
    re.IGNORECASE,
)
SKIP_LINK = re.compile(
    r"privacy|cookie|accessibilit|modern[- ]slavery|complaint|vacanc|recruit|newsletter|leaflet|"
    r"freedom[- ]of[- ]information|easy[- ]read|map|parking|visiting|application[- ]form",
    re.IGNORECASE,
)
_VOLATILE = re.compile(r"(?<=[?&])refresh=[0-9a-f]+&?|[?&]refresh=[0-9a-f]+$", re.IGNORECASE)
BOARDISH = re.compile(r"board|papers|meeting|agenda|minutes|governing|20\d{2}", re.IGNORECASE)
BOARD_PAGE = re.compile(r"board[- ]?(papers|meetings?)|meetings?[- ]and[- ]papers|governing[- ]body|committee", re.IGNORECASE)
PAGER = re.compile(r"[?&](paged|page|pg|p)=\d+|/page/\d+/?$", re.IGNORECASE)
# Site sections a board-paper listing should never wander into, however board-like a link looks.
OFF_TOPIC_PAGE = re.compile(r"/(polic(y|ies)|procedures?|vacanc\w+|jobs?|news|events?|leaflets?|services?)(/|$)", re.IGNORECASE)
NON_PAGE = re.compile(r"\.(jpe?g|png|gif|svg|zip|xlsx?|pptx?|mp[34]|ics|csv)(?:$|\?)", re.IGNORECASE)

_SIZE = re.compile(r"\(?\[?\s*(?:pdf|docx?|word)?[,\s]*\d+(?:\.\d+)?\s?(?:kb|mb|gb)\s*\]?\)?", re.IGNORECASE)
_FORMAT = re.compile(r"\s*[(\[](?:pdf|word|docx?|opens? in)[^)\]]*[)\]]", re.IGNORECASE)
_DATEISH = re.compile(
    r"\d+(?:st|nd|rd|th)?|jan\w*|feb\w*|mar\w*|apr\w*|may|june?|july?|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*|"
    r"mon\w*|tue\w*|wed\w*|thu\w*|fri\w*|pdf|opens in new window", re.IGNORECASE)
_HEADINGS = ["h1", "h2", "h3", "h4", "h5", "h6", "summary", "caption", "button", "th", "strong", "dt"]


@dataclass
class Candidate:
    url: str
    title: str
    kind: str
    meeting_date: date | None
    date_source: str | None
    listing_url: str
    doc_type: str = BOARD


def classify(text: str) -> str:
    t = text.lower()
    if re.search(r"\bminutes?\b", t) and not re.search(r"pack|papers|bundle", t):
        return "minutes"
    if re.search(r"pack|papers|bundle|meeting book|board book|combined|full board", t):
        return "pack"
    if re.search(r"\bagenda\b", t):
        return "agenda"
    return "item"


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _title_from_url(url: str) -> str:
    name = unquote(url.split("?")[0].rstrip("/").rsplit("/", 1)[-1])
    return _clean(re.sub(r"[-_+]+", " ", re.sub(r"\.(pdf|docx?)$", "", name, flags=re.IGNORECASE)))


def _find_date(a, link_text: str, url: str) -> tuple[date | None, str | None]:
    """Listing text beats the URL: upload paths and file names are often wrong. The link's own wording
    beats the text around it: a page often shows the next meeting's date beside older papers."""
    d, src = _listed_date(a, link_text, url)
    if too_far_ahead(d):  # a schedule of future meetings, not the date of these papers
        d, src = None, None
    if src == "link":
        return d, src
    hint = title_hint(link_text)
    if hint and not too_far_ahead(hint[0]):
        when, exact = hint
        if d and (d.year, d.month) == (when.year, when.month) and (not exact or d.day == when.day):
            return d, src  # the surrounding text agrees and may give the exact day
        return when, "hint"
    return d, src


def _listed_date(a, link_text: str, url: str) -> tuple[date | None, str | None]:
    d = parse_date(link_text) or parse_date(a.get("title")) or parse_date(a.get("aria-label"))
    if d:
        return d, "link"
    # Enclosing rows, list items or blocks, working outwards while they are still small enough to be
    # about this one meeting. Nested lists put the date on an outer item and the link on an inner one.
    row_text = ""
    for depth, parent in enumerate(a.parents):
        if depth >= 7 or parent.name in ("body", "main", "table", "tbody"):
            break
        text = _clean(parent.get_text(" "))
        if len(text) > 400:
            break
        row_text = text
        d = parse_date(text)
        if d:
            return d, "context"
        if parent.name in ("tr", "article"):
            break
    heading = None
    for i, h in enumerate(a.find_all_previous(_HEADINGS)):
        if i >= 12:
            break
        text = _clean(h.get_text(" "))
        if not text or len(text) > 200:
            continue
        d = parse_date(text)
        if d and d.day != 1:  # a real meeting-date heading, not just "March 2026"
            return d, "context"
        if heading is None and re.search(r"20\d{2}", text):
            heading = text
    # "25 November" in the link under a "2026" or "2025/26" heading.
    dm = parse_day_month(link_text) or parse_day_month(row_text)
    if dm and heading:
        d = combine_with_year(dm, heading)
        if d:
            return d, "context"
    d = date_from_url(url)
    if d:
        return d, "url"
    if heading:
        d = parse_date(heading)
        if d:
            return d, "context"
    return None, None


@lru_cache(maxsize=1)
def _org_hosts(path: str, mtime: float) -> dict[str, frozenset[str]]:
    """Website host -> the organisations that publish there, from organisations.csv."""
    import csv

    hosts: dict[str, set[str]] = {}
    with open(path) as f:
        for row in csv.DictReader(f):
            host = urlsplit(row.get("website") or "").netloc.lower().removeprefix("www.")
            if host:
                hosts.setdefault(host, set()).add(row["ods_code"])
    return {h: frozenset(c) for h, c in hosts.items()}


def someone_elses(doc_host: str, listing_host: str) -> bool:
    """True when a publications page links to a document on another body's site (a council's strategy,
    a neighbouring trust's plan): that document is not this organisation's."""
    doc_host, listing_host = doc_host.lower().removeprefix("www."), listing_host.lower().removeprefix("www.")
    if doc_host == listing_host:
        return False
    if doc_host.endswith(".gov.uk") and not listing_host.endswith(".gov.uk"):
        return True
    try:
        hosts = _org_hosts(str(settings.ORGS_CSV), settings.ORGS_CSV.stat().st_mtime)
    except OSError:
        return False
    theirs, ours = hosts.get(doc_host), hosts.get(listing_host)
    return bool(theirs and ours and not (theirs & ours))


def parse_listing(html: str, base_url: str, options: dict | None = None) -> tuple[list[Candidate], list[str]]:
    """Return (document candidates, further listing pages worth reading)."""
    options = options or {}
    include = re.compile(options["include"], re.IGNORECASE) if options.get("include") else None
    exclude = re.compile(options["exclude"], re.IGNORECASE) if options.get("exclude") else None
    follow = re.compile(options["follow"], re.IGNORECASE) if options.get("follow") else None
    listing_type = options.get("type") or BOARD
    doctypes = load_doctypes()
    routes = doctypes.routes() if listing_type == PUBLICATIONS else doctypes.get(listing_type).routes
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    base = urlsplit(base_url)
    base_path = re.sub(r"/page/\d+$", "", base.path.rstrip("/"))  # page 2 of a listing has the same children

    cands: dict[str, Candidate] = {}
    pages: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        # Download Manager adds a token that changes on every visit; without it the address is stable.
        url = _VOLATILE.sub("", urldefrag(urljoin(base_url, href))[0])
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            continue
        text = _clean(a.get_text(" "))
        haystack = f"{text} {url}"
        is_doc = bool(DOC_EXT.search(url) or DOC_PLATFORM.search(url))
        if options.get("link_only") and include and include.search(haystack):
            is_doc = True
        if is_doc:
            if (include and not include.search(haystack)) or (exclude and exclude.search(haystack)):
                continue
            if not include and SKIP_LINK.search(haystack):
                continue
            title = text if len(text) >= 4 and not re.fullmatch(r"(download|view|pdf|click here|here)\W*", text, re.IGNORECASE) else ""
            if not title:
                row = a.find_parent(["tr", "li"])
                title = _clean(row.get_text(" "))[:200] if row else ""
            title = _SIZE.sub("", title or _title_from_url(url))
            title = re.sub(r"\s*\([^)]*$", "", _FORMAT.sub("", title)).strip(" .-–—") or _title_from_url(url)
            if listing_type != BOARD:
                # Annual documents: the type comes from the link's wording, the date from the year it covers.
                wording = f"{title} {_title_from_url(url)}"
                doc_type = doctypes.classify(wording) if listing_type == PUBLICATIONS or not include else listing_type
                if doc_type is None or (listing_type != PUBLICATIONS and doc_type != listing_type):
                    continue
                if someone_elses(parts.netloc, base.netloc):
                    continue
                d = publication_date(title) or publication_date(_title_from_url(url))
                if url not in cands:
                    cands[url] = Candidate(url, title[:400], "report", d, "title" if d else None, base_url, doc_type)
                continue
            d, src = _find_date(a, text, url)
            kind = classify(f"{title} {_title_from_url(url)}")
            if d and re.match(r"(download|view|read|click|open)\b", title, re.IGNORECASE):  # "Download the papers"
                title = f"Board {'papers' if kind in ('pack', 'item') else kind} {d.day} {d:%B %Y}"
            elif len(re.sub(r"[^a-z]", "", _DATEISH.sub("", title.lower()))) < 4:  # the link text is only a date
                title = f"Board {'papers' if kind in ('pack', 'item') else kind} {title}"
            if url not in cands:
                cands[url] = Candidate(url, title[:400], kind, d, src, base_url)
            continue
        # Not a document: maybe another listing page.
        if parts.netloc != base.netloc or NON_PAGE.search(url) or url.rstrip("/") == base_url.rstrip("/"):
            continue
        path = parts.path.rstrip("/")
        if follow:
            ok = bool(follow.search(url))
        elif listing_type != BOARD:
            ok = bool(routes and routes.search(f"{text} {parts.path}")) and not BOARD_PAGE.search(f"{text} {parts.path}")
        else:
            child = bool(base_path) and path.startswith(base_path + "/")
            pager = bool(PAGER.search(url)) and path.startswith(base_path)
            ok = pager or (child and bool(BOARDISH.search(haystack)) and not OFF_TOPIC_PAGE.search(path[len(base_path):]))
            # Page-per-meeting sites often file each meeting beside the index rather than under it:
            # a link that names a board meeting and carries its date is followed wherever it sits.
            if not ok and re.search(r"board|governing", haystack, re.IGNORECASE) and not OFF_TOPIC_PAGE.search(path):
                ok = bool(parse_date(text) or date_from_url(url) or title_hint(text))
        if ok and url not in pages:
            when = (parse_date(text) or date_from_url(url)) if listing_type == BOARD else None
            if when and when < settings.SINCE:  # a page for a meeting too old to collect
                continue
            pages.append(url)
    return list(cands.values()), pages


def discover_source(fetcher: Fetcher, source: Source, max_pages: int | None = None) -> list[Candidate]:
    """Read a listing and the pages it leads to (two levels deep, capped)."""
    max_pages = max_pages or settings.MAX_LISTING_PAGES
    options = dict(source.options or {})
    render = bool(options.get("render"))
    board = (options.get("type") or BOARD) == BOARD
    queue: list[tuple[str, int]] = [(source.url, 0)]
    seen: set[str] = set()
    found: dict[str, Candidate] = {}
    started = time.monotonic()
    # A time budget as well as a page cap: a slow site with many sub-pages must not hold up a run.
    while queue and len(seen) < max_pages and (not seen or time.monotonic() - started < settings.SOURCE_BUDGET):
        url, depth = queue.pop(0)
        key = url.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        try:
            final_url, html = fetcher.get_html(url, render=render)
        except (Blocked, FetchError):
            if depth == 0:
                raise
            continue
        cands, pages = parse_listing(html, final_url, options)
        for c in cands:
            found.setdefault(c.url, c)
        if depth < int(options.get("depth", 2 if board else 1)):
            # Meeting pages go to the front and "next page" links to the back, so the newest meetings
            # are read before the page cap is reached. Paged listings keep their depth so they can run on.
            children = [(p, depth + 1) for p in pages if not PAGER.search(p)]
            # Listings run newest first: once a page holds only meetings before the cut-off, stop paging.
            dates = [c.meeting_date for c in cands if c.meeting_date]
            past_window = board and bool(dates) and max(dates) < settings.SINCE
            queue = children + queue + ([] if past_window else [(p, depth) for p in pages if PAGER.search(p)])
    return list(found.values())


def record_candidates(session, source: Source, cands: list[Candidate]) -> int:
    """Insert new documents; fill in details that were missing. Returns the number of new ones."""
    existing = {d.url: d for d in session.query(Document).filter_by(ods_code=source.ods_code)}
    doctypes = load_doctypes()
    new = 0
    for c in cands:
        doc = existing.get(c.url)
        since = doctypes.get(c.doc_type).since()
        if doc is None:
            doc = Document(
                ods_code=source.ods_code, source_id=source.id, url=c.url, listing_url=c.listing_url,
                title=c.title, kind=c.kind, meeting_date=c.meeting_date, date_source=c.date_source, doc_type=c.doc_type,
            )
            if c.meeting_date and c.meeting_date < since:
                doc.status = "skipped"
                doc.error = f"dated before {since.isoformat()}"
            session.add(doc)
            existing[c.url] = doc
            new += 1
        elif doc.meeting_date is None and c.meeting_date:
            doc.meeting_date, doc.date_source = c.meeting_date, c.date_source
            if doc.status == "discovered":  # not downloaded yet: take the better title and apply the cut-off
                doc.title = c.title
                if c.meeting_date < since:
                    doc.status, doc.error = "skipped", f"dated before {since.isoformat()}"
    return new


def _retry_in_browser(fetcher: Fetcher, source: Source, log) -> list[Candidate]:
    """A page that loads but shows no documents may build its list with JavaScript: read it once in a
    browser, and if that works remember to use the browser for this listing from now on."""
    from . import registry, render

    if not render.available():
        return []
    source.options = {**(source.options or {}), "render": True}
    try:
        cands = discover_source(fetcher, source, max_pages=3)  # enough to tell whether a browser helps
    except (Blocked, FetchError):
        cands = []
    if cands:
        log("warn", "listing needs a browser to show its links; saved `render: true` for it")
        registry.update_listing(source.ods_code, source.url, render=True)
    else:
        source.options = {k: v for k, v in source.options.items() if k != "render"}
    return cands


def run_discovery(session, fetcher: Fetcher, source: Source, log=lambda *a: None) -> int:
    source.last_checked = utcnow()
    try:
        cands = discover_source(fetcher, source)
    except Blocked as e:
        source.status, source.last_error = "blocked", str(e)
        source.failures += 1
        log("warn", f"blocked: {e}")
        return 0
    except FetchError as e:
        source.status, source.last_error = "error", str(e)
        source.failures += 1
        log("error", f"listing failed: {e}")
        return 0
    if not cands and not (source.options or {}).get("render"):
        cands = _retry_in_browser(fetcher, source, log)
    new = record_candidates(session, source, cands)
    source.last_count = len(cands)
    if cands:
        source.status, source.last_ok, source.failures, source.last_error = "ok", utcnow(), 0, None
    else:
        source.status, source.last_error = "empty", "no document links found on the listing"
        source.failures += 1
    log("info", f"{len(cands)} links, {new} new")
    return new
