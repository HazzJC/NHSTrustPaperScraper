"""Organisation registry.

`build_registry` asks the NHS Organisation Data Service (ODS) for trusts and ICBs, matches the
seed list of mental health trusts to ODS codes by name, and writes two hand-editable files:

* config/organisations.csv  - one row per organisation in scope
* config/sources.yaml       - board-paper listing URLs per organisation

`sync_registry` loads those files into the database. The files are the source of truth; edit
them by hand and re-run `papers registry sync`.
"""

from __future__ import annotations

import csv
import json
import re
import threading
from datetime import date
from pathlib import Path

import httpx
import yaml

from . import settings
from .models import Organisation, Source

ORD = "https://directory.spineservices.nhs.uk/ORD/2-0-0"
ORG_FIELDS = ["ods_code", "name", "org_type", "website", "icb_name", "status", "successor_code"]

_STOP = {"nhs", "foundation", "trust", "the", "and", "of", "integrated", "care", "board", "icb", "ft"}


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    s = re.sub(r"-(nhs-foundation-trust|nhs-trust|integrated-care-board|icb)$", "", s)
    return re.sub(r"^nhs-", "", s)[:80]


def name_key(name: str) -> tuple[str, ...]:
    """Key for matching names across lists ("&" vs "and", FT vs Foundation Trust). Word order matters:
    "North West London" and "West and North London" are different ICBs."""
    words = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("&", " and ")).split()
    return tuple(w for w in words if w not in _STOP)


# Seed names that no longer match the NHS directory (renamed organisations).
ALIASES = {"Sheffield Health & Social Care NHS Foundation Trust": "TAH"}


def title_name(ods_name: str) -> str:
    """ODS names are upper case; make them readable."""
    small = {"and", "of", "the", "in", "for"}
    out = []
    for i, w in enumerate(ods_name.split()):
        lw = w.lower()
        if w in {"NHS", "ICB"}:
            out.append(w)
        elif lw in small and i:
            out.append(lw)
        else:
            out.append("-".join(p.capitalize() for p in lw.split("-")))
    return " ".join(out).replace("Integrated Care Board", "ICB")


def _legal_end(org: dict, role_id: str | None = None) -> date | None:
    dates = org.get("Date", [])
    if role_id:
        for role in org.get("Roles", {}).get("Role", []):
            if role.get("id") == role_id:
                dates = role.get("Date", [])
    for d in dates:
        if d.get("Type") == "Legal" and d.get("End"):
            return date.fromisoformat(d["End"])
    return None


def _successor(org: dict) -> str | None:
    for s in org.get("Succs", {}).get("Succ", []):
        if s.get("Type") == "Successor":
            return s["Target"]["OrgId"]["extension"]
    return None


def _website(org: dict) -> str | None:
    for c in org.get("Contacts", {}).get("Contact", []):
        if c.get("type") == "http":
            url = c["value"].strip()
            if not url.lower().startswith("http"):
                url = "https://" + url
            scheme, rest = url.split("://", 1)
            host, _, path = rest.partition("/")
            return f"{scheme.lower()}://{host.lower()}/{path}"
    return None


class OdsClient:
    """Thin wrapper so the ORD API (retiring September 2027) can be swapped for its successor."""

    def __init__(self, client: httpx.Client | None = None):
        self.client = client or httpx.Client(timeout=60)

    def search(self, **params) -> list[dict]:
        out, offset = [], 0
        while True:
            page = {**params, "Limit": 1000} | ({"Offset": offset} if offset else {})
            r = self.client.get(f"{ORD}/organisations", params=page)
            r.raise_for_status()
            batch = r.json().get("Organisations", [])
            out += batch
            if len(batch) < 1000:
                return out
            offset += 1000

    def get(self, code: str) -> dict:
        r = self.client.get(f"{ORD}/organisations/{code}")
        r.raise_for_status()
        return r.json()["Organisation"]


def build_registry(seed_dir: Path, ods: OdsClient | None = None, today: date | None = None) -> dict:
    """Write organisations.csv and sources.yaml from ODS plus the seed JSON files."""
    ods = ods or OdsClient()
    today = today or date.today()
    trusts_seed = json.loads((seed_dir / "mental_health_trusts.json").read_text())
    icbs_seed = json.loads((seed_dir / "icb_config.json").read_text())

    existing = load_sources_yaml()
    rows: list[dict] = []
    sources: dict[str, dict] = {}
    unmatched: list[str] = []

    # --- mental health trusts: seed names matched to ODS trust records -----------------------
    ods_trusts = ods.search(PrimaryRoleId="RO197") + ods.search(PrimaryRoleId="RO107")
    by_key: dict[tuple, dict] = {}
    by_code = {t["OrgId"]: t for t in ods_trusts}
    for t in ods_trusts:
        by_key.setdefault(name_key(t["Name"]), t)
    for seed in trusts_seed:
        key = name_key(seed["name"])
        hit = by_code.get(ALIASES.get(seed["name"], "")) or by_key.get(key)
        if not hit:  # fall back to the closest name sharing most words
            scored = sorted(
                ((len(set(key) & set(k)) / max(len(set(key) | set(k)), 1), t) for k, t in by_key.items()),
                key=lambda x: -x[0],
            )
            hit = scored[0][1] if scored and scored[0][0] >= 0.6 else None
        if not hit:
            unmatched.append(seed["name"])
            continue
        detail = ods.get(hit["OrgId"])
        end = _legal_end(detail)
        closed = bool(end and end < today)
        rows.append(
            {
                "ods_code": hit["OrgId"],
                "name": seed["name"],
                "org_type": "mh_trust",
                "website": seed.get("url") or _website(detail) or "",
                "icb_name": seed.get("icb_name", ""),
                "status": "closed" if closed else "active",
                "successor_code": _successor(detail) or "",
            }
        )
        sources[hit["OrgId"]] = {"name": seed["name"], "listings": [{"url": u} for u in seed.get("start_urls", [])]}

    # --- ICBs: every ODS record with the ICB role; seed URLs matched by name ------------------
    seed_icb = {name_key(s["name"]): s for s in icbs_seed}
    for o in ods.search(NonPrimaryRoleId="RO318"):
        detail = ods.get(o["OrgId"])
        end = _legal_end(detail, "RO318") or _legal_end(detail)
        closed = bool(end and end < today)
        seed = seed_icb.get(name_key(o["Name"]))
        name = seed["name"] if seed else title_name(o["Name"])
        rows.append(
            {
                "ods_code": o["OrgId"],
                "name": name,
                "org_type": "icb",
                "website": (seed or {}).get("url") or _website(detail) or "",
                "icb_name": "",
                "status": "closed" if closed else "active",
                "successor_code": _successor(detail) or "",
            }
        )
        sources[o["OrgId"]] = {"name": name, "listings": [{"url": u} for u in (seed or {}).get("start_urls", [])]}

    # Merged ICBs usually keep publishing on a predecessor's site, so a successor with no listing
    # of its own inherits its predecessors' pages until someone checks them.
    had_own = {code for code, entry in sources.items() if entry["listings"]}
    for r in rows:
        succ = r["successor_code"]
        if r["org_type"] != "icb" or r["status"] != "closed" or succ not in sources or succ in had_own:
            continue
        target = sources[succ]
        have = {l["url"] for l in target["listings"]}
        target["listings"] += [dict(l) for l in sources[r["ods_code"]]["listings"] if l["url"] not in have]
        target["notes"] = "Listings inherited from predecessor ICBs; check where the merged board publishes."

    # Keep anything already curated by hand.
    for code, entry in existing.items():
        if entry.get("verified") or code not in sources:
            sources[code] = entry

    rows.sort(key=lambda r: (r["org_type"], r["name"]))
    settings.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with settings.ORGS_CSV.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ORG_FIELDS)
        w.writeheader()
        w.writerows(rows)
    order = [r["ods_code"] for r in rows]
    ordered = {c: sources[c] for c in order if c in sources} | {c: v for c, v in sources.items() if c not in order}
    write_sources_yaml(ordered)
    return {
        "trusts": sum(r["org_type"] == "mh_trust" for r in rows),
        "icbs_active": sum(r["org_type"] == "icb" and r["status"] == "active" for r in rows),
        "icbs_closed": sum(r["org_type"] == "icb" and r["status"] == "closed" for r in rows),
        "unmatched": unmatched,
        "no_listing": [r["name"] for r in rows if r["status"] == "active" and not sources[r["ods_code"]]["listings"]],
    }


SOURCES_HEADER = """\
# Board-paper listing pages, keyed by ODS code. Hand-editable; run `papers registry sync` after changes.
#
#   listings:            pages that link to documents
#     - url:             the listing page
#       type: KEY        what the page lists: omit for board papers; `publications` to pick out annual
#                        reports, quality accounts and strategies; or one key from document_types.yaml
#       render: true     load the page in a headless browser (for lists built by JavaScript)
#       depth: N         how many levels of linked pages to read (default 2)
#       disabled: true   keep the entry but do not read it
#       follow: REGEX    also read linked pages whose URL matches (page-per-meeting sites)
#       paginate: PARAM  query parameter for paged listings, e.g. "paged"
#       include: REGEX   only keep document links whose text or URL matches
#       exclude: REGEX   drop document links whose text or URL matches
#       link_only: true  treat every matching link as a document even without a file extension
#   verified: true       set once a person has checked the listings; protects them from automatic changes
#   checked: DATE        when `papers registry verify` last read the listings; `notes` holds what it found
#   notes:               free text
"""


def load_sources_yaml() -> dict[str, dict]:
    if not settings.SOURCES_YAML.exists():
        return {}
    return yaml.safe_load(settings.SOURCES_YAML.read_text()) or {}


def write_sources_yaml(sources: dict[str, dict]) -> None:
    body = yaml.safe_dump(sources, sort_keys=False, allow_unicode=True, width=200)
    settings.SOURCES_YAML.write_text(SOURCES_HEADER + "\n" + body)


def load_orgs_csv() -> list[dict]:
    with settings.ORGS_CSV.open() as f:
        return list(csv.DictReader(f))


def sync_registry(session) -> dict:
    """Load the config files into the database (insert or update; never deletes documents)."""
    orgs = load_orgs_csv()
    sources = load_sources_yaml()
    n_src = 0
    for row in orgs:
        org = session.get(Organisation, row["ods_code"]) or Organisation(ods_code=row["ods_code"])
        org.name = row["name"]
        org.slug = slugify(row["name"])
        org.org_type = row["org_type"]
        org.website = row["website"] or None
        org.icb_name = row["icb_name"] or None
        org.status = row["status"] or "active"
        org.successor_code = row["successor_code"] or None
        session.add(org)
        session.flush()
        wanted = {l["url"]: l for l in sources.get(row["ods_code"], {}).get("listings", [])}
        have = {s.url: s for s in session.query(Source).filter_by(ods_code=org.ods_code)}
        for url, listing in wanted.items():
            src = have.get(url) or Source(ods_code=org.ods_code, url=url)
            src.options = {k: v for k, v in listing.items() if k != "url"}
            src.enabled = org.status == "active" and not listing.get("disabled", False)
            session.add(src)
            n_src += 1
        for url, src in have.items():
            if url not in wanted:
                src.enabled = False
    return {"organisations": len(orgs), "sources": n_src}


# ------------------------------------------------------------------------------------ upkeep --
_FILES = threading.RLock()  # runs work on several organisations at once; config files are written one at a time


def write_orgs_csv(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda r: (r["org_type"], r["name"]))
    with settings.ORGS_CSV.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ORG_FIELDS)
        w.writeheader()
        w.writerows({k: r.get(k) or "" for k in ORG_FIELDS} for r in rows)


def update_listing(code: str, url: str, **options) -> None:
    """Set options on one listing in sources.yaml (adding the listing if it is not there)."""
    with _FILES:
        sources = load_sources_yaml()
        entry = sources.setdefault(code, {"listings": []})
        listings = entry.setdefault("listings", [])
        listing = next((l for l in listings if l["url"] == url), None)
        if listing is None:
            listing = {"url": url}
            listings.append(listing)
        for k, v in options.items():
            if v in (None, "", False):
                listing.pop(k, None)
            else:
                listing[k] = v
        write_sources_yaml(sources)


def add_listings(code: str, name: str, urls: list[str], note: str, doc_type: str | None = None, replace: bool = False) -> list[str]:
    """Record automatically found listings as unverified. Returns the URLs that were new."""
    with _FILES:
        sources = load_sources_yaml()
        entry = sources.setdefault(code, {"name": name, "listings": []})
        listings = entry.setdefault("listings", [])
        if replace:
            listings[:] = [l for l in listings if (l.get("type") or "board") != (doc_type or "board")]
        have = {l["url"].rstrip("/") for l in listings}
        new = [u for u in urls if u.rstrip("/") not in have]
        listings += [{"url": u} | ({"type": doc_type} if doc_type else {}) for u in new]
        if new:
            entry["notes"] = note
            entry.pop("verified", None)
            write_sources_yaml(sources)
        return new


def save_org(row: dict, listings: list[dict] | None = None, notes: str | None = None, verified: bool | None = None) -> None:
    """Add or replace one organisation in the config files (used by `registry add` and the dashboard editor)."""
    with _FILES:
        rows = load_orgs_csv() if settings.ORGS_CSV.exists() else []
        rows = [r for r in rows if r["ods_code"] != row["ods_code"]] + [row]
        write_orgs_csv(rows)
        if listings is None and notes is None and verified is None:
            return
        sources = load_sources_yaml()
        entry = sources.setdefault(row["ods_code"], {"listings": []})
        entry["name"] = row["name"]
        if listings is not None:
            entry["listings"] = listings
        if notes is not None:
            entry["notes"] = notes
            if not notes:
                entry.pop("notes")
        if verified is not None:
            entry["verified"] = verified
            if not verified:
                entry.pop("verified")
        write_sources_yaml(sources)


def lookup_org(code: str, ods: OdsClient | None = None, today: date | None = None) -> dict:
    """Name, website, status and successor of one organisation, from the NHS directory."""
    detail = (ods or OdsClient()).get(code.upper())
    end = _legal_end(detail)
    return {
        "ods_code": code.upper(), "name": title_name(detail["Name"]), "website": _website(detail) or "",
        "status": "closed" if end and end < (today or date.today()) else "active", "successor_code": _successor(detail) or "",
    }


def refresh_registry(ods: OdsClient | None = None, today: date | None = None, apply: bool = True) -> list[str]:
    """Check every organisation against the NHS directory and bring the config files up to date.

    Catches closures and mergers (the old organisation is marked closed and points at its successor;
    a successor not yet listed is added and inherits the old listings, unverified), and ICBs that
    have appeared since the list was built. Returns a line per change.
    """
    ods = ods or OdsClient()
    today = today or date.today()
    changes: list[str] = []
    with _FILES:
        rows = load_orgs_csv()
        by_code = {r["ods_code"]: r for r in rows}
        sources = load_sources_yaml()

        def adopt(code: str, org_type: str, heir_of: dict | None = None) -> None:
            try:
                info = lookup_org(code, ods, today)
            except httpx.HTTPError as e:
                changes.append(f"{code}: could not be looked up in the NHS directory ({e})")
                return
            row = {**info, "org_type": org_type, "icb_name": (heir_of or {}).get("icb_name", "")}
            if not row["website"] and heir_of:
                row["website"] = heir_of.get("website", "")
            rows.append(row)
            by_code[code] = row
            sources.setdefault(code, {"name": row["name"], "listings": []})
            changes.append(f"{code} {row['name']}: added")

        for row in list(rows):
            code = row["ods_code"]
            try:
                detail = ods.get(code)
            except httpx.HTTPError as e:
                changes.append(f"{code} {row['name']}: not checked ({type(e).__name__})")
                continue
            end = _legal_end(detail, "RO318") if row["org_type"] == "icb" else None
            end = end or _legal_end(detail)
            closed = bool(end and end < today)
            succ = _successor(detail) or ""
            if closed and row["status"] != "closed":
                row["status"] = "closed"
                changes.append(f"{code} {row['name']}: closed on {end}" + (f", succeeded by {succ}" if succ else ""))
            if succ and row["successor_code"] != succ:
                row["successor_code"] = succ
                if not closed:
                    changes.append(f"{code} {row['name']}: successor recorded as {succ}")
            if closed and succ:
                if succ not in by_code:
                    adopt(succ, row["org_type"], row)
                heir = sources.setdefault(succ, {"name": by_code.get(succ, {}).get("name", succ), "listings": []})
                if not heir.get("listings") and sources.get(code, {}).get("listings"):
                    heir["listings"] = [dict(l) for l in sources[code]["listings"]]
                    heir["notes"] = f"Listings inherited from {row['name']} ({code}); check where the merged organisation publishes."
                    heir.pop("verified", None)
                    changes.append(f"{succ}: inherited {len(heir['listings'])} listing(s) from {code}")

        # New holders of a role we track in full (ICBs). Trusts are a chosen list, so they are not auto-added.
        if any(r["org_type"] == "icb" for r in rows):
            try:
                for o in ods.search(NonPrimaryRoleId="RO318"):
                    if o["OrgId"] not in by_code:
                        adopt(o["OrgId"], "icb")
            except httpx.HTTPError as e:
                changes.append(f"ICB list not checked ({type(e).__name__})")

        if apply and changes:
            write_orgs_csv(rows)
            write_sources_yaml(sources)
    return changes


def check_config() -> list[str]:
    """Problems in the config files that would otherwise only show up mid-run."""
    from .analyse import load_taxonomy
    from .doctypes import PUBLICATIONS, load_doctypes

    problems: list[str] = []
    rows = load_orgs_csv()
    codes = {r["ods_code"]: r for r in rows}
    sources = load_sources_yaml()
    try:
        types = set(load_doctypes().types) | {PUBLICATIONS}
    except Exception as e:
        problems.append(f"document_types.yaml: {e}")
        types = set()
    try:
        tax = load_taxonomy()
        for key, rule in tax.signals.items():
            for t in [rule.get("theme"), rule.get("anchor_theme"), rule.get("with_theme"), *(rule.get("with_themes") or []), *(rule.get("thresholds") or {})]:
                if t and t not in tax.themes:
                    problems.append(f"taxonomy signal {key}: unknown theme {t}")
    except Exception as e:
        problems.append(f"taxonomy: {e}")
    for r in rows:
        if r["status"] == "active" and not r["website"]:
            problems.append(f"{r['ods_code']} {r['name']}: no website, so a lost listing cannot be found again automatically")
        if r["status"] == "active" and not sources.get(r["ods_code"], {}).get("listings"):
            problems.append(f"{r['ods_code']} {r['name']}: no listing page")
        if r["successor_code"] and r["successor_code"] not in codes:
            problems.append(f"{r['ods_code']} {r['name']}: successor {r['successor_code']} is not in organisations.csv (run `papers registry refresh`)")
    seen: dict[str, str] = {}
    for code, entry in sources.items():
        if code not in codes:
            problems.append(f"sources.yaml: {code} is not in organisations.csv")
        for l in entry.get("listings") or []:
            url = l.get("url", "")
            if not url.startswith("http"):
                problems.append(f"{code}: listing URL is not a web address: {url!r}")
            for opt in ("follow", "include", "exclude"):
                if l.get(opt):
                    try:
                        re.compile(l[opt])
                    except re.error as e:
                        problems.append(f"{code}: `{opt}` is not a valid pattern ({e}): {l[opt]}")
            if l.get("type") and types and l["type"] not in types:
                problems.append(f"{code}: unknown listing type {l['type']!r}")
            if url in seen and seen[url] != code and codes.get(code, {}).get("status") == "active" and codes.get(seen[url], {}).get("status") == "active":
                problems.append(f"{code}: shares listing {url} with {seen[url]}")
            seen.setdefault(url, code)
    return problems
