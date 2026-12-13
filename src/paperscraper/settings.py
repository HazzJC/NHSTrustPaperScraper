"""Paths and tunables. Anything here can be overridden in a local .env file."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(os.environ.get("PAPERSCRAPER_ROOT", Path(__file__).resolve().parents[2]))
load_dotenv(ROOT / ".env")

CONFIG_DIR = ROOT / "config"
DATA_DIR = Path(os.environ.get("PAPERSCRAPER_DATA", ROOT / "data"))
CORPUS_DIR = DATA_DIR / "corpus"
INBOX_DIR = DATA_DIR / "inbox"
PACKS_DIR = DATA_DIR / "packs"
EXPORT_DIR = DATA_DIR / "exports"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "paperscraper.db"

ORGS_CSV = CONFIG_DIR / "organisations.csv"
SOURCES_YAML = CONFIG_DIR / "sources.yaml"
# The taxonomy is the only place that says what the tool cares about. config/taxonomy.yaml is the shared
# example. A config/taxonomy.local.yaml, which git ignores, is used instead when it exists, so your own
# themes and product names stay on this machine. PAPERSCRAPER_TAXONOMY overrides both.
_LOCAL_TAXONOMY = CONFIG_DIR / "taxonomy.local.yaml"
TAXONOMY_YAML = Path(os.environ.get("PAPERSCRAPER_TAXONOMY") or (_LOCAL_TAXONOMY if _LOCAL_TAXONOMY.exists() else CONFIG_DIR / "taxonomy.yaml"))
DOCTYPES_YAML = CONFIG_DIR / "document_types.yaml"
NATIONAL_YAML = CONFIG_DIR / "national.yaml"
NATIONAL_DIR = DATA_DIR / "national"
DIGEST_DIR = DATA_DIR / "digests"

ORG_TYPE_LABELS = {
    "mh_trust": "Mental health trust", "icb": "Integrated care board", "acute_trust": "Acute trust",
    "community_trust": "Community trust", "ambulance_trust": "Ambulance trust",
}


def org_type_label(key: str) -> str:
    return ORG_TYPE_LABELS.get(key, (key or "").replace("_", " ").capitalize())


# A plain browser user agent: the tool sends no name or contact details.
USER_AGENT = os.environ.get(
    "PAPERSCRAPER_USER_AGENT",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.5 Safari/605.1.15",
)

# Pacing is per site and adapts. Each site starts at DEFAULT_DELAY seconds between requests, speeds up
# towards MIN_DELAY while it keeps answering, and slows down sharply when it pushes back (HTTP 429/503,
# dropped connections). What each site tolerated is remembered for the next run. BACKOFF_MAX caps how
# slow a site can get. A site's own robots.txt Crawl-delay is recorded but only used as the fastest pace
# when RESPECT_CRAWL_DELAY is on (then capped at MAX_DELAY).
DEFAULT_DELAY = float(os.environ.get("PAPERSCRAPER_DELAY", "3"))
MIN_DELAY = float(os.environ.get("PAPERSCRAPER_MIN_DELAY", "1"))
MAX_DELAY = float(os.environ.get("PAPERSCRAPER_MAX_DELAY", "30"))
RESPECT_CRAWL_DELAY = os.environ.get("PAPERSCRAPER_RESPECT_CRAWL_DELAY", "0").strip().lower() in ("1", "true", "yes", "on")
BACKOFF_MAX = float(os.environ.get("PAPERSCRAPER_BACKOFF_MAX", "120"))
# Scanned pages are read with the Mac's built-in text recognition: "fast" (default, about 0.1s a page),
# "accurate" (about 2s a page) or "off" to leave them unread.
OCR = os.environ.get("PAPERSCRAPER_OCR", "fast").strip().lower()
TIMEOUT = float(os.environ.get("PAPERSCRAPER_TIMEOUT", "60"))
# Whole-response limits, so one slow site cannot stall a run.
PAGE_DEADLINE = float(os.environ.get("PAPERSCRAPER_PAGE_DEADLINE", "120"))
FILE_DEADLINE = float(os.environ.get("PAPERSCRAPER_FILE_DEADLINE", "900"))
MAX_BYTES = int(os.environ.get("PAPERSCRAPER_MAX_BYTES", str(200 * 1024 * 1024)))

# Papers for meetings before the cut-off are recorded but not downloaded. By default the cut-off rolls:
# today minus PAPERSCRAPER_MONTHS. Set PAPERSCRAPER_SINCE (YYYY-MM-DD) to fix it at a date instead.
MONTHS = int(os.environ.get("PAPERSCRAPER_MONTHS", "3"))


def months_ago(today: date, months: int) -> date:
    y, m = divmod(today.year * 12 + today.month - 1 - months, 12)
    return date(y, m + 1, min(today.day, 28))


SINCE = date.fromisoformat(os.environ["PAPERSCRAPER_SINCE"]) if os.environ.get("PAPERSCRAPER_SINCE") else months_ago(date.today(), MONTHS)
# Cap on downloads per organisation per run, so a first run never hammers one site.
MAX_FETCH_PER_ORG = int(os.environ.get("PAPERSCRAPER_MAX_FETCH_PER_ORG", "40"))
# Papers whose meeting date is unknown until they are opened: fetch only a few per run.
MAX_UNDATED_PER_ORG = int(os.environ.get("PAPERSCRAPER_MAX_UNDATED_PER_ORG", "2"))
# Cap on listing pages (the listing itself plus followed or paginated pages) per source.
MAX_LISTING_PAGES = int(os.environ.get("PAPERSCRAPER_MAX_LISTING_PAGES", "30"))
# Seconds allowed for reading one listing and the pages it leads to.
SOURCE_BUDGET = float(os.environ.get("PAPERSCRAPER_SOURCE_BUDGET", "240"))
# Organisations read and downloaded at once (threads: they mostly wait on the network). Each site still
# gets one request at a time at its own pace.
WORKERS = int(os.environ.get("PAPERSCRAPER_WORKERS", "24"))
# Processes that read and tag downloaded documents (CPU work, kept off the download threads).
ANALYSE_WORKERS = int(os.environ.get("PAPERSCRAPER_ANALYSE_WORKERS", str(max(2, (os.cpu_count() or 4) - 2))))
# After this many failed readings in a row, a run looks for the listing's new address by itself.
HEAL_AFTER = int(os.environ.get("PAPERSCRAPER_HEAL_AFTER", "2"))


def ensure_dirs() -> None:
    for d in (DATA_DIR, CORPUS_DIR, INBOX_DIR, PACKS_DIR, EXPORT_DIR, LOG_DIR, NATIONAL_DIR, DIGEST_DIR):
        d.mkdir(parents=True, exist_ok=True)
