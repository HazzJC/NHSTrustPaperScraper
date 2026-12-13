"""The weekly "what changed" summary: new papers, new signals, who moved, what needs fixing."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.dialects.sqlite import insert

from . import settings
from .analyse import Taxonomy
from .doctypes import load_doctypes
from .export import movers, theme_scores
from .models import PriorityHistory
from .priority import priorities
from .signals import signal_labels


def changes(engine, tax: Taxonomy, days: int = 7, today: date | None = None) -> dict:
    """Everything the digest reports, as tables, so the dashboard can show the same thing."""
    today = today or date.today()
    since = datetime.combine(today - timedelta(days=days), datetime.min.time())
    p = {"since": since.isoformat(sep=" ")}
    new_docs = pd.read_sql(text(
        """SELECT d.ods_code, o.name AS organisation, COALESCE(d.doc_type, 'board') AS doc_type, COUNT(*) AS documents,
                  MAX(d.meeting_date) AS latest
           FROM documents d JOIN organisations o ON o.ods_code = d.ods_code
           WHERE d.status = 'analysed' AND d.fetched_at >= :since GROUP BY d.ods_code, COALESCE(d.doc_type, 'board')
           ORDER BY documents DESC"""), engine, params=p)
    new_signals = pd.read_sql(text(
        """SELECT s.ods_code, o.name AS organisation, s.signal_type, s.title, s.detail, s.score, s.meeting_date, d.url
           FROM signals s JOIN organisations o ON o.ods_code = s.ods_code LEFT JOIN documents d ON d.id = s.document_id
           WHERE s.created >= :since AND (s.meeting_date IS NULL OR s.meeting_date >= :year)
           ORDER BY s.score DESC, s.meeting_date DESC"""), engine, params=p | {"year": (today - timedelta(days=365)).isoformat()})
    ranked = priorities(engine, tax, today)
    last = pd.read_sql(text(
        """SELECT ods_code, score AS previous_score, rank AS previous_rank FROM priority_history
           WHERE day = (SELECT MAX(day) FROM priority_history WHERE day <= :day)"""), engine, params={"day": (today - timedelta(days=days)).isoformat()})
    ranked = ranked.merge(last, on="ods_code", how="left")
    ranked["moved"] = ranked.previous_rank - ranked["rank"]  # positive = climbed
    scores = theme_scores(engine, today - timedelta(days=200))
    moved = movers(scores, window_days=90, today=today) if not scores.empty else pd.DataFrame()
    national = pd.read_sql(text("SELECT dataset, release, rows_loaded FROM national_files WHERE fetched_at >= :since ORDER BY dataset"), engine, params=p)
    broken = pd.read_sql(text(
        """SELECT s.ods_code, o.name AS organisation, s.url, s.status, s.failures, s.last_error
           FROM sources s JOIN organisations o ON o.ods_code = s.ods_code
           WHERE s.enabled AND o.status = 'active' AND s.status IN ('error', 'empty', 'blocked') ORDER BY s.failures DESC, o.name"""), engine)
    no_board = pd.read_sql(text(
        """SELECT o.ods_code, o.name AS organisation FROM organisations o WHERE o.status = 'active' AND NOT EXISTS (
               SELECT 1 FROM sources s WHERE s.ods_code = o.ods_code AND s.enabled AND s.status = 'ok'
                 AND COALESCE(json_extract(s.options, '$.type'), 'board') = 'board') ORDER BY o.name"""), engine)
    return {"today": today, "days": days, "new_docs": new_docs, "new_signals": new_signals, "ranked": ranked,
            "movers": moved, "national": national, "broken": broken, "no_board": no_board}


def grouped_signals(sig: pd.DataFrame) -> pd.DataFrame:
    """One line per organisation, kind of signal and paper: a term found on twelve pages is one finding."""
    if sig.empty:
        return sig.assign(pages=[])
    keys = ["ods_code", "organisation", "signal_type", "url", "meeting_date"]
    filled = sig.fillna({"url": "", "meeting_date": ""})
    out = filled.groupby(keys, sort=False).agg(title=("title", "first"), score=("score", "max"), pages=("title", "size")).reset_index()
    return out.sort_values(["score", "meeting_date"], ascending=False)


def render(c: dict, tax: Taxonomy, top: int = 15) -> str:
    """The digest as Markdown."""
    labels, doctypes = signal_labels(tax), load_doctypes()
    today, days = c["today"], c["days"]
    docs, sig, ranked = c["new_docs"], c["new_signals"], c["ranked"]
    lines = [f"# What changed: {days} days to {today:%d %B %Y}", ""]
    lines += [f"- **{int(docs.documents.sum()) if len(docs) else 0} new documents** from {docs.ods_code.nunique() if len(docs) else 0} organisations",
              f"- **{len(grouped_signals(sig))} new signals**" + (f", {int((grouped_signals(sig).signal_type == 'direct_mention').sum())} naming the company or a named product directly" if len(sig) else ""),
              f"- **{len(c['broken'])} listing pages** not working; **{len(c['no_board'])} organisations** with no working board-paper listing", ""]

    lines += ["## Who to look at first", "", "| Rank | Organisation | Score | Move | Why |", "|---|---|---|---|---|"]
    for r in ranked.head(top).itertuples():
        move = "new" if pd.isna(r.moved) else ("same" if r.moved == 0 else f"{'up' if r.moved > 0 else 'down'} {abs(int(r.moved))}")
        lines.append(f"| {r.rank} | {r.organisation} | {r.score:.0f} | {move} | {r.why.replace('|', ';')[:330]} |")
    climbers = ranked[ranked.moved >= 5].sort_values("moved", ascending=False).head(5)
    if len(climbers):
        lines += ["", "Biggest climbers: " + "; ".join(f"{r.organisation} (up {int(r.moved)} to {r.rank})" for r in climbers.itertuples()) + "."]

    lines += ["", "## New signals", ""]
    if sig.empty:
        lines.append("None.")
    grouped = grouped_signals(sig)
    for r in grouped.head(30).itertuples():
        when = f", meeting {r.meeting_date}" if r.meeting_date and r.url else (f", period to {r.meeting_date}" if r.meeting_date else "")
        link = f" ([source]({r.url}))" if r.url else ""
        pages = f" (on {r.pages} pages)" if r.pages > 1 else ""
        lines.append(f"- **{r.organisation}** — {labels.get(r.signal_type, r.signal_type)}: {r.title}{pages}{when}{link}")
    if len(grouped) > 30:
        lines.append(f"- ... and {len(grouped) - 30} more on the dashboard's Signals page.")

    lines += ["", "## New documents", ""]
    if docs.empty:
        lines.append("None.")
    else:
        for code, g in list(docs.groupby("ods_code", sort=False))[:25]:
            parts = ", ".join(f"{int(r.documents)} {doctypes.label(r.doc_type).lower()}" for r in g.itertuples())
            latest = g.latest.dropna().max() if g.latest.notna().any() else None
            lines.append(f"- {g.organisation.iloc[0]}: {parts}" + (f" (latest dated {latest})" if latest else ""))
        if docs.ods_code.nunique() > 25:
            lines.append(f"- ... and {docs.ods_code.nunique() - 25} more organisations.")

    mv = c["movers"]
    if len(mv):
        up = mv[mv.change > 0].head(8)
        if len(up):
            lines += ["", "## Themes gaining attention (last 3 months against the 3 before)", ""]
            for r in up.itertuples():
                name = tax.themes[r.theme].label if r.theme in tax.themes else r.theme
                lines.append(f"- {r.organisation}: {name} {r.previous:.0f} -> {r.recent:.0f}")

    if len(c["national"]):
        lines += ["", "## National figures updated", ""]
        lines += [f"- {r.dataset}: {r.release} ({int(r.rows_loaded):,} figures)" for r in c["national"].itertuples()]

    lines += ["", "## Needs attention", ""]
    if c["no_board"].empty and c["broken"].empty:
        lines.append("Nothing.")
    if len(c["no_board"]):
        lines.append("No working board-paper listing: " + ", ".join(c["no_board"].organisation) + ".")
    for r in c["broken"].head(15).itertuples():
        lines.append(f"- {r.organisation}: {r.status} for {int(r.failures)} run(s): {r.url}")
    if len(c["broken"]) > 15:
        lines.append(f"- ... and {len(c['broken']) - 15} more on the dashboard's Manage page.")
    return "\n".join(lines) + "\n"


def write_digest(engine, tax: Taxonomy, days: int = 7, today: date | None = None) -> Path:
    """Write the digest to data/digests/ and record today's ranking for next time's comparison."""
    today = today or date.today()
    c = changes(engine, tax, days, today)
    settings.DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    path = settings.DIGEST_DIR / f"digest-{today.isoformat()}.md"
    path.write_text(render(c, tax))
    rows = [{"day": today, "ods_code": r.ods_code, "score": float(r.score), "rank": int(r.rank)} for r in c["ranked"].itertuples()]
    if rows:
        with engine.begin() as conn:
            stmt = insert(PriorityHistory).values(rows)
            conn.execute(stmt.on_conflict_do_update(index_elements=["day", "ods_code"], set_={"score": stmt.excluded.score, "rank": stmt.excluded.rank}))
    return path
