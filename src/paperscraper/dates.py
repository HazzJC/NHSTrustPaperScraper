"""Meeting-date parsing for the messy ways NHS sites label board papers."""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import unquote

MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",),
            ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sept", "sep"),
            ("october", "oct"), ("november", "nov"), ("december", "dec"),
        ],
        start=1,
    )
    for m in names
}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
_B, _E = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"

_DMY_WORDS = re.compile(rf"{_B}(\d{{1,2}})(?:st|nd|rd|th)?[\s.,-]*(?:of\s+)?({_MON})[a-z]*[\s.,-]*(\d{{4}}|\d{{2}}){_E}", re.IGNORECASE)
_MDY_WORDS = re.compile(rf"{_B}({_MON})[a-z]*\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}}){_E}", re.IGNORECASE)
_YMD = re.compile(rf"{_B}(20\d{{2}})[-_. ]?(0[1-9]|1[0-2])[-_. ]?(0[1-9]|[12]\d|3[01]){_E}")
_DMY_NUM = re.compile(rf"{_B}(\d{{1,2}})[./-](\d{{1,2}})[./-](\d{{4}}|\d{{2}}){_E}")
_MY_WORDS = re.compile(rf"{_B}({_MON})[a-z]*[\s.,-]+(\d{{4}}){_E}", re.IGNORECASE)
_DM_WORDS = re.compile(rf"{_B}(\d{{1,2}})(?:st|nd|rd|th)?[\s.,-]*(?:of\s+)?({_MON})[a-z]*{_E}", re.IGNORECASE)
_YEAR = re.compile(rf"{_B}(20\d{{2}})(?:\s*[/-]\s*(\d{{2}}|20\d{{2}}))?{_E}")


def _mk(y: int, m: int, d: int, today: date | None = None) -> date | None:
    if y < 100:
        y += 2000
    today = today or date.today()
    try:
        out = date(y, m, d)
    except ValueError:
        return None
    # Papers are published for meetings from 2010 up to about a year ahead.
    if out.year < 2010 or out > today + timedelta(days=400):
        return None
    return out


def parse_date(text: str | None, today: date | None = None) -> date | None:
    """First plausible full date in the text, UK day-first. Month-only dates resolve to the 1st."""
    if not text:
        return None
    for rx, order in ((_DMY_WORDS, "dmy_w"), (_MDY_WORDS, "mdy_w"), (_YMD, "ymd"), (_DMY_NUM, "dmy")):
        for m in rx.finditer(text):
            a, b, c = m.groups()
            if order == "dmy_w":
                out = _mk(int(c), MONTHS[b.lower()[:4] if b.lower()[:4] in MONTHS else b.lower()[:3]], int(a), today)
            elif order == "mdy_w":
                out = _mk(int(c), MONTHS[a.lower()[:4] if a.lower()[:4] in MONTHS else a.lower()[:3]], int(b), today)
            elif order == "ymd":
                out = _mk(int(a), int(b), int(c), today)
            else:
                out = _mk(int(c), int(b), int(a), today)
            if out:
                return out
    m = _MY_WORDS.search(text)
    if m:
        key = m.group(1).lower()
        return _mk(int(m.group(2)), MONTHS[key[:4] if key[:4] in MONTHS else key[:3]], 1, today)
    return None


def parse_day_month(text: str | None) -> tuple[int, int] | None:
    """A day and month with no year, e.g. "25 November"."""
    m = _DM_WORDS.search(text or "")
    if not m:
        return None
    key = m.group(2).lower()
    return int(m.group(1)), MONTHS[key[:4] if key[:4] in MONTHS else key[:3]]


def combine_with_year(day_month: tuple[int, int], heading: str | None, today: date | None = None) -> date | None:
    """Join "25 November" with a year heading such as "2026" or the financial year "2025/26"."""
    m = _YEAR.search(heading or "")
    if not m:
        return None
    d, mon = day_month
    y1 = int(m.group(1))
    if m.group(2):  # financial year: April to March
        return _mk(y1 if mon >= 4 else y1 + 1, mon, d, today)
    return _mk(y1, mon, d, today)


FUTURE_DAYS = 14  # papers come out about a week ahead; a date further off is a schedule, not a meeting held
_FULL_MON = "january|february|march|april|june|july|august|september|october|november|december"
_LOOSE_MY = re.compile(rf"{_B}({_FULL_MON}|May)\b[^0-9]{{0,40}}?(20\d{{2}})(?![0-9])|{_B}(20\d{{2}})[^0-9]{{0,25}}?\b({_FULL_MON}|May)\b", re.IGNORECASE)
_MONTH_ONLY = re.compile(rf"{_B}(?:({_FULL_MON})|(May)(?-i:(?<=May))){_E}", re.IGNORECASE)


def too_far_ahead(d: date | None, today: date | None = None) -> bool:
    return bool(d) and d > (today or date.today()) + timedelta(days=FUTURE_DAYS)


def _latest(month: int, day: int, today: date) -> date | None:
    """The most recent occurrence of a day and month that is not too far ahead."""
    for year in (today.year + 1, today.year, today.year - 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if not too_far_ahead(d, today):
            return d
    return None


def title_hint(text: str | None, today: date | None = None) -> tuple[date, bool] | None:
    """A date implied by a link's own wording when it holds no full date: "January Public Board Pack
    2026", "Board Pack 24 September", "July board pack". Returns (date, exact day known)."""
    if not text:
        return None
    today = today or date.today()
    m = _LOOSE_MY.search(text)
    if m:
        mon, year = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        d = _mk(int(year), MONTHS[mon.lower()], 1, today)
        return (d, False) if d else None
    dm = parse_day_month(text)
    if dm:
        d = _latest(dm[1], dm[0], today)
        return (d, True) if d else None
    m = _MONTH_ONLY.search(text)
    if m:
        d = _latest(MONTHS[(m.group(1) or m.group(2)).lower()], 1, today)
        return (d, False) if d else None
    return None


def date_from_url(url: str, today: date | None = None) -> date | None:
    """Date from the file name only. Upload folders like /2026/09/ are ignored: they are unreliable."""
    name = unquote(url.split("?")[0].rstrip("/").rsplit("/", 1)[-1])
    name = re.sub(r"\.(pdf|docx?)$", "", name, flags=re.IGNORECASE)
    return parse_date(re.sub(r"[_+]", " ", name), today) or parse_date(name.replace("-", " "), today)


def publication_date(text: str | None, today: date | None = None) -> date | None:
    """Date for an annual document: a full date if there is one, else the end of the financial year
    ("2025/26" -> 31 March 2026), else the middle of a lone year."""
    if not text:
        return None
    flat = re.sub(r"[_+]", " ", unquote(text))
    found = _publication_date(flat, today)
    # A plan "for 2027" was still published by now: never date a document in the future.
    return min(found, today or date.today()) if found else None


def _publication_date(flat: str, today: date | None) -> date | None:
    full = parse_date(flat, today)
    if full:
        return full
    # "2025/26", "2025-2026", "2025 to 2026" and file-name forms like "2025 26" (but not "2025 26 November").
    m = re.search(rf"{_B}(20\d{{2}})\s*(?:[/-]|to|\s)\s*(20\d{{2}}|\d{{2}}){_E}(?!\s*(?:{_MON})[a-z]*{_E})", flat, re.IGNORECASE)
    if m:
        y2 = int(m.group(2)) if len(m.group(2)) == 4 else int(m.group(1)[:2] + m.group(2))
        if y2 == int(m.group(1)) + 1:
            end = _mk(y2, 3, 31, today)
            # A plan for a year still running was published near its start, not at its end.
            return _mk(y2 - 1, 4, 1, today) if end and end > (today or date.today()) else end
        if y2 > int(m.group(1)):  # a multi-year strategy: date it from its first year
            return _mk(int(m.group(1)), 7, 1, today)
    years = [int(y) for y in re.findall(rf"{_B}(20\d{{2}}){_E}", flat)]
    return _mk(max(years), 7, 1, today) if years else None
