"""Find an organisation's board-papers page when the configured one is missing or broken.

Starts at the organisation's home page, follows the few links that look like routes to board
papers (two hops at most), and ranks the pages reached by how many board-paper documents they list.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

from . import settings
from .discover import NON_PAGE, parse_listing
from .http import Blocked, Fetcher, FetchError

STRONG = re.compile(r"board[- ]?(of[- ]directors[- ]?)?(papers|meetings?)|meetings?[- ]and[- ]papers|papers[- ]and[- ]minutes|"
                    r"trust[- ]?board|governing[- ]body|icb[- ]board|board[- ]in[- ]public|public[- ]board", re.IGNORECASE)
ROUTE = re.compile(r"about|who[- ]we[- ]are|board|governance|corporate|publications|meetings|how[- ]we[- ]work|our[- ]trust|"
                   r"key[- ]documents", re.IGNORECASE)
PAPERISH = re.compile(r"board|agenda|papers|minutes|pack|bundle", re.IGNORECASE)


def _links(html: str, base_url: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    host = urlsplit(base_url).netloc.removeprefix("www.")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        url = urldefrag(urljoin(base_url, a["href"].strip()))[0]
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.netloc.removeprefix("www.") != host:
            continue
        if NON_PAGE.search(url) or re.search(r"\.(pdf|docx?)(?:$|\?)", url, re.IGNORECASE) or url in seen:
            continue
        seen.add(url)
        out.append((url, re.sub(r"\s+", " ", a.get_text(" ")).strip()))
    return out


def _rank(links: list[tuple[str, str]], pattern: re.Pattern, limit: int) -> list[str]:
    scored = []
    for url, text in links:
        hay = f"{text} {urlsplit(url).path}"
        n = len(pattern.findall(hay))
        if n:
            scored.append((-n, len(url), url))
    return [u for _, _, u in sorted(scored)[:limit]]


def find_listing(fetcher: Fetcher, website: str, max_pages: int = 14) -> list[tuple[str, int]]:
    """Return candidate listing pages as (url, number of board-paper documents), best first."""
    try:
        home_url, home = fetcher.get_html(website)
    except (Blocked, FetchError):
        return []
    home_links = _links(home, home_url)
    queue = _rank(home_links, STRONG, 4) + _rank(home_links, ROUTE, 5)
    visited: set[str] = {home_url.rstrip("/")}
    results: dict[str, int] = {}
    second_hop_done = False
    started = time.monotonic()
    while queue and len(visited) < max_pages and time.monotonic() - started < settings.SOURCE_BUDGET:
        url = queue.pop(0)
        if url.rstrip("/") in visited:
            continue
        visited.add(url.rstrip("/"))
        try:
            final_url, html = fetcher.get_html(url)
        except (Blocked, FetchError):
            continue
        cands, pages = parse_listing(html, final_url)
        papers = sum(1 for c in cands if PAPERISH.search(f"{c.title} {c.url}"))
        on_topic = bool(STRONG.search(f"{urlsplit(final_url).path} {BeautifulSoup(html, 'lxml').title or ''}"))
        if papers >= 2 or (on_topic and (papers or len(pages) >= 3)):
            # A page-per-meeting index has few documents itself but many meeting pages.
            results[final_url] = papers + (len(pages) if on_topic else 0)
        strong_here = [u for u in _rank(_links(html, final_url), STRONG, 4) if u.rstrip("/") not in visited]
        if strong_here and not second_hop_done:
            queue = strong_here + queue
            second_hop_done = len(results) > 0
    # A page for one meeting is not the listing: use the index it sits under, so later meetings are found.
    for url in list(results):
        index = _index_of(url)
        if not index or index.rstrip("/") == url.rstrip("/"):
            continue
        if index not in results:
            try:
                final_url, html = fetcher.get_html(index)
                cands, pages = parse_listing(html, final_url)
            except (Blocked, FetchError):
                continue
            if not (cands or pages):
                continue
            index = final_url
        results[index] = results.get(index, 0) + results.pop(url) + 1
    return sorted(results.items(), key=lambda kv: -kv[1])


_ONE_MEETING = re.compile(
    r"(?:^|[-_/])(?:\d{1,2}(?:st|nd|rd|th)?[-_ ])?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?:[-_ ]20\d\d)?(?:$|[-_/])"
    r"|20\d\d|^\d+$|^navigate$", re.IGNORECASE)


def _index_of(url: str) -> str | None:
    """The listing a single-meeting page belongs to: its address with trailing dated parts removed."""
    parts = urlsplit(url)
    segments = [s for s in parts.path.split("/") if s]
    kept = list(segments)
    while kept and _ONE_MEETING.search(kept[-1]):
        kept.pop()
    if len(kept) == len(segments) or not kept:
        return None
    return f"{parts.scheme}://{parts.netloc}/{'/'.join(kept)}/"


def find_publications(fetcher: Fetcher, website: str, max_pages: int = 10) -> list[tuple[str, int]]:
    """Pages that list annual reports, quality accounts or strategies, as (url, documents found), best first."""
    from .doctypes import PUBLICATIONS, load_doctypes

    routes = load_doctypes().routes()
    try:
        home_url, home = fetcher.get_html(website)
    except (Blocked, FetchError):
        return []
    queue = _rank(_links(home, home_url), routes, 8)
    visited: set[str] = {home_url.rstrip("/")}
    results: dict[str, int] = {}
    hops = 0
    started = time.monotonic()
    while queue and len(visited) < max_pages and time.monotonic() - started < settings.SOURCE_BUDGET:
        url = queue.pop(0)
        if url.rstrip("/") in visited or STRONG.search(urlsplit(url).path):
            continue
        visited.add(url.rstrip("/"))
        try:
            final_url, html = fetcher.get_html(url)
        except (Blocked, FetchError):
            continue
        cands, _ = parse_listing(html, final_url, {"type": PUBLICATIONS})
        if cands:
            results[final_url] = len(cands)
        if hops < 2:  # look one level further from the first couple of hub pages
            hops += 1
            queue += [u for u in _rank(_links(html, final_url), routes, 4) if u.rstrip("/") not in visited]
    return sorted(results.items(), key=lambda kv: -kv[1])
