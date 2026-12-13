"""Rule-based signals: things in the papers that deserve a person's attention.

The rules live in the `signals:` section of the taxonomy file, so they change with the themes and
nothing here is specific to one product or clinical area. Signals are rebuilt from mentions each
run, which makes them idempotent.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from .analyse import Taxonomy, score
from .doctypes import load_doctypes
from .models import Document, Mention, Metric, Signal, utcnow

# Used when a taxonomy file has no `signals:` section: the two rules that need no theme names.
DEFAULT_RULES = {
    "surge": {"label": "Attention up sharply", "rule": "surge", "min_score": 12, "ratio": 2},
    "new_focus": {"label": "New focus", "rule": "new_focus", "min_score": 3, "after_meetings": 3},
}


def signal_labels(tax: Taxonomy) -> dict[str, str]:
    rules = tax.signals or DEFAULT_RULES
    return {key: r.get("label", key.replace("_", " ").capitalize()) for key, r in rules.items()}


RECENT_DAYS = 183  # "the board is discussing it" means in dated papers from about the last six months


def _fmt(value: float, ratio: bool = False) -> str:
    if ratio:
        return f"{value:.0%}"
    return f"{value:,.0f}" if abs(value) >= 100 or float(value).is_integer() else f"{value:.1f}"


def rebuild_signals(session, ods_code: str, tax: Taxonomy, today: date | None = None) -> int:
    today = today or date.today()
    # A signal keeps the date it was first raised, so "new this week" stays meaningful across rebuilds.
    first_raised = {(s.signal_type, s.key): s.created for s in session.query(Signal).filter_by(ods_code=ods_code)}
    session.query(Signal).filter_by(ods_code=ods_code).delete()
    mentions = session.query(Mention).filter_by(ods_code=ods_code).all()
    series: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for m in session.query(Metric).filter_by(ods_code=ods_code).order_by(Metric.period):
        if not series[m.measure] or series[m.measure][-1][0] != m.period:  # the same measure can sit in two datasets
            series[m.measure].append((m.period, m.value))
    if not mentions and not series:
        return 0
    docs = {d.id: d for d in session.query(Document).filter_by(ods_code=ods_code)}
    out: dict[tuple[str, str], Signal] = {}

    def add(kind: str, key: str, title: str, detail: str, score_: float, doc_id=None, when: date | None = None):
        key = key[:200]
        raised = first_raised.get((kind, key)) or (docs[doc_id].fetched_at if doc_id and docs[doc_id].fetched_at else None) or utcnow()
        out.setdefault(
            (kind, key),
            Signal(ods_code=ods_code, signal_type=kind, key=key, title=title[:300], detail=detail,
                   score=score_, document_id=doc_id, meeting_date=when, created=raised),
        )

    def label(theme: str) -> str:
        return tax.themes[theme].label if theme in tax.themes else theme

    def where(m: Mention) -> str:
        return f"p.{m.page_no} of {docs[m.document_id].title}: {m.snippet}"

    by_page: dict[tuple[int, int], list[Mention]] = defaultdict(list)
    for m in mentions:
        by_page[(m.document_id, m.page_no)].append(m)

    # Meeting-level theme scores for the trend rules. Only dated meeting papers count: an annual
    # report is not a meeting and would look like a sudden burst of attention.
    trend_types = set(load_doctypes().trend_keys)
    per_meeting: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for m in mentions:
        if m.meeting_date and (docs[m.document_id].doc_type or "board") in trend_types:
            per_meeting[m.meeting_date][m.theme] += score(m.count, m.weight)
    meetings = sorted(per_meeting)
    recent_theme: dict[str, float] = defaultdict(float)
    for d, themes in per_meeting.items():
        if d >= today - timedelta(days=RECENT_DAYS):
            for theme, val in themes.items():
                recent_theme[theme] += val

    for kind, rule in (tax.signals or DEFAULT_RULES).items():
        how = rule.get("rule")
        base = float(rule.get("score", 20))
        title = rule.get("title", rule.get("label", kind))

        if how == "theme":
            for m in mentions:
                if m.theme == rule["theme"]:
                    add(kind, f"{m.document_id}:{m.page_no}:{m.term}", title.format(term=m.term, terms=m.term, money=m.money or "", theme=label(m.theme)),
                        where(m), base, m.document_id, m.meeting_date)

        elif how == "together":
            terms, context_themes = set(rule.get("terms") or []), set(rule.get("with_themes") or [])
            anchor = rule.get("anchor_theme")
            for (doc_id, page_no), ms in by_page.items():
                hit = [m for m in ms if m.term in terms]
                themes_here = {m.theme for m in ms}
                context = themes_here & context_themes
                if not hit or not context:
                    continue
                if anchor and anchor not in themes_here and len(context) < 2:
                    continue
                if not rule.get("count_own_theme", True) and {m.theme for m in hit} == context:
                    continue
                d = docs[doc_id]
                add(kind, f"{doc_id}:{page_no}",
                    title.format(term=hit[0].term, terms=", ".join(sorted({m.term for m in hit})), money=hit[0].money or "", theme=label(hit[0].theme)),
                    where(hit[0]), base + float(rule.get("score_per_term", 0)) * len(hit), doc_id, d.meeting_date)

        elif how == "money":
            for m in mentions:
                if m.theme == rule["theme"] and m.money and m.weight >= float(rule.get("min_weight", 0)):
                    add(kind, f"{m.document_id}:{m.page_no}", title.format(term=m.term, terms=m.term, money=m.money, theme=label(m.theme)),
                        where(m), base, m.document_id, m.meeting_date)

        elif how == "metric":
            # A published figure, alone or together with what the board is discussing.
            ratio = bool(rule.get("ratio_of"))
            if ratio:
                top, bottom = (dict(series.get(k, [])) for k in rule["ratio_of"])
                values = [(p, top[p] / bottom[p]) for p in sorted(top) if bottom.get(p)]
            else:
                values = series.get(rule.get("measure", ""), [])
            if not values:
                continue
            period, value = values[-1]
            ok, change = True, None
            if "above" in rule:
                ok = ok and value > float(rule["above"])
            if "below" in rule:
                ok = ok and value < float(rule["below"])
            rising = rule.get("rising")
            if rising:
                n = int(rising.get("months", 3))
                now, before = [v for _, v in values[-n:]], [v for _, v in values[-2 * n:-n]]
                if len(before) < n or not sum(before):
                    continue
                change = (sum(now) / n) / (sum(before) / n)
                value = sum(now) / n
                ok = ok and change >= float(rising.get("ratio", 1.25)) and value >= float(rising.get("min", 0))
            theme = rule.get("with_theme")
            if theme:
                ok = ok and recent_theme.get(theme, 0) >= float(rule.get("min_score", 1))
            if ok:
                words = {"value": _fmt(value, ratio), "period": period, "change": f"{change - 1:+.0%}" if change else "",
                         "theme": label(theme) if theme else ""}
                detail = f"Published figure for the period ending {period}."
                if theme:
                    detail += f" {label(theme)} scored {recent_theme[theme]:.0f} in board papers over the last six months."
                add(kind, f"{rule.get('measure') or '/'.join(rule['ratio_of'])}:{period}", title.format(**words), detail, base, None, date.fromisoformat(period))

        elif how == "surge" and len(meetings) >= 3:
            latest, prior = meetings[-1], meetings[-5:-1]
            for theme, val in per_meeting[latest].items():
                avg = sum(per_meeting[d].get(theme, 0.0) for d in prior) / len(prior)
                if val >= float(rule.get("min_score", 12)) and val >= float(rule.get("ratio", 2)) * max(avg, 1.0):
                    add(kind, f"{theme}:{latest}", f"{label(theme)}: attention up sharply",
                        f"Score {val:.0f} at the {latest} meeting against an average of {avg:.0f} over the previous {len(prior)}.",
                        base + min(val / max(avg, 1.0), 10), None, latest)

        elif how == "new_focus":
            gap = int(rule.get("after_meetings", 3))
            for theme in {m.theme for m in mentions}:
                with_theme = [d for d in meetings if per_meeting[d].get(theme, 0) >= float(rule.get("min_score", 3))]
                if with_theme and meetings.index(with_theme[0]) >= gap:
                    add(kind, theme, f"{label(theme)}: first appears {with_theme[0]}",
                        f"Not seen in the {meetings.index(with_theme[0])} earlier meetings held.", float(rule.get("score", 15)), None, with_theme[0])

        elif how == "combined" and meetings:
            # One signal per organisation, at the latest meeting, so it does not repeat for every meeting.
            d, s = meetings[-1], per_meeting[meetings[-1]]
            thresholds = rule.get("thresholds") or {}
            if thresholds and all(s.get(t, 0) >= float(v) for t, v in thresholds.items()):
                add(kind, "latest", title, f"Scores at {d}: " + ", ".join(f"{label(t).lower()} {s[t]:.0f}" for t in thresholds) + ".",
                    base, None, d)

    session.add_all(out.values())
    return len(out)
