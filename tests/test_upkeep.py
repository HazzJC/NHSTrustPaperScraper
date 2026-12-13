"""Listing checks, date rules, document-type rules, text recognition, figure-based signals, ranking and the digest."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from conftest import make_pdf
from test_extensions import add_org, client_for

from paperscraper import national, ocr, settings, verify
from paperscraper.analyse import Taxonomy, load_taxonomy
from paperscraper.dates import publication_date, title_hint, too_far_ahead
from paperscraper.db import get_engine, session
from paperscraper.digest import changes, render, write_digest
from paperscraper.discover import parse_listing
from paperscraper.doctypes import load_doctypes
from paperscraper.extract import extract_pdf
from paperscraper.finder import _index_of
from paperscraper.http import Fetcher
from paperscraper.models import Document, Mention, Metric, Organisation, Signal
from paperscraper.pipeline import check_date
from paperscraper.priority import priorities
from paperscraper.signals import rebuild_signals

TODAY = date(2026, 11, 16)


def test_side_reports_are_not_the_main_document():
    types = load_doctypes()
    for title in ("EDI Annual Report 2025-26", "Annual Equality Report 2025 26", "Auditor's Annual Report", "Food and Drink Strategy 2024-29",
                  "CQC certificate of registration", "WDES annual report and action plan"):
        assert types.classify(title) is None, title
    assert types.classify("Annual Report and Accounts 2025-26") == "annual_report"
    assert types.rank("annual_report", "Annual Report and Accounts 2025-26") > types.rank("annual_report", "Annual report summary")
    assert types.rank("strategy", "Trust Strategy 2026 to 2031") > types.rank("strategy", "Trust Strategy 2025-2030 overview")
    assert publication_date("Annual Report and Accounts 2025 26", TODAY) == date(2026, 3, 31)
    assert publication_date("People Strategy 2024 2027", TODAY) == date(2024, 7, 1)
    assert publication_date("Operational Plan 2026/27", TODAY) == date(2026, 4, 1)  # a plan for a year still running


def test_another_bodys_document_is_not_collected(config):
    (config / "organisations.csv").write_text(
        "ods_code,name,org_type,website,icb_name,status,successor_code\n"
        "QAA,NHS Example ICB,icb,https://icb.example/,,active,\nRBB,Other NHS Trust,mh_trust,https://other.example/,,active,\n")
    html = """<a href="https://other.example/files/trust-strategy-2026.pdf">Trust Strategy 2026</a>
              <a href="https://www.council.gov.uk/joint-clinical-strategy-2026.pdf">Clinical Strategy 2026</a>
              <a href="/files/clinical-strategy-2026.pdf">Our Clinical Strategy 2026</a>"""
    cands, _ = parse_listing(html, "https://icb.example/publications/", {"type": "publications"})
    assert [c.url for c in cands] == ["https://icb.example/files/clinical-strategy-2026.pdf"]


def test_link_wording_beats_the_date_beside_it():
    assert title_hint("January Public Board Pack 2026", TODAY) == (date(2026, 1, 1), False)
    assert title_hint("Public Board Pack 24 September V2", TODAY) == (date(2026, 9, 24), True)
    assert title_hint("Board Pack", TODAY) is None and title_hint("you may read the pack", TODAY) is None
    soon, later = date.today() + timedelta(days=7), date.today() + timedelta(days=90)
    assert not too_far_ahead(soon) and too_far_ahead(later)
    # The page shows the next meeting's date above papers from earlier meetings.
    html = f"""<h2>Next meeting: {later.day} {later:%B %Y}</h2><ul>
        <li><a href="/a.pdf">July Public Board Pack 2026</a></li>
        <li><a href="/b.pdf">Board Pack</a></li></ul>"""
    cands = {c.url.rsplit("/", 1)[-1]: c for c in parse_listing(html, "https://trust.example/board/")[0]}
    assert (cands["a.pdf"].meeting_date, cands["a.pdf"].date_source) == (date(2026, 7, 1), "hint")
    assert cands["b.pdf"].meeting_date is None  # a date months ahead is a schedule, not these papers


def test_pack_date_corrects_a_date_read_from_the_page():
    pages = ["Board of Directors\nMeeting held in public\n23 July 2026\nAgenda"]
    doc = Document(doc_type="board", kind="pack", meeting_date=date(2026, 11, 1), date_source="context", title="Board Pack", url="u")
    assert check_date(doc, pages) and (doc.meeting_date, doc.date_source) == (date(2026, 7, 23), "content")
    named = Document(doc_type="board", kind="pack", meeting_date=date(2026, 11, 1), date_source="link", title="Board Pack 1 November 2026", url="u")
    assert not check_date(named, pages) and named.meeting_date == date(2026, 11, 1)  # the link's own date is trusted
    item = Document(doc_type="board", kind="item", meeting_date=date(2026, 11, 1), date_source="context", title="Enc 4 Annual report", url="u")
    assert not check_date(item, ["Annual report for the year from 1 April 2025"])  # an enclosure's first date is not the meeting


def test_meeting_page_is_traced_back_to_its_index():
    assert _index_of("https://x/meetings-and-papers/14-august/") == "https://x/meetings-and-papers/"
    assert _index_of("https://x/board/meetings/5-november-2026-board-meeting") == "https://x/board/meetings/"
    assert _index_of("https://x/about/board/") is None


def test_listing_check_retypes_and_prunes(workspace, config):
    recent = date.today() - timedelta(days=20)
    board = f'<a href="/files/pack.pdf">Board papers {recent.day} {recent:%B %Y}</a>'
    pubs = '<a href="/files/ar.pdf">Annual Report and Accounts 2025/26</a><a href="/files/s.pdf">Trust Strategy 2026</a>'
    fetcher = Fetcher(delay=0, client=client_for({"/board-papers/": board, "/publications/": pubs, "/reports/": pubs, "/annual/": pubs}))
    (config / "organisations.csv").write_text(
        "ods_code,name,org_type,website,icb_name,status,successor_code\nRZZ,Example NHS Trust,mh_trust,https://trust.example/,,active,\n")
    from paperscraper import registry

    registry.write_sources_yaml({"RZZ": {"name": "Example NHS Trust", "listings": [
        {"url": "https://trust.example/board-papers/"}, {"url": "https://trust.example/publications/"},
        {"url": "https://trust.example/annual/", "type": "publications"}, {"url": "https://trust.example/gone/"}]}})
    results = verify.audit_listings(fetcher, workers=1)
    verdicts = {c.url.rsplit("/", 2)[-2]: c.verdict for c in results["RZZ"]}
    assert verdicts["board-papers"] == "ok" and verdicts["gone"] == "error"
    assert sorted([verdicts["publications"], verdicts["annual"]]) == ["redundant", "retype"]  # same documents: one page is enough
    verify.apply_audit(results)
    entry = registry.load_sources_yaml()["RZZ"]
    kept = {l["url"].rsplit("/", 2)[-2]: l.get("type") for l in entry["listings"]}
    assert kept.get("board-papers") is None and "gone" not in kept and list(kept.values()).count("publications") == 1
    assert entry["checked"] == date.today().isoformat() and "every listing" in entry["notes"]


@pytest.mark.skipif(not ocr.available(), reason="needs the Mac's text recognition")
def test_scanned_page_is_read(tmp_path):
    import pymupdf

    typed = make_pdf(tmp_path / "typed.pdf", ["Clozapine monitoring and relapse prevention were discussed by the board in public session."])
    with pymupdf.open(typed) as src:
        png = src[0].get_pixmap(dpi=150).tobytes("png")
    scan = pymupdf.open()
    page = scan.new_page()
    page.insert_image(page.rect, stream=png)
    scan.save(tmp_path / "scan.pdf")
    out = extract_pdf(tmp_path / "scan.pdf")
    assert "relapse prevention" in out.pages[0].lower() and out.ocr_pages == 0


def test_figures_load_from_other_layouts_and_follow_mergers(workspace, tmp_path):
    with session() as s:
        s.add_all([Organisation(ods_code="OLD", name="NHS Old ICB", slug="old", org_type="icb", status="closed", successor_code="NEW"),
                   Organisation(ods_code="NEW", name="NHS New ICB", slug="new", org_type="icb", status="active"),
                   Organisation(ods_code="RZZ", name="Example NHS Trust", slug="ex", org_type="mh_trust", status="active")])
        s.commit()
        wide = tmp_path / "league.csv"
        wide.write_text("Quarter,Trust_code,Segment,Deficit\nQ1 26/27,RZZ,3.0,Yes\n")
        n = national.load_metrics(s, "nof", {"load": {"layout": "wide", "columns": {"org": "Trust_code", "period": "Quarter"},
                                                     "values": {"Segment": ["SEG", "Segment"], "Deficit": ["DEF", "In deficit"]}}}, wide)
        long = tmp_path / "data.csv"
        long.write_text("Trust_code,Metric_ID,Metric_description,Reporting_date,Units,Value\nRZZ,OF1,Readmissions,Jun-26,%,7.5\nRZZ,OF9,Other,Jun-26,%,1\n")
        n += national.load_metrics(s, "nofd", {"load": {"layout": "long", "measures": ["OF1"], "columns": {
            "org": "Trust_code", "measure": "Metric_ID", "label": "Metric_description", "value": "Value", "period": "Reporting_date"}}}, long)
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "MH"
        ws.append(["Sub ICB name", "Practice", "Register"])
        for row in (["NHS OLD ICB - 01A", "A", 40], ["NHS OLD ICB - 01B", "B", 60], ["NHS NEW ICB - 02A", "C", 5]):
            ws.append(row)
        wb.save(tmp_path / "qof.xlsx")
        n += national.load_metrics(s, "qof", {"load": {"layout": "sheet", "sheet": "MH", "org_name": "A", "sum": True,
                                                      "values": {"C": ["REG", "Register"]}}}, tmp_path / "qof.xlsx", release="QOF, 2025-26")
        s.commit()
        got = {(m.ods_code, m.measure): (m.period, m.value) for m in s.query(Metric)}
    assert n == 4
    assert got[("RZZ", "SEG")] == ("2026-06-30", 3.0) and got[("RZZ", "DEF")][1] == 1.0 and got[("RZZ", "OF1")] == ("2026-06-30", 7.5)
    assert got[("NEW", "REG")] == ("2026-03-31", 105.0)  # the closed ICB's practices count towards its successor


def _seed(s, today: date):
    add_org(s)
    s.add(Organisation(ods_code="RYY", name="Quiet NHS Foundation Trust", slug="quiet", org_type="mh_trust", status="active"))
    doc = Document(ods_code="RZZ", url="https://trust.example/p.pdf", title="Board pack", kind="pack", status="analysed",
                   meeting_date=today - timedelta(days=30), fetched_at=datetime.now() - timedelta(days=2))
    s.add(doc)
    s.flush()
    s.add(Mention(document_id=doc.id, ods_code="RZZ", meeting_date=doc.meeting_date, page_no=4, theme="inpatient_flow",
                  term="out of area placement", count=5, weight=5, snippet="out of area placements rose again"))
    for i, value in enumerate([100, 100, 100, 200, 220, 240]):
        month = date(2026, 5 + i, 28)
        s.add(Metric(dataset="oaps", ods_code="RZZ", measure="OAP02", label="Bed days", period=month.isoformat(), value=value))
    s.commit()


def test_published_figure_and_board_attention_raise_a_signal(workspace):
    today = date(2026, 11, 16)
    tax = Taxonomy({"themes": {"inpatient_flow": {"label": "Inpatient flow", "terms": ["out of area placement"]}}, "signals": {
        "oap_pressure": {"label": "Out of area pressure", "rule": "metric", "measure": "OAP02", "rising": {"months": 3, "ratio": 1.25},
                         "with_theme": "inpatient_flow", "min_score": 10, "title": "Bed days up {change} to {value}", "score": 35},
        "quiet": {"rule": "metric", "measure": "OAP02", "below": 50, "title": "low"}}})
    with session() as s:
        _seed(s, today)
        assert rebuild_signals(s, "RZZ", tax, today) == 1
        s.commit()
        sig = s.query(Signal).one()
        assert sig.signal_type == "oap_pressure" and sig.title == "Bed days up +120% to 220" and sig.key == "OAP02:2026-10-28"
        first = sig.created
        rebuild_signals(s, "RZZ", tax, today)
        s.commit()
        assert s.query(Signal).one().created == first  # a rebuild does not make an old signal look new


def test_ranking_and_digest(workspace):
    today = date.today()
    tax = load_taxonomy()
    with session() as s:
        _seed(s, today)
        s.add(Signal(ods_code="RZZ", signal_type="product_fit", key="k", title="Digital monitoring language", detail="", score=40,
                     meeting_date=today - timedelta(days=30), created=datetime.now() - timedelta(days=1)))
        s.commit()
    engine = get_engine()
    ranked = priorities(engine, tax, today)
    assert list(ranked.ods_code) == ["RZZ", "RYY"] and ranked.score.iloc[0] > ranked.score.iloc[1]
    assert "Digital monitoring language" in ranked.why.iloc[0] and "ranked on signals alone" in ranked.why.iloc[1]
    c = changes(engine, tax, 7, today)
    text = render(c, tax)
    assert "1 new documents" in text and "Example NHS Foundation Trust" in text and "No working board-paper listing" in text
    path = write_digest(engine, tax, 7, today)
    assert path.exists() and path.parent == settings.DIGEST_DIR
    later = changes(engine, tax, 0, today)  # compared with the ranking just recorded
    assert later["ranked"].moved.fillna(0).eq(0).all()
