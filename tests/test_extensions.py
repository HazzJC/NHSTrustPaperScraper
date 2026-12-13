"""Document types, config-driven signals, parallel politeness, registry upkeep, self-repair and national data."""

from __future__ import annotations

import threading
import zipfile
from datetime import date

import httpx
from conftest import make_pdf

from paperscraper import national, pipeline, registry, settings
from paperscraper.analyse import Taxonomy, load_taxonomy
from paperscraper.dates import publication_date
from paperscraper.db import session
from paperscraper.discover import parse_listing, run_discovery
from paperscraper.doctypes import load_doctypes
from paperscraper.http import Fetcher
from paperscraper.models import Document, Mention, Metric, Organisation, Signal, Source
from paperscraper.signals import rebuild_signals, signal_labels

TODAY = date(2026, 11, 16)
PUBLICATIONS = """<html><body><h1>Publications</h1><ul>
<li><a href="/docs/annual-report-2025-26.pdf">Annual Report and Accounts 2025/26</a></li>
<li><a href="/docs/annual-report-2024-25.pdf">Annual Report and Accounts 2024/25</a></li>
<li><a href="/docs/quality-account-2025-26.pdf">Quality Account 2025-26</a></li>
<li><a href="/docs/digital-strategy.pdf">Digital Strategy 2025-2030</a></li>
<li><a href="/docs/board-pack.pdf">Board pack 28 October 2026 including annual report item</a></li>
<li><a href="/docs/parking.pdf">Car parking leaflet</a></li>
</ul></body></html>"""


def client_for(routes: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        hit = routes.get(request.url.path)
        if hit is None:
            return httpx.Response(404)
        if isinstance(hit, bytes):
            return httpx.Response(200, content=hit)
        return hit if isinstance(hit, httpx.Response) else httpx.Response(200, text=hit)

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def add_org(s, code="RZZ", website="https://trust.example/"):
    org = Organisation(ods_code=code, name="Example NHS Foundation Trust", slug="example", org_type="mh_trust", status="active", website=website)
    s.add(org)
    s.commit()
    return org


def test_publication_dates_and_types():
    assert publication_date("Annual Report and Accounts 2025/26", TODAY) == date(2026, 3, 31)
    assert publication_date("Digital Strategy 2025-2030", TODAY) == date(2025, 7, 1)
    assert publication_date("Our plan", TODAY) is None
    types = load_doctypes()
    assert types.classify("Quality Account 2025-26") == "quality_account"
    assert types.classify("Digital and Data Strategy") == "digital_strategy"  # narrower type wins over "strategy"
    assert types.classify("Board papers: annual report item") is None  # meeting material is not the document itself
    cands, _ = parse_listing(PUBLICATIONS, "https://trust.example/publications/", {"type": "publications"})
    assert {c.url.rsplit("/", 1)[-1]: c.doc_type for c in cands} == {
        "annual-report-2025-26.pdf": "annual_report", "annual-report-2024-25.pdf": "annual_report",
        "quality-account-2025-26.pdf": "quality_account", "digital-strategy.pdf": "digital_strategy"}


def test_only_newest_edition_of_annual_documents_is_collected(workspace, tmp_path):
    pdf = make_pdf(tmp_path / "r.pdf", ["Annual report. Out of area placements fell. Psychosis services expanded."]).read_bytes()
    client = client_for({"/publications/": PUBLICATIONS, "/docs/annual-report-2025-26.pdf": pdf, "/docs/annual-report-2024-25.pdf": pdf + b" ",
                         "/docs/quality-account-2025-26.pdf": pdf + b"  ", "/docs/digital-strategy.pdf": pdf + b"   "})
    fetcher = Fetcher(delay=0, client=client)
    with session() as s:
        org = add_org(s)
        src = Source(ods_code="RZZ", url="https://trust.example/publications/", options={"type": "publications"})
        s.add(src)
        s.commit()
        assert run_discovery(s, fetcher, src) == 4
        assert pipeline.fetch_org(s, fetcher, org) == 3
        by_name = {d.url.rsplit("/", 1)[-1]: d for d in s.query(Document)}
        assert by_name["annual-report-2024-25.pdf"].status == "skipped"  # keep: 1, and 2025/26 is newer
        assert by_name["annual-report-2025-26.pdf"].status == "fetched"
        pipeline.process_org(s, org, load_taxonomy())
        doc = by_name["annual-report-2025-26.pdf"]
        assert doc.status == "analysed" and doc.doc_type == "annual_report" and "-annual-report-" in doc.path
        # An annual report is not a meeting: it must not feed the meeting-by-meeting trend rules.
        assert not s.query(Signal).filter(Signal.signal_type.in_(["surge", "new_focus", "opportunity_window"])).count()
        # A second run finds the older edition again and still leaves it alone.
        assert pipeline.fetch_org(s, fetcher, org) == 0


def test_signals_come_from_the_taxonomy_file(workspace):
    """A taxonomy for a different clinical area works with no code change."""
    tax = Taxonomy({
        "themes": {"respiratory": {"label": "Respiratory", "terms": ["COPD", "virtual ward"]}, "money": {"label": "Money", "terms": ["deficit"]}},
        "signals": {"resp_money": {"label": "Respiratory and money", "rule": "together", "terms": ["virtual ward"], "with_themes": ["money"],
                                   "title": "{term} discussed alongside finances", "score": 50}},
    })
    assert signal_labels(tax) == {"resp_money": "Respiratory and money"}
    with session() as s:
        add_org(s)
        doc = Document(ods_code="RZZ", url="https://trust.example/a.pdf", title="Board pack", status="analysed", meeting_date=date(2026, 10, 1))
        s.add(doc)
        s.flush()
        for hit in tax.match_page("The COPD virtual ward is at risk because of the deficit this year."):
            s.add(Mention(document_id=doc.id, ods_code="RZZ", meeting_date=doc.meeting_date, page_no=4, theme=hit.theme, term=hit.term,
                          count=hit.count, weight=hit.weight, snippet=hit.snippet))
        s.flush()
        assert rebuild_signals(s, "RZZ", tax) == 1
        sig = s.query(Signal).one()
        assert sig.signal_type == "resp_money" and sig.title == "virtual ward discussed alongside finances" and sig.score == 50
    # The shipped taxonomy's rules only name themes that exist.
    assert not [p for p in registry.check_config() if p.startswith("taxonomy")]


def test_one_site_is_never_asked_twice_at_once():
    active, peak, lock = 0, 0, threading.Lock()

    def handler(request):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        threading.Event().wait(0.02)
        with lock:
            active -= 1
        return httpx.Response(200, text="<html></html>")

    waits: list[float] = []
    fetcher = Fetcher(delay=0.01, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda t: (waits.append(t), threading.Event().wait(t)))
    threads = [threading.Thread(target=fetcher.get_html, args=(f"https://same.example/p{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert waits  # the delay was applied between requests even though they came from different threads
    assert peak == 1  # a site is held for the whole request, however many workers want it


def test_listing_built_by_javascript_is_retried_in_a_browser(workspace, config, monkeypatch):
    from paperscraper import render

    rendered = '<html><body><a href="/files/pack.pdf">28 October 2026 Board pack</a></body></html>'
    monkeypatch.setattr(render, "available", lambda: True)
    monkeypatch.setattr(render, "render_html", lambda url, timeout=None: (url, rendered))
    fetcher = Fetcher(delay=0, client=client_for({"/board/": "<html><body><div id='app'></div></body></html>"}))
    with session() as s:
        add_org(s)
        src = Source(ods_code="RZZ", url="https://trust.example/board/", options={})
        s.add(src)
        s.commit()
        assert run_discovery(s, fetcher, src) == 1
        assert src.status == "ok" and src.options["render"] is True
    # The discovery is remembered, so the next run goes straight to the browser.
    assert registry.load_sources_yaml()["RZZ"]["listings"] == [{"url": "https://trust.example/board/", "render": True}]


class FakeOds:
    def __init__(self, orgs: dict):
        self.orgs = orgs

    def get(self, code):
        if code not in self.orgs:
            raise httpx.HTTPError("not found")
        return self.orgs[code]

    def search(self, **params):
        return [{"OrgId": c, "Name": o["Name"]} for c, o in self.orgs.items() if o.get("icb")]


def test_merger_is_picked_up_from_the_nhs_directory(config):
    registry.save_org({"ods_code": "QAA", "name": "NHS Old ICB", "org_type": "icb", "website": "https://old.example/", "icb_name": "",
                       "status": "active", "successor_code": ""}, listings=[{"url": "https://old.example/board/", "follow": "papers/"}], verified=True)
    ods = FakeOds({
        "QAA": {"Name": "NHS OLD INTEGRATED CARE BOARD", "icb": True, "Date": [{"Type": "Legal", "Start": "2022-07-01", "End": "2026-09-30"}],
                "Succs": {"Succ": [{"Type": "Successor", "Target": {"OrgId": {"extension": "QBB"}}}]}},
        "QBB": {"Name": "NHS MERGED INTEGRATED CARE BOARD", "icb": True, "Date": [{"Type": "Legal", "Start": "2026-10-01"}],
                "Contacts": {"Contact": [{"type": "http", "value": "WWW.Merged.example"}]}},
    })
    changes = registry.refresh_registry(ods, today=TODAY)
    rows = {r["ods_code"]: r for r in registry.load_orgs_csv()}
    assert rows["QAA"]["status"] == "closed" and rows["QAA"]["successor_code"] == "QBB"
    assert rows["QBB"]["status"] == "active" and rows["QBB"]["name"] == "NHS Merged ICB" and rows["QBB"]["website"] == "https://www.merged.example/"
    heir = registry.load_sources_yaml()["QBB"]
    assert heir["listings"] == [{"url": "https://old.example/board/", "follow": "papers/"}] and "verified" not in heir
    assert any("closed on 2026-09-30" in c for c in changes)
    assert registry.refresh_registry(ods, today=TODAY) == []  # nothing left to change


def test_config_check_catches_mistakes(config):
    registry.save_org({"ods_code": "RZZ", "name": "Example", "org_type": "mh_trust", "website": "", "icb_name": "", "status": "active",
                       "successor_code": "RYY"}, listings=[{"url": "trust.example/board", "include": "(board", "type": "anual_report"}])
    text = "\n".join(registry.check_config())
    for expected in ("no website", "successor RYY is not in", "not a web address", "`include` is not a valid pattern", "unknown listing type"):
        assert expected in text


def test_broken_listing_is_found_again(workspace, config, monkeypatch):
    from paperscraper import cli

    home = '<html><body><a href="/about/board-papers/">Board papers</a></body></html>'
    papers = ('<html><body><a href="/f/a.pdf">28 October 2026 Board papers</a><a href="/f/b.pdf">30 September 2026 Board papers</a>'
              '<a href="/f/c.pdf">26 August 2026 Board minutes</a></body></html>')
    fetcher = Fetcher(delay=0, client=client_for({"/": home, "/about/board-papers/": papers}))
    monkeypatch.setattr(settings, "HEAL_AFTER", 2)
    with session() as s:
        org = add_org(s)
        src = Source(ods_code="RZZ", url="https://trust.example/old-board-page/", options={})
        s.add(src)
        s.commit()
        logged: list[str] = []
        log = lambda level, msg: logged.append(msg)
        run_discovery(s, fetcher, src, log)
        assert src.status == "error" and cli._heal(s, fetcher, org, log) == []  # one failure: not yet
        run_discovery(s, fetcher, src, log)
        new = cli._heal(s, fetcher, org, log)
        assert [x.url for x in new] == ["https://trust.example/about/board-papers/"]
        assert run_discovery(s, fetcher, new[0], log) == 3
    saved = registry.load_sources_yaml()["RZZ"]
    assert saved["listings"] == [{"url": "https://trust.example/about/board-papers/"}] and "found automatically" in saved["notes"]


SERIES = """<html><body>
<a href="/stats/mh/performance-december-2026">Performance December 2026</a>
<a href="/stats/mh/performance-september-2026">Performance September 2026</a>
<a href="/stats/mh/performance-august-2026">Performance August 2026</a>
<a href="/stats/other/performance-october-2026">Something else</a></body></html>"""
CSV = """REPORTING_PERIOD_START,REPORTING_PERIOD_END,STATUS,BREAKDOWN,PRIMARY_LEVEL,PRIMARY_LEVEL_DESCRIPTION,SECONDARY_LEVEL,SECONDARY_LEVEL_DESCRIPTION,MEASURE_ID,MEASURE_NAME,MEASURE_VALUE
01/09/2026,30/09/2026,Performance,Provider,RZZ,EXAMPLE,NONE,NONE,OAP02,Inappropriate OAP bed days,1230
01/09/2026,30/09/2026,Performance,Provider,RYY,OTHER,NONE,NONE,OAP02,Inappropriate OAP bed days,*
01/07/2026,30/09/2026,Performance,Provider,RZZ,EXAMPLE,NONE,NONE,OAP02,Inappropriate OAP bed days,9999
09/01/2026,30/09/2026,Performance,England,England,England,NONE,NONE,OAP02,Inappropriate OAP bed days,40000
08/01/2026,31/08/2026,Performance,Provider,RZZ,EXAMPLE,NONE,NONE,OAP02,Inappropriate OAP bed days,1100
08/01/2026,31/08/2026,Performance,Provider,RZZ,EXAMPLE,NONE,NONE,OAP99,Not wanted,5
"""


def test_national_dataset_is_fetched_and_loaded(workspace, tmp_path):
    z = tmp_path / "oaps.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("folder/oaps.csv", CSV)
    client = client_for({
        "/stats/mh": SERIES,
        "/stats/mh/performance-december-2026": "<html><body>Not yet published</body></html>",  # forthcoming: no files
        "/stats/mh/performance-september-2026": '<html><body><a href="/files/x.csv">Data quality file</a>'
                                                '<a href="/files/OAPs_Time_Series.zip">Time Series for Out of Area Placements zip 6 MB</a></body></html>',
        "/files/OAPs_Time_Series.zip": z.read_bytes(),
    })
    cfg = {"label": "OAPs", "series": "https://stats.example/stats/mh", "release": "/performance-", "file": "Time Series for Out of Area",
           "load": {"breakdowns": ["Provider"], "measures": ["OAP02"]}}
    fetcher = Fetcher(delay=0, client=client)
    with session() as s:
        res = national.fetch_dataset(s, fetcher, "oaps", cfg)
        assert not res.error and "Performance September 2026" in res.message and "2 figures" in res.message
        got = {(m.ods_code, m.period): m.value for m in s.query(Metric)}
        # Monthly rows only (the three-month row is dropped), suppressed values skipped, month-first start dates understood.
        assert got == {("RZZ", "2026-09-30"): 1230.0, ("RZZ", "2026-08-31"): 1100.0}
        assert len(list((settings.NATIONAL_DIR / "oaps").rglob("*.metadata.json"))) == 1
        assert "already up to date" in national.fetch_dataset(s, fetcher, "oaps", cfg).message


def test_pace_speeds_up_until_the_site_pushes_back(monkeypatch):
    monkeypatch.setattr(settings, "MIN_DELAY", 1.0)
    answers = iter([200] * 8 + [429] + [200] * 13)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        code = next(answers)
        return httpx.Response(code, text="<html></html>", headers={"retry-after": "9"} if code == 429 else {})

    fetcher = Fetcher(delay=4, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda t: None)
    for i in range(8):
        fetcher.get_html(f"https://site.example/{i}")
    pace = fetcher.stats()["site.example"]
    assert 1.0 <= pace.delay < 4 and pace.throttled == 0  # sped up from 4s while the site kept answering
    fast = pace.delay
    fetcher.get_html("https://site.example/x")  # one 429, then the retry succeeds at the slower pace
    assert pace.throttled == 1 and pace.delay >= 9  # the site's Retry-After is honoured
    assert pace.floor == fast * 1.5  # and it will not go back to the pace that was rejected
    for i in range(12):
        fetcher.get_html(f"https://site.example/again{i}")
    assert pace.delay == pace.floor > fast

    # The next run starts where this one settled. A stated Crawl-delay sets the pace only when respected.
    def robots(r):
        return httpx.Response(200, text="Crawl-delay: 20" if r.url.path == "/robots.txt" and r.url.host == "slow.example" else "x")

    memory = {"site.example": (pace.delay, pace.floor), "slow.example": (20.0, 20.0)}
    free = Fetcher(delay=4, client=httpx.Client(transport=httpx.MockTransport(robots)), sleep=lambda t: None, memory=memory)
    free.get_html("https://slow.example/")
    slow = free.stats()["slow.example"]
    assert slow.crawl_delay == 20 and slow.floor == 1.0 and slow.delay == 4  # recorded, not obeyed; old floor forgotten
    free.get_html("https://site.example/")
    assert free.stats()["site.example"].floor == pace.floor * 0.9  # a floor learned from a rejection is kept

    monkeypatch.setattr(settings, "RESPECT_CRAWL_DELAY", True)
    again = Fetcher(delay=4, client=httpx.Client(transport=httpx.MockTransport(robots)),
                    sleep=lambda t: None, memory={"site.example": (pace.delay, pace.floor), "slow.example": (2.0, 1.0)})
    again.get_html("https://site.example/")
    again.get_html("https://slow.example/")
    assert again.stats()["site.example"].delay == pace.delay
    assert again.stats()["slow.example"].floor == 20 and again.stats()["slow.example"].delay == 20


def test_refusal_is_recorded_and_never_retried():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(403, text="Access denied")

    fetcher = Fetcher(delay=2, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda t: None)
    try:
        fetcher.get_html("https://shut.example/board")
        raise AssertionError("expected Blocked")
    except Exception as e:
        assert type(e).__name__ == "Blocked"
    assert calls.count("/board") == 1 and fetcher.stats()["shut.example"].blocked == 1
