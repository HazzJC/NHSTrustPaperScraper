"""Headless-browser fallback for listing pages that build their links with JavaScript.

Needs the browser itself once per machine: `uv run playwright install chromium`. The browser is
only used to read a page that loads normally; a refusal or bot challenge still raises `Blocked`.

The browser runs in a separate process with a hard time limit. A page that never settles, opens a
dialog or wedges the browser is killed and reported as a failure instead of stalling the run.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

from . import settings
from .http import Blocked, FetchError

_CHALLENGE_TEXT = re.compile(r"just a moment|verify you are human|attention required|access denied|request unsuccessful", re.IGNORECASE)
HARD_LIMIT = 90  # seconds for the whole browser visit


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def render_html(url: str, timeout: float | None = None) -> tuple[str, str]:
    """Return (final_url, html after scripts have run)."""
    limit = timeout or HARD_LIMIT
    try:
        proc = subprocess.run([sys.executable, "-m", "paperscraper.render", url], capture_output=True, timeout=limit, check=False)
    except subprocess.TimeoutExpired as e:
        raise FetchError(f"browser did not finish loading the page within {limit:.0f} seconds") from e
    try:
        out = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except ValueError as e:
        raise FetchError(f"browser failed: {proc.stderr.decode(errors='replace').strip().splitlines()[-1:] or 'no output'}") from e
    if out.get("blocked"):
        raise Blocked(out["blocked"])
    if out.get("error"):
        raise FetchError(out["error"])
    return out["url"], out["html"]


def _visit(url: str) -> dict:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        return {"error": "page needs a browser: run `uv sync`"}
    ms = min(settings.TIMEOUT, 45) * 1000
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(locale="en-GB")
                page.on("dialog", lambda d: d.dismiss())
                response = page.goto(url, wait_until="domcontentloaded", timeout=ms)
                try:
                    page.wait_for_load_state("networkidle", timeout=12000)
                except Error:
                    pass  # pages that never go quiet still have their content by now
                status = response.status if response else 0
                title = page.title()
                head = f"{title} {page.inner_text('body', timeout=5000)[:1500]}"
                if status in (401, 403) or (status in (429, 503) and _CHALLENGE_TEXT.search(head)):
                    return {"blocked": f"HTTP {status} from {url} (browser)"}
                if _CHALLENGE_TEXT.search(title):
                    return {"blocked": f"bot challenge page from {url} (browser)"}
                if status >= 400:
                    return {"error": f"HTTP {status}"}
                return {"url": page.url, "html": page.content()}
            finally:
                browser.close()
    except Error as e:
        if "playwright install" in str(e):
            return {"error": "page needs a browser: run `uv run playwright install chromium` once"}
        return {"error": f"browser could not load the page: {str(e).splitlines()[0][:200]}"}


if __name__ == "__main__":
    sys.stdout.write(json.dumps(_visit(sys.argv[1])))
