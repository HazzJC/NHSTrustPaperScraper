"""Polite HTTP: one request at a time per host, at a pace that adapts to what each site tolerates.

The fetcher never tries to get past a bot challenge. A challenge or access-denied response raises
`Blocked`, and the caller marks the source so a person can use the manual inbox instead.
"""

from __future__ import annotations

import hashlib
import re
import ssl
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import truststore

from . import settings


class Blocked(Exception):
    """The site refused automated access (bot challenge, 401/403)."""


class FetchError(Exception):
    pass


class Throttled(Exception):
    """The site asked for fewer requests (HTTP 429/503). Retried at the slower pace."""


@dataclass
class Download:
    path: Path
    sha256: str
    size: int
    ext: str | None  # pdf | docx | doc | None when the content is not a document


_CHALLENGE = re.compile(r"just a moment|cf-chl|captcha|attention required|access denied|request unsuccessful", re.IGNORECASE)


def sniff_ext(head: bytes) -> str | None:
    if head.startswith(b"%PDF") or b"%PDF" in head[:1024]:
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "docx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "doc"
    return None


@dataclass
class Pace:
    """One site's pacing state."""

    delay: float  # seconds to leave after the previous request finishes
    floor: float  # never go faster than this
    crawl_delay: float | None = None
    streak: int = 0  # successes since the last change of pace
    requests: int = 0
    throttled: int = 0
    dropped: int = 0
    blocked: int = 0

    @property
    def rejections(self) -> int:
        return self.throttled + self.dropped + self.blocked


SPEED_UP_AFTER = 3  # clean responses in a row before trying a faster pace
SPEED_UP = 0.7  # each step cuts the delay to this fraction
_DROPPED = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


class Fetcher:
    """`delay` is the starting gap between requests to one site (0 turns pacing off, for tests).
    `memory` maps host -> (delay, floor) learned on earlier runs."""

    def __init__(self, delay: float | None = None, client: httpx.Client | None = None, sleep=time.sleep,
                 memory: dict[str, tuple[float, float]] | None = None):
        self.delay = settings.DEFAULT_DELAY if delay is None else delay
        self.sleep = sleep
        self.memory = memory or {}
        # Certificates are checked against the macOS/system trust store, which can complete a chain when
        # a site forgets to send its intermediate certificate. Verification stays on.
        self.client = client or httpx.Client(
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            timeout=settings.TIMEOUT,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=100),
            headers={
                "User-Agent": settings.USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
                "Accept-Language": "en-GB,en;q=0.9",
            },
        )
        self._last: dict[str, float] = {}
        self.paces: dict[str, Pace] = {}
        # One lock per host: organisations are read in parallel, but a single site is only ever
        # asked for one thing at a time, at its own pace.
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock(self, url: str) -> threading.Lock:
        host = urlsplit(url).netloc
        with self._locks_guard:
            return self._locks.setdefault(host, threading.Lock())

    # -- pacing -------------------------------------------------------------------------------
    def _pace(self, url: str) -> Pace:
        """Pacing state for the URL's site, created on first use. Call with the site's lock held."""
        parts = urlsplit(url)
        host = parts.netloc
        if host not in self.paces:
            crawl = None
            if self.delay > 0:
                try:
                    r = self.client.get(f"{parts.scheme}://{host}/robots.txt", timeout=20)
                    if r.status_code == 200:
                        found = [float(x) for x in re.findall(r"(?im)^\s*crawl-delay\s*:\s*(\d+(?:\.\d+)?)", r.text)]
                        if found:
                            crawl = min(max(found), settings.MAX_DELAY)
                except httpx.HTTPError:
                    pass
                self._last[host] = time.monotonic()
            # The floor is MIN_DELAY, or what the site was seen to reject on an earlier run. A stated
            # Crawl-delay is recorded either way but only sets the floor when RESPECT_CRAWL_DELAY is on.
            respect = settings.RESPECT_CRAWL_DELAY
            floor = max((crawl or 0.0) if respect else 0.0, min(settings.MIN_DELAY, self.delay))
            start = max(self.delay, floor)
            if host in self.memory:
                known_delay, known_floor = self.memory[host]
                if not respect and crawl and abs(known_floor - crawl) < 0.01:
                    known_delay = known_floor = 0.0  # that limit was the Crawl-delay, not a rejection
                floor = max(floor, known_floor * 0.9)  # let an old limit ease off gradually
                start = max(floor, min(known_delay, settings.BACKOFF_MAX) if known_delay else start)
            self.paces[host] = Pace(delay=start, floor=floor, crawl_delay=crawl)
        return self.paces[host]

    def _ok(self, url: str) -> None:
        pace = self.paces.get(urlsplit(url).netloc)
        if pace is None:
            return
        pace.requests += 1
        pace.streak += 1
        if pace.streak >= SPEED_UP_AFTER and pace.delay > pace.floor:
            pace.delay, pace.streak = max(pace.floor, pace.delay * SPEED_UP), 0

    def _pushed_back(self, url: str, kind: str, retry_after: float = 0.0) -> None:
        """The site signalled it wants less: slow right down and remember not to go that fast again."""
        pace = self.paces.get(urlsplit(url).netloc)
        if pace is None or self.delay <= 0:
            return
        pace.requests += 1
        pace.streak = 0
        was = max(pace.delay, 0.5)
        if kind == "throttled":
            pace.throttled += 1
            pace.floor = min(settings.BACKOFF_MAX, max(pace.floor, was * 1.5))
            pace.delay = min(settings.BACKOFF_MAX, max(was * 2, retry_after, pace.floor))
        elif kind == "blocked":
            pace.blocked += 1
            pace.floor = min(settings.BACKOFF_MAX, max(pace.floor, was * 4, settings.DEFAULT_DELAY * 4))
            pace.delay = pace.floor
        else:  # dropped connection or timeout: may be a slow server rather than a limit, so ease off less
            pace.dropped += 1
            pace.delay = min(settings.BACKOFF_MAX, max(was * 1.5, pace.floor))

    @contextmanager
    def _turn(self, url: str):
        """Hold this site for one request: wait out its delay since the last request finished, then
        keep every other worker off the site until this request is done."""
        host = urlsplit(url).netloc
        with self._lock(url):
            delay = self._pace(url).delay if self.delay > 0 else 0.0
            gap = time.monotonic() - self._last.get(host, 0)
            if host in self._last and gap < delay:
                self.sleep(delay - gap)
            try:
                yield
            finally:
                self._last[host] = time.monotonic()

    def stats(self) -> dict[str, Pace]:
        return dict(self.paces)

    # -- requests -----------------------------------------------------------------------------
    def _check(self, r: httpx.Response, body_head: str = "") -> None:
        url = str(r.request.url)
        if r.status_code in (401, 403) or r.headers.get("cf-mitigated"):
            self._pushed_back(url, "blocked")
            raise Blocked(f"HTTP {r.status_code} from {r.url.host}")
        if r.status_code in (429, 503):
            if _CHALLENGE.search(body_head):
                self._pushed_back(url, "blocked")
                raise Blocked(f"bot challenge (HTTP {r.status_code}) from {r.url.host}")
            try:
                retry_after = float(r.headers.get("retry-after", 0))
            except ValueError:
                retry_after = 0.0
            self._pushed_back(url, "throttled", min(retry_after, settings.BACKOFF_MAX))
            raise Throttled(f"HTTP {r.status_code}")
        if r.status_code == 404 or r.status_code == 410:
            self._ok(url)  # the site answered properly; the page is just not there
            raise FetchError(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)

    def get_html(self, url: str, tries: int = 3, render: bool = False) -> tuple[str, str]:
        """Return (final_url, html). With `render`, the page is loaded in a headless browser so that
        links added by JavaScript are present; the same per-site delay applies."""
        if render:
            from .render import render_html

            with self._turn(url):
                return render_html(url)
        last: Exception | None = None
        for _attempt in range(tries):
            try:
                # Streamed so a server that trickles a page out cannot hold a run up: httpx's own
                # timeout only limits the gap between chunks, not the whole response.
                chunks: list[bytes] = []
                with self._turn(url), self.client.stream("GET", url) as r:
                    started = time.monotonic()
                    for chunk in r.iter_bytes(1 << 15):
                        chunks.append(chunk)
                        if time.monotonic() - started > settings.PAGE_DEADLINE:
                            raise FetchError(f"page took longer than {settings.PAGE_DEADLINE:.0f} seconds")
                    text = b"".join(chunks).decode(r.charset_encoding or "utf-8", errors="replace")
                self._check(r, text[:3000] if r.status_code >= 400 else "")
                self._ok(url)
                return str(r.url), text
            except (Blocked, FetchError):
                raise
            except Throttled as e:
                last = e  # the next attempt waits out the site's new, slower pace
            except _DROPPED as e:
                last = e
                self._pushed_back(url, "dropped")
            except httpx.HTTPError as e:
                last = e
        # Sites that silently drop non-browser connections look like repeated transport errors.
        raise FetchError(f"{type(last).__name__}: {last}")

    def download(self, url: str, dest: Path, tries: int = 3) -> Download:
        """Stream a file to `dest` and report its hash, size and sniffed type."""
        last: Exception | None = None
        for _attempt in range(tries):
            try:
                with self._turn(url), self.client.stream("GET", url) as r:
                    if r.status_code >= 400:
                        r.read()
                        self._check(r, r.text[:3000])
                    h, size, head, started = hashlib.sha256(), 0, b"", time.monotonic()
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("wb") as f:
                        for chunk in r.iter_bytes(1 << 16):
                            if not head:
                                head = chunk[:2048]
                            size += len(chunk)
                            if size > settings.MAX_BYTES:
                                raise FetchError(f"file larger than {settings.MAX_BYTES} bytes")
                            if time.monotonic() - started > settings.FILE_DEADLINE:
                                raise FetchError(f"download took longer than {settings.FILE_DEADLINE:.0f} seconds")
                            h.update(chunk)
                            f.write(chunk)
                    ext = sniff_ext(head)
                    if ext is None and _CHALLENGE.search(head.decode("latin-1")):
                        self._pushed_back(url, "blocked")
                        raise Blocked(f"bot challenge page instead of a file from {r.url.host}")
                    self._ok(url)
                    return Download(dest, h.hexdigest(), size, ext)
            except (Blocked, FetchError):
                dest.unlink(missing_ok=True)
                raise
            except Throttled as e:
                last = e
                dest.unlink(missing_ok=True)
            except _DROPPED as e:
                last = e
                dest.unlink(missing_ok=True)
                self._pushed_back(url, "dropped")
            except httpx.HTTPError as e:
                last = e
                dest.unlink(missing_ok=True)
        raise FetchError(f"{type(last).__name__}: {last}")
