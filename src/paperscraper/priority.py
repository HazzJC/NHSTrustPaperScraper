"""Rank organisations for attention, and say why.

The score blends three things, each as a 0-100 position among organisations of the same type:
what the board has been discussing (attention), how that is changing (momentum), and the signals
raised (triggers). Weights and the window are the `priority:` section of the taxonomy file.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
from sqlalchemy import text

from .analyse import Taxonomy
from .export import theme_scores
from .signals import signal_labels

COLUMNS = ["ods_code", "organisation", "org_type", "score", "rank", "attention", "momentum", "triggers", "papers", "latest", "why"]


def _position(s: pd.Series) -> pd.Series:
    """0-100 position within the group; organisations with nothing to rank sit at 0."""
    out = s.rank(pct=True, method="average") * 100
    return out.where(s > 0, 0.0) if (s >= 0).all() else out


def priorities(engine, tax: Taxonomy, today: date | None = None) -> pd.DataFrame:
    today = today or date.today()
    cfg = tax.priority or {}
    days = int(30.5 * int(cfg.get("window_months", 6)))
    weights = {"attention": 0.4, "momentum": 0.2, "triggers": 0.4} | (cfg.get("weights") or {})
    theme_w, signal_w, per_type = cfg.get("themes") or {}, cfg.get("signals") or {}, int(cfg.get("per_type", 3))
    cut, start = pd.Timestamp(today - timedelta(days=days)), today - timedelta(days=2 * days)

    orgs = pd.read_sql(text("SELECT ods_code, name AS organisation, org_type FROM organisations WHERE status = 'active'"), engine)
    if orgs.empty:
        return pd.DataFrame(columns=COLUMNS)
    scores = theme_scores(engine, start)
    if not scores.empty:
        scores = scores[scores.meeting_date <= pd.Timestamp(today)].copy()
        scores["w"] = scores.score * scores.theme.map(lambda k: float(theme_w.get(k, 1)))
    recent = scores[scores.meeting_date >= cut] if not scores.empty else scores
    before = scores[scores.meeting_date < cut] if not scores.empty else scores
    sig = pd.read_sql(text("SELECT ods_code, signal_type, title, score, meeting_date FROM signals"), engine)
    if not sig.empty:
        # Signals tied to a meeting only count while that meeting is inside the window.
        when = pd.to_datetime(sig.meeting_date)
        sig = sig[when.isna() | (when >= cut)].copy()
        sig["w"] = sig.score * sig.signal_type.map(lambda k: float(signal_w.get(k, 1)))
        sig = sig.sort_values("w", ascending=False)
    docs = pd.read_sql(text(
        "SELECT ods_code, COUNT(*) AS papers, MAX(meeting_date) AS latest FROM documents "
        "WHERE status = 'analysed' AND COALESCE(doc_type, 'board') = 'board' AND meeting_date >= :cut AND meeting_date <= :today GROUP BY ods_code"),
        engine, params={"cut": cut.date().isoformat(), "today": today.isoformat()}).set_index("ods_code")

    def total(df: pd.DataFrame) -> pd.Series:
        return df.groupby("ods_code").w.sum() if not df.empty else pd.Series(dtype=float)

    out = orgs.set_index("ods_code")
    out["attention_raw"] = total(recent).reindex(out.index).fillna(0.0)
    out["momentum_raw"] = out.attention_raw - total(before).reindex(out.index).fillna(0.0)
    top = sig.groupby(["ods_code", "signal_type"]).head(per_type) if not sig.empty else sig
    out["triggers_raw"] = (top.groupby("ods_code").w.sum() if not top.empty else pd.Series(dtype=float)).reindex(out.index).fillna(0.0)
    for part in ("attention", "momentum", "triggers"):
        out[part] = out.groupby("org_type")[f"{part}_raw"].transform(_position).round(0)
    out["score"] = sum(out[p] * float(weights[p]) for p in ("attention", "momentum", "triggers")).round(0)
    out["papers"] = docs.papers.reindex(out.index).fillna(0).astype(int)
    out["latest"] = docs.latest.reindex(out.index)

    labels = signal_labels(tax)
    themes_by_org = recent.groupby(["ods_code", "theme"]).w.sum() if not recent.empty else pd.Series(dtype=float)
    change = (themes_by_org - before.groupby(["ods_code", "theme"]).w.sum()).dropna() if not before.empty and not recent.empty else pd.Series(dtype=float)

    def theme_label(k: str) -> str:
        return tax.themes[k].label if k in tax.themes else k

    def why(code: str) -> str:
        reasons: list[str] = []
        mine = sig[sig.ods_code == code].drop_duplicates("signal_type").head(3) if not sig.empty else sig
        reasons += [f"{labels.get(r.signal_type, r.signal_type)}: {r.title}" for r in mine.itertuples()]
        if code in themes_by_org.index.get_level_values(0):
            best = themes_by_org[code].sort_values(ascending=False)
            reasons.append("Most attention on " + ", ".join(theme_label(k).lower() for k in best.head(2).index))
        if len(change) and code in change.index.get_level_values(0):
            up = change[code].sort_values(ascending=False)
            if up.iloc[0] > 0:
                reasons.append(f"Rising: {theme_label(up.index[0]).lower()} (+{up.iloc[0]:.0f})")
        if not out.papers[code]:
            reasons.append("No dated board papers in the window, so ranked on signals alone")
        return " | ".join(reasons)

    out["why"] = [why(code) for code in out.index]
    out = out.sort_values(["score", "triggers_raw", "attention_raw"], ascending=False).reset_index()
    out["rank"] = range(1, len(out) + 1)
    return out[COLUMNS]
