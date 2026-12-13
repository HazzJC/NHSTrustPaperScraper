from __future__ import annotations

from datetime import date

import pytest

from paperscraper.analyse import Taxonomy
from paperscraper.dates import combine_with_year, date_from_url, parse_date, parse_day_month
from paperscraper.discover import classify, parse_listing
from paperscraper.registry import name_key, slugify

TODAY = date(2026, 11, 16)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Board papers 28 October 2026 (16.12MB)", date(2026, 10, 28)),
        ("Thursday 9th October 2025", date(2025, 10, 9)),
        ("Meeting held on 25.11.26", date(2026, 11, 25)),
        ("20260916-nhs-gm-board-public-papers-combined", date(2026, 9, 16)),
        ("00-2026.04.01-WNL-Board", date(2026, 4, 1)),
        ("Board pack July 2026", date(2026, 7, 1)),
        ("September 23, 2026 agenda", date(2026, 9, 23)),
        ("Version 3 of 12 documents", None),
        ("31 February 2026", date(2026, 2, 1)),  # impossible day: falls back to the month
        ("Papers from 12 March 1999", None),
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text, TODAY) == expected


def test_day_month_with_year_heading():
    dm = parse_day_month("25 November papers")
    assert dm == (25, 11)
    assert combine_with_year(dm, "2026", TODAY) == date(2026, 11, 25)
    # Financial-year headings run April to March.
    assert combine_with_year((12, 2), "2025/26", TODAY) == date(2026, 2, 12)
    assert combine_with_year((12, 6), "2025/26", TODAY) == date(2025, 6, 12)


def test_date_from_url_ignores_upload_folder():
    assert date_from_url("https://x.nhs.uk/wp-content/uploads/2022/07/Board-Pack.pdf", TODAY) is None
    assert date_from_url("https://x.nhs.uk/wp-content/uploads/2022/07/Board-Pack-28-January-2026.pdf", TODAY) == date(2026, 1, 28)


def test_classify():
    assert classify("Public Board Pack") == "pack"
    assert classify("Approved minutes of the board") == "minutes"
    assert classify("Agenda") == "agenda"
    assert classify("Agenda and papers") == "pack"
    assert classify("Item 7 Finance report") == "item"


LISTING = """
<html><body><nav><a href="/privacy-policy.pdf">Privacy policy</a></nav>
<h2>2026</h2>
<table>
 <tr><td>28 October 2026</td><td><a href="/wp-content/uploads/2025/11/Meeting-Book.pdf">Papers (16MB)</a></td>
     <td><a href="/download_file/view/812/243">Agenda</a></td></tr>
 <tr><td>Board meeting</td><td><a href="/download/board-pack.pdf?ver=91&doc=docm93jijm4n123">25 September full pack</a></td></tr>
</table>
<ul><li><a href="/about/board/papers/2025/">Board papers 2025</a></li>
    <li><a href="/about/board/papers/?paged=2">Next</a></li>
    <li><a href="/contact-us/">Contact</a></li>
    <li><a href="https://elsewhere.example/board/papers/2025/">Other site</a></li></ul>
</body></html>
"""


def test_parse_listing_finds_documents_dates_and_pages():
    cands, pages = parse_listing(LISTING, "https://trust.nhs.uk/about/board/papers/")
    by_url = {c.url.rsplit("/", 1)[-1][:12]: c for c in cands}
    assert len(cands) == 3  # the privacy policy is ignored
    book = next(c for c in cands if "Meeting-Book" in c.url)
    assert (book.meeting_date, book.date_source, book.kind) == (date(2026, 10, 28), "context", "pack")
    agenda = next(c for c in cands if "download_file" in c.url)  # no file extension: recognised by platform
    assert agenda.kind == "agenda" and agenda.meeting_date == date(2026, 10, 28)
    pack = next(c for c in cands if "docm93" in c.url)  # "25 September" + the 2026 heading
    assert pack.meeting_date == date(2026, 9, 25)
    assert pages == ["https://trust.nhs.uk/about/board/papers/2025/", "https://trust.nhs.uk/about/board/papers/?paged=2"]
    assert by_url


def test_parse_listing_include_exclude():
    cands, _ = parse_listing(LISTING, "https://trust.nhs.uk/about/board/papers/", {"exclude": "agenda"})
    assert all(c.kind != "agenda" for c in cands)
    cands, _ = parse_listing(LISTING, "https://trust.nhs.uk/about/board/papers/", {"include": "full pack"})
    assert len(cands) == 1


def test_date_only_link_text_gets_a_readable_title():
    html = '<ul><li><a href="/files/a.pdf">28 October 2026 (16.12MB)</a></li></ul>'
    cands, _ = parse_listing(html, "https://trust.nhs.uk/board/")
    assert cands[0].title == "Board papers 28 October 2026"


TAX = Taxonomy({"themes": {
    "flow": {"label": "Flow", "weight": 2, "capture_money": True, "terms": ["out of area placement", "length of stay"],
             "acronyms": ["OAPs"], "needs_context": ["length of stay"], "boost": {"out of area placement": 2}},
    "outreach": {"label": "Outreach", "terms": ["assertive outreach"], "acronyms": ["DNA"], "needs_context": ["DNA"]},
}})


def test_matcher_counts_phrases_plurals_and_hyphens():
    text = "Out-of-area placements rose. We spent £1.2m on out of area\nplacements; OAPs remain a risk. " * 2
    hits = {h.term: h for h in TAX.match_page(text)}
    assert hits["out of area placement"].count == 4
    assert hits["out of area placement"].weight == 4  # theme weight 2 x boost 2
    assert hits["OAPs"].count == 2
    assert "£1.2m" in hits["out of area placement"].money


def test_acronyms_are_case_sensitive_and_guarded_terms_need_company():
    assert TAX.match_page("The dna rate and average length of stay were reported to the committee.") == []
    assert {h.term for h in TAX.match_page("DNA rates fell after assertive outreach teams were set up locally.")} == {"DNA", "assertive outreach"}
    # A guarded term on its own page does not count.
    assert TAX.match_page("DNA rates were discussed at length by the committee this month.") == []


def test_name_keys_keep_word_order():
    assert name_key("NHS North West London ICB") != name_key("NHS WEST AND NORTH LONDON INTEGRATED CARE BOARD")
    assert name_key("Leeds & York Partnership NHS FT") == name_key("LEEDS AND YORK PARTNERSHIP NHS FOUNDATION TRUST")
    assert slugify("Pennine Care NHS Foundation Trust") == "pennine-care"
    assert slugify("NHS Greater Manchester ICB") == "greater-manchester"


def test_platform_download_links_without_extensions():
    html = """
    <a href="/download_file/c89eb083-5bf1-45f1-834c-245e21cd8b2a/382">Public Board of Directors papers 11 June 2026</a>
    <a href="/board-papers/nhs-icb/560-icb-board-papers-15-july-2026/file">ICB Board papers 15 July 2026</a>
    <a href="/about-us/our-board">Our board</a>
    """
    cands, _ = parse_listing(html, "https://example.nhs.uk/board")
    assert [c.meeting_date for c in cands] == [date(2026, 6, 11), date(2026, 7, 15)]


def test_zip_of_papers_is_read_as_one_pack(tmp_path):
    import zipfile

    import pymupdf

    from paperscraper.extract import extract

    def pdf(text):
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), text)
        return doc.tobytes()

    path = tmp_path / "pack.docx"  # a zip is sniffed as Word from its first bytes
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("02 Finance report.pdf", pdf("Out of area placements cost"))
        zf.writestr("01 Agenda.pdf", pdf("Agenda for the board"))
        zf.writestr("notes.txt", "ignored")
    ex = extract(path, "docx")
    assert len(ex.pages) == 2
    assert "Agenda" in ex.pages[0] and "Out of area" in ex.pages[1]
    assert ex.section_for(2) == "02 Finance report"
