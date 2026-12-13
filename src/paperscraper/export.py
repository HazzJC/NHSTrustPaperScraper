"""Aggregations shared by the dashboard and the CRM export."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from . import settings
from .analyse import MAX_COUNT, Taxonomy
from .doctypes import load_doctypes

SCORE_SQL = f"MIN(m.count, {MAX_COUNT}) * m.weight"


def theme_scores(engine, since: date | None = None, doc_types: list[str] | None = None) -> pd.DataFrame:
    """One row per organisation, meeting date and theme. By default only dated meeting papers count
    (the types marked `trend` in document_types.yaml); pass doc_types to choose, or ["all"]."""
    doc_types = doc_types or load_doctypes().trend_keys
    every = "all" in doc_types
    keys = {f"t{i}": k for i, k in enumerate(doc_types)}
    sql = f"""
        SELECT m.ods_code, o.name AS organisation, o.org_type, m.meeting_date, m.theme,
               SUM({SCORE_SQL}) AS score, SUM(m.count) AS mentions, COUNT(DISTINCT m.document_id) AS papers
        FROM mentions m JOIN organisations o ON o.ods_code = m.ods_code JOIN documents d ON d.id = m.document_id
        WHERE m.meeting_date IS NOT NULL {"AND m.meeting_date >= :since" if since else ""}
              {"" if every else f"AND COALESCE(d.doc_type, 'board') IN ({', '.join(':' + k for k in keys)})"}
        GROUP BY m.ods_code, m.meeting_date, m.theme
    """
    df = pd.read_sql(text(sql), engine, params=({"since": since.isoformat()} if since else {}) | ({} if every else keys))
    if not df.empty:
        df["meeting_date"] = pd.to_datetime(df["meeting_date"])
    return df


def latest_metrics(engine) -> pd.DataFrame:
    """The most recent published figure for each organisation and measure."""
    return pd.read_sql(text(
        """SELECT m.ods_code, m.dataset, m.measure, m.label, m.period, m.value FROM metrics m
           JOIN (SELECT dataset, ods_code, measure, MAX(period) AS period FROM metrics GROUP BY 1, 2, 3) x
             ON x.dataset = m.dataset AND x.ods_code = m.ods_code AND x.measure = m.measure AND x.period = m.period
           ORDER BY m.ods_code, m.dataset, m.measure"""), engine)


def movers(scores: pd.DataFrame, window_days: int = 180, today: date | None = None) -> pd.DataFrame:
    """Change in each organisation's theme score: the latest window against the one before it."""
    if scores.empty:
        return pd.DataFrame(columns=["ods_code", "organisation", "theme", "recent", "previous", "change"])
    today = pd.Timestamp(today or date.today())
    cut, start = today - pd.Timedelta(days=window_days), today - pd.Timedelta(days=2 * window_days)
    recent = scores[scores.meeting_date >= cut].groupby(["ods_code", "organisation", "theme"]).score.sum()
    prev = scores[(scores.meeting_date < cut) & (scores.meeting_date >= start)].groupby(["ods_code", "organisation", "theme"]).score.sum()
    out = pd.concat([recent.rename("recent"), prev.rename("previous")], axis=1).fillna(0).reset_index()
    out["change"] = out.recent - out.previous
    return out.sort_values("change", ascending=False)


def crm_rows(engine, tax: Taxonomy, months: int = 12) -> list[dict]:
    """One row per organisation, shaped for import into a CRM as company properties."""
    since = date.today() - timedelta(days=30 * months)
    scores = theme_scores(engine, since)
    mv = movers(scores)
    orgs = pd.read_sql(text("SELECT * FROM organisations WHERE status = 'active' ORDER BY org_type, name"), engine)
    docs = pd.read_sql(
        text("SELECT ods_code, COUNT(*) AS papers, MAX(meeting_date) AS latest FROM documents "
             "WHERE status = 'analysed' GROUP BY ods_code"), engine).set_index("ods_code")
    signals = pd.read_sql(text("SELECT * FROM signals ORDER BY score DESC"), engine)
    best = pd.read_sql(
        text(f"""SELECT m.ods_code, m.theme, m.term, m.page_no, m.snippet, m.meeting_date, d.url, d.title,
                        {SCORE_SQL} AS s FROM mentions m JOIN documents d ON d.id = m.document_id
                 WHERE m.meeting_date >= :since ORDER BY s DESC"""), engine, params={"since": since.isoformat()})

    figures = latest_metrics(engine)
    from .priority import priorities

    ranked = priorities(engine, tax).set_index("ods_code")

    def label(k: str) -> str:
        return tax.themes[k].label if k in tax.themes else k

    rows = []
    for o in orgs.itertuples():
        s = scores[scores.ods_code == o.ods_code]
        top = s.groupby("theme").score.sum().sort_values(ascending=False)
        rising = mv[(mv.ods_code == o.ods_code) & (mv.change > 0)].head(3)
        sig = signals[signals.ods_code == o.ods_code]
        ex = best[best.ods_code == o.ods_code].drop_duplicates("theme").head(3)
        rows.append({
            "ODS code": o.ods_code,
            "Company name": o.name,
            "Organisation type": settings.org_type_label(o.org_type),
            "ICB": o.icb_name or "",
            "Website": o.website or "",
            "Board papers analysed": int(docs.papers.get(o.ods_code, 0)),
            "Latest meeting analysed": docs.latest.get(o.ods_code, "") or "",
            "Top themes (12 months)": "; ".join(f"{label(k)} ({v:.0f})" for k, v in top.head(4).items()),
            "Rising themes (6 months)": "; ".join(f"{label(r.theme)} (+{r.change:.0f})" for r in rising.itertuples()),
            "Priority rank": int(ranked["rank"].get(o.ods_code, 0)),
            "Priority score": float(ranked.score.get(o.ods_code, 0)),
            "Why now": str(ranked.why.get(o.ods_code, "")).replace(" | ", "; "),
            "Relevance score": round(float(top.sum()), 0) if len(top) else 0,
            "Signal count": len(sig),
            "Top signals": " | ".join(f"{r.title} [{r.meeting_date or 'undated'}]" for r in sig.head(4).itertuples()),
            "Direct mention": "Yes" if (sig.signal_type == "direct_mention").any() else "No",
            "Key excerpts": " | ".join(f"{r.meeting_date} p.{r.page_no} ({r.term}): {r.snippet[:260]}" for r in ex.itertuples()),
            "Published figures (latest)": "; ".join(
                f"{r.label}: {r.value:,.0f} ({r.period})" for r in figures[figures.ods_code == o.ods_code].head(5).itertuples()),
            "Source links": " ".join(dict.fromkeys(ex.url.tolist())),
            "Exported": datetime.now().strftime("%Y-%m-%d"),
        })
    rows.sort(key=lambda r: r["Priority rank"] or 10**6)
    return rows


def write_crm_csv(engine, tax: Taxonomy, path: Path | None = None) -> Path:
    rows = crm_rows(engine, tax)
    settings.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = path or settings.EXPORT_DIR / f"crm-organisations-{date.today().isoformat()}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["ODS code"])
        w.writeheader()
        w.writerows(rows)
    return path
