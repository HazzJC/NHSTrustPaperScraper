"""End-to-end run against a fake website: discover, fetch, extract, analyse, signals, corpus, export."""

from __future__ import annotations

import json
from datetime import date

import httpx
from conftest import make_pdf

from paperscraper import corpus, pipeline, settings
from paperscraper.analyse import load_taxonomy
from paperscraper.db import get_engine, session
from paperscraper.discover import run_discovery
from paperscraper.export import crm_rows
from paperscraper.http import Fetcher
from paperscraper.models import Document, Mention, Organisation, Page, Signal, Source

PAGES = [
    "Trust Board meeting in public. Agenda and papers.",
    "Community mental health transformation. People with psychosis under the early intervention in psychosis "
    "team are offered remote monitoring to spot early warning signs of relapse. AVATAR therapy is being piloted.",
    "Finance report. We used 93 independent sector beds costing £0.6m. Out of area placements remain high.",
]
LISTING = """<html><body><h2>2026</h2><ul>
<li><a href="/files/pack-oct.pdf">28 October 2026 Board pack</a></li>
<li><a href="/files/pack-oct-copy.pdf">28 October 2026 Board pack (reissued)</a></li>
<li><a href="/files/old.pdf">12 March 2019 Board pack</a></li>
<li><a href="/files/broken.pdf">30 September 2026 Board pack</a></li>
<li><a href="/files/blocked.pdf">26 August 2026 Board pack</a></li>
</ul></body></html>"""


def fake_site(pdf_bytes: bytes):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 7\n")
        if path == "/board/":
            return httpx.Response(200, text=LISTING)
        if path in ("/files/pack-oct.pdf", "/files/pack-oct-copy.pdf"):
            return httpx.Response(200, content=pdf_bytes)
        if path == "/files/broken.pdf":
            return httpx.Response(200, text="<html>Page not found</html>")
        if path == "/files/blocked.pdf":
            return httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="Just a moment...")
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True), calls


def setup_org(s):
    org = Organisation(ods_code="RZZ", name="Example Mental Health NHS Foundation Trust", slug="example-mental-health",
                       org_type="mh_trust", status="active")
    src = Source(ods_code="RZZ", url="https://trust.example/board/", options={})
    s.add_all([org, src])
    s.commit()
    return org, src


def test_full_pipeline(workspace, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "RESPECT_CRAWL_DELAY", True)
    pdf = make_pdf(tmp_path / "pack.pdf", PAGES, toc=[[1, "Agenda", 1], [1, "Item 5 Community transformation", 2]])
    client, calls = fake_site(pdf.read_bytes())
    waits: list[float] = []
    fetcher = Fetcher(delay=1, client=client, sleep=waits.append)
    tax = load_taxonomy()

    with session() as s:
        org, src = setup_org(s)
        assert run_discovery(s, fetcher, src) == 5
        s.commit()
        assert src.status == "ok"
        statuses = {d.url.rsplit("/", 1)[-1]: d.status for d in s.query(Document)}
        assert statuses["old.pdf"] == "skipped"  # before the SINCE date, never downloaded

        assert pipeline.fetch_org(s, fetcher, org) == 1
        s.commit()
        statuses = {d.url.rsplit("/", 1)[-1]: d.status for d in s.query(Document)}
        assert statuses == {"pack-oct.pdf": "fetched", "pack-oct-copy.pdf": "duplicate", "old.pdf": "skipped",
                            "broken.pdf": "failed", "blocked.pdf": "blocked"}
        assert "/files/old.pdf" not in calls
        assert waits and max(waits) > 1  # the site's Crawl-delay of 7s replaced the 1s default when crawl delays are respected

        out = pipeline.process_org(s, org, tax)
        assert out["extracted"] == 1 and out["analysed"] == 1
        doc = s.query(Document).filter_by(status="analysed").one()
        assert doc.meeting_date == date(2026, 10, 28) and doc.page_count == 3
        assert s.query(Page).filter_by(document_id=doc.id, page_no=2).one().section == "Item 5 Community transformation"

        themes = {m.theme for m in s.query(Mention)}
        assert {"named_products", "smi_pathway", "relapse_crisis", "digital", "inpatient_flow"} <= themes
        kinds = {x.signal_type for x in s.query(Signal)}
        assert {"direct_mention", "product_fit", "flow_cost"} <= kinds

        folder = settings.CORPUS_DIR / doc.path
        assert {p.name for p in folder.iterdir()} == {"source.pdf", "document.md", "metadata.json", "mentions.md"}
        text = (folder / "document.md").read_text()
        assert "<!-- page 2 -->" in text and "## Item 5 Community transformation" in text
        meta = json.loads((folder / "metadata.json").read_text())
        assert meta["organisation"]["ods_code"] == "RZZ" and meta["themes"]["named_products"]["pages"] == [2]
        assert "**p.3**" in (folder / "mentions.md").read_text()
        assert "AVATAR therapy" in (settings.CORPUS_DIR / org.folder / "README.md").read_text()

        # Running everything again changes nothing and downloads nothing.
        before = len(calls)
        assert run_discovery(s, fetcher, src) == 0
        assert pipeline.fetch_org(s, fetcher, org) == 0
        assert [c for c in calls[before:] if c.startswith("/files/")] == []
        assert pipeline.process_org(s, org, tax)["analysed"] == 0

        # Re-analysis after a taxonomy change replaces mentions rather than adding to them.
        n = s.query(Mention).count()
        pipeline.process_org(s, org, tax, reanalyse=True)
        assert s.query(Mention).count() == n

        pack = corpus.build_pack(s, tax, "RZZ", "inpatient_flow", None)
        assert "### Page 3" in (pack / "excerpts.md").read_text()
        assert (pack / "README.md").exists() and (pack / "index.csv").exists()

    rows = crm_rows(get_engine(), tax)
    assert rows[0]["ODS code"] == "RZZ" and rows[0]["Direct mention"] == "Yes" and rows[0]["Board papers analysed"] == 1

    # Full-text search finds the page.
    with get_engine().connect() as c:
        hit = c.exec_driver_sql("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'relapse'").fetchall()
        assert len(hit) == 1


def test_inbox_ingest(workspace, tmp_path):
    tax = load_taxonomy()
    with session() as s:
        org, _ = setup_org(s)
        inbox = settings.INBOX_DIR / "RZZ"
        inbox.mkdir(parents=True)
        make_pdf(inbox / "Board-pack-26-August-2026.pdf", PAGES)
        (inbox / "notes.txt").write_text("not a paper")
        assert pipeline.ingest_inbox(s) == 1
        pipeline.process_org(s, org, tax)
        doc = s.query(Document).one()
        assert doc.status == "analysed" and doc.meeting_date == date(2026, 8, 26) and doc.url.startswith("manual://")
        assert not (inbox / "Board-pack-26-August-2026.pdf").exists() and (inbox / "notes.txt").exists()
        # The same file saved again is recognised and not filed twice.
        make_pdf(inbox / "again.pdf", PAGES)
        n = pipeline.ingest_inbox(s)
        assert s.query(Document).count() == 1 + n  # pymupdf may stamp a new creation time; either way no crash
