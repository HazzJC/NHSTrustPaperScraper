"""PaperScraper dashboard. Run with: uv run streamlit run dashboard/app.py"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from itertools import pairwise

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy import text

from paperscraper import registry, settings
from paperscraper.analyse import load_taxonomy
from paperscraper.db import get_engine, session
from paperscraper.doctypes import BOARD, PUBLICATIONS, load_doctypes
from paperscraper.export import SCORE_SQL, crm_rows, theme_scores
from paperscraper.priority import priorities
from paperscraper.signals import signal_labels

st.set_page_config(page_title="Board paper intelligence", layout="wide")

BLUE, GRID, MUTED, ACCENT, SURFACE, EMPTY = "#2a78d6", "#e1e0d9", "#898781", "#c2410c", "#fcfcfb", "#e9e8e2"
SEQ = ["#cde2fb", "#86b6ef", "#3987e5", "#1c5cab", "#0d366b"]
ENGINE = get_engine()
TAX = load_taxonomy()
LABEL = {k: t.label for k, t in TAX.themes.items()}
SIGNAL_NAMES = signal_labels(TAX)
DOCTYPES = load_doctypes()
PERIODS = {3: "Last 3 months", 6: "Last 6 months", 12: "Last 12 months", 24: "Last 2 years", 0: "All time"}
# Signal labels are coloured by what they are about: named directly, an opening, a change, or a pressure.
_SIGNAL_FAMILY = {"direct_mention": "violet", "opportunity_window": "green", "product_fit": "green", "surge": "blue", "new_focus": "blue"}
SIGNAL_COLOURS = [_SIGNAL_FAMILY.get(k, "orange") for k in SIGNAL_NAMES]


def _theme():
    return {
        "config": {
            "view": {"stroke": None},
            "axis": {"gridColor": GRID, "domainColor": "#c3c2b7", "tickColor": "#c3c2b7", "labelColor": MUTED,
                     "titleColor": MUTED, "labelFontSize": 11, "titleFontSize": 11},
            "bar": {"cornerRadiusEnd": 4},
            "line": {"strokeWidth": 2},
        }
    }


alt.theme.register("papers", enable=True)(_theme)


@st.cache_data(ttl=300)
def q(sql: str, **params) -> pd.DataFrame:
    return pd.read_sql(text(sql), ENGINE, params=params)


@st.cache_data(ttl=300)
def _scores(since: date | None, doc_types: tuple[str, ...]) -> pd.DataFrame:
    df = theme_scores(ENGINE, since, list(doc_types))
    if not df.empty:
        df["theme_label"] = df.theme.map(LABEL).fillna(df.theme)
    return df


@st.cache_data(ttl=300)
def ranking() -> pd.DataFrame:
    return priorities(ENGINE, TAX)


@st.cache_data(ttl=300)
def monthly(doc_types: tuple[str, ...], months: int = 6) -> dict[str, list[int]]:
    """Each organisation's total theme score for each of the last few months, oldest first."""
    df = _scores(date.today() - timedelta(days=31 * months), doc_types)
    if df.empty:
        return {}
    idx = pd.period_range(end=pd.Timestamp.today(), periods=months, freq="M")
    p = df.assign(m=df.meeting_date.dt.to_period("M")).pivot_table(index="ods_code", columns="m", values="score", aggfunc="sum")
    p = p.reindex(columns=idx).fillna(0)
    return {code: [round(float(v)) for v in row] for code, row in zip(p.index, p.values)}


# ----------------------------------------------------------------------------------- filters --
def sidebar_filters() -> None:
    """One set of filters, shown under the page list and applied on every page."""
    sb = st.sidebar
    sb.caption("Filters apply to every page")
    types = q("SELECT DISTINCT org_type FROM organisations WHERE status = 'active' ORDER BY 1").org_type.tolist()
    sb.selectbox("Organisation type", ["All"] + types, key="f_type",
                 format_func=lambda t: "All organisations" if t == "All" else settings.org_type_label(t) + "s")
    sb.selectbox("Period", list(PERIODS), index=2, key="f_months", format_func=PERIODS.get)
    have = q("SELECT DISTINCT COALESCE(doc_type, 'board') AS t FROM documents WHERE status = 'analysed'").t.tolist()
    options = ["trend", "all"] + [t for t in DOCTYPES.types if t in have and t != BOARD]
    if len(options) > 2:
        names = {"trend": DOCTYPES.label(BOARD), "all": "All documents"}
        sb.selectbox("Documents counted", options, key="f_docs", format_func=lambda k: names.get(k) or DOCTYPES.label(k))


def f_type() -> str | None:
    t = st.session_state.get("f_type", "All")
    return None if t == "All" else t


def f_since() -> date | None:
    m = st.session_state.get("f_months", 12)
    return date.today() - timedelta(days=round(30.5 * m)) if m else None


def since_iso() -> str:
    return f_since().isoformat() if f_since() else "0000-01-01"


def doc_choice() -> tuple[str, ...]:
    pick = st.session_state.get("f_docs", "trend")
    return tuple(DOCTYPES.trend_keys) if pick == "trend" else (pick,)


def by_type(df: pd.DataFrame, col: str = "org_type") -> pd.DataFrame:
    t = f_type()
    return df[df[col] == t] if t and len(df) else df


def scores(since: date | None = None) -> pd.DataFrame:
    return _scores(since, doc_choice())


def orgs() -> pd.DataFrame:
    return q("SELECT * FROM organisations WHERE status = 'active' ORDER BY name")


def empty_state() -> bool:
    n = q("SELECT COUNT(*) AS n FROM documents WHERE status = 'analysed'").n[0]
    if n == 0:
        st.info("No papers have been collected yet. Go to **Manage**, open the **Run** tab and press **Collect everything now**. "
                "The first collection takes about 15 minutes.")
        return True
    return False


# ------------------------------------------------------------------------------ click-through --
def nav() -> int:
    """Counts jumps to an organisation. It is part of widget keys so a selection is used only once."""
    return st.session_state.get("nav", 0)


def open_org(code: str, theme: str | None = None) -> None:
    st.session_state.update(org=code, org_theme=theme, nav=nav() + 1)
    st.switch_page(ORG_PAGE)


def clickable(view: pd.DataFrame, codes: pd.Series, key: str, themes: pd.Series | None = None, **kw) -> None:
    """A table whose rows open the organisation they belong to."""
    ev = st.dataframe(view, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                      key=f"{key}_{nav()}", **kw)
    rows = ev.selection.rows
    if rows:
        theme = themes.iloc[rows[0]] if themes is not None else None
        open_org(codes.iloc[rows[0]], theme if isinstance(theme, str) else None)


def _picked(ev, name: str) -> dict | None:
    """The point clicked in a chart, if any."""
    try:
        sel = ev.selection[name]
    except Exception:
        return None
    return sel[0] if isinstance(sel, list) and sel else None


def page_link(url: str | None, page_no: int) -> str:
    return f"{url}#page={page_no}" if url and url.startswith("http") else ""


def _plain(s) -> str:
    """Text that is safe inside a Markdown label."""
    return str(s).replace("[", "(").replace("]", ")").replace("$", "\\$")


def _day(d) -> str:
    return "undated" if d is None or pd.isna(d) else pd.to_datetime(d).strftime("%d %b %Y")


def excerpt_cards(df: pd.DataFrame, key: str, limit: int = 30, show_org: bool = True) -> None:
    """One bordered card per passage: who, when, which theme and term, the text, and a link to the page."""
    for i, r in enumerate(df.head(limit).itertuples()):
        term, theme = getattr(r, "term", None), getattr(r, "theme", None)
        section, money = getattr(r, "section", None), getattr(r, "money", None)
        with st.container(border=True):
            a, b = st.columns([5, 1], vertical_alignment="center")
            if show_org:
                if a.button(r.organisation, key=f"{key}_{nav()}_{i}", type="tertiary", help="Open this organisation"):
                    open_org(r.ods_code, theme)
            else:
                a.markdown(f"**{_plain(r.title)}**")
            link = page_link(r.url, r.page_no)
            b.markdown(f"[Open at page {r.page_no}]({link})" if link else f"Page {r.page_no}")
            tags = []
            if theme:
                tags.append(f":blue-badge[{_plain(LABEL.get(theme, theme))}]")
            if term:
                tags.append(f":violet-badge[{_plain(term)} ×{r.count}]")
            if section:
                tags.append(f":gray-badge[{_plain(section)[:70]}]")
            if money:
                tags.append(f":orange-badge[Figures nearby: {_plain(money)[:80]}]")
            where = _day(r.meeting_date) + (f" · {_plain(r.title)}" if show_org else "")
            st.markdown(" ".join(tags) + f"  \n:gray[{where}]")
            snippet = str(r.snippet).replace("$", "\\$")
            if term:
                snippet = re.sub(re.escape(term), lambda m: f"**{m.group(0)}**", snippet, flags=re.IGNORECASE)
            st.markdown(snippet)
    if len(df) > limit:
        st.caption(f"Showing {limit} of {len(df)}. Narrow the filters to see the rest.")


# ----------------------------------------------------------------------------------- signals --
def signals_frame(code: str | None = None) -> pd.DataFrame:
    return q("""SELECT s.ods_code, o.org_type, s.signal_type, o.name AS organisation, s.meeting_date, s.title, s.detail,
                       s.score, s.created, d.url
                FROM signals s JOIN organisations o ON o.ods_code = s.ods_code
                LEFT JOIN documents d ON d.id = s.document_id
                WHERE (:code IS NULL OR s.ods_code = :code)
                ORDER BY s.score DESC, s.meeting_date DESC""", code=code)


def collapse(df: pd.DataFrame) -> pd.DataFrame:
    """The same flag raised on several pages of one paper becomes one row with a page count."""
    if df.empty or "pages" in df:
        return df
    keys = ["ods_code", "organisation", "signal_type", "title", "meeting_date", "url"]
    out = df.fillna({"meeting_date": "", "url": ""}).groupby(keys, sort=False).agg(
        detail=("detail", "first"), created=("created", "min"), pages=("title", "size")).reset_index()
    return out.replace({"meeting_date": {"": None}, "url": {"": None}})


def signal_chip() -> object:
    return st.column_config.MultiselectColumn("Type", options=list(SIGNAL_NAMES.values()), color=SIGNAL_COLOURS, width="medium")


def signals_table(df: pd.DataFrame, key: str, limit: int = 200, show_org: bool = True, height: int | None = None) -> None:
    if df.empty:
        st.info("No signals match.")
        return
    df = collapse(df)
    df = df.head(limit).reset_index(drop=True)
    fresh = pd.to_datetime(df.created) >= pd.Timestamp.now() - pd.Timedelta(days=7)
    view = pd.DataFrame({
        "New": fresh.map({True: "New", False: ""}),
        "Type": [[SIGNAL_NAMES.get(s, s)] for s in df.signal_type],
        "Organisation": df.organisation, "Meeting or period": df.meeting_date, "Signal": df.title, "Pages": df.pages, "Detail": df.detail, "Source": df.url})
    cfg = {"Pages": st.column_config.NumberColumn(width="small", help="Pages of the paper that raised it"),
           "Type": signal_chip(), "New": st.column_config.TextColumn(width="small", help="First raised in the last 7 days"),
           "Source": st.column_config.LinkColumn(display_text="Open"), "Detail": st.column_config.TextColumn(width="large")}
    extra = {"height": height} if height else {}
    if show_org:
        clickable(view, df.ods_code, key, column_config=cfg, **extra)
    else:
        st.dataframe(view.drop(columns="Organisation"), hide_index=True, width="stretch", column_config=cfg, **extra)


# ------------------------------------------------------------------------------------- pages --
def this_week():
    from paperscraper.digest import changes, grouped_signals, render

    st.title("This week")
    if empty_state():
        return
    days = st.segmented_control("What counts as new", [7, 14, 30], default=7, format_func=lambda d: f"Last {d} days") or 7
    c = changes(ENGINE, TAX, days)
    docs, sig, ranked = c["new_docs"], grouped_signals(c["new_signals"]), c["ranked"]
    tot = q("""SELECT (SELECT COUNT(*) FROM documents WHERE status='analysed') AS papers,
                      (SELECT COUNT(DISTINCT ods_code) FROM documents WHERE status='analysed') AS orgs""").iloc[0]
    k = st.columns(6)
    k[0].metric("New documents", int(docs.documents.sum()) if len(docs) else 0)
    k[1].metric("New signals", len(sig))
    k[2].metric("Named directly", int((sig.signal_type == "direct_mention").sum()) if len(sig) else 0)
    k[3].metric("Listings not working", len(c["broken"]))
    k[4].metric("Documents analysed", f"{int(tot.papers):,}")
    k[5].metric("Organisations covered", f"{int(tot.orgs)} of {len(orgs())}")

    st.subheader("Who to look at first")
    st.caption("Tick a row to open that organisation. Scores are positions among organisations of the same type, 0 to 100: what the "
               "board discusses (attention), how that is changing (momentum) and the signals raised (triggers).")
    show = by_type(ranked).reset_index(drop=True)
    trend = monthly(doc_choice())
    view = pd.DataFrame({
        "Rank": show["rank"], "Organisation": show.organisation, "Score": show.score,
        "Move": show.moved.map(lambda m: "" if pd.isna(m) else ("=" if m == 0 else f"{'+' if m > 0 else ''}{int(m)}")),
        "Attention": show.attention, "Momentum": show.momentum, "Triggers": show.triggers,
        "Last 6 months": show.ods_code.map(lambda code: trend.get(code, [])),
        "Latest paper": show.latest, "Why": show.why.str.replace(" | ", "\n", regex=False)})
    bar = lambda: st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d", width="small")
    clickable(view, show.ods_code, "prio", height=520, column_config={
        "Organisation": st.column_config.TextColumn(width="medium"),
        "Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d", width="small"),
        "Move": st.column_config.TextColumn(width="small", help="Places moved since the previous weekly summary"),
        "Attention": bar(), "Momentum": bar(), "Triggers": bar(),
        "Last 6 months": st.column_config.BarChartColumn(y_min=0, help="Theme score in board papers, month by month", width="small"),
        "Why": st.column_config.TextColumn(width="large")})

    st.subheader("New signals")
    kinds = orgs().set_index("ods_code").org_type
    if len(sig) and f_type():
        sig = sig[sig.ods_code.map(kinds) == f_type()]
    if sig.empty:
        st.caption("None in this period.")
    else:
        sig = sig.reset_index(drop=True)
        view = pd.DataFrame({"Type": [[SIGNAL_NAMES.get(s, s)] for s in sig.signal_type], "Organisation": sig.organisation,
                             "Signal": sig.title, "Pages": sig.pages, "Meeting or period": sig.meeting_date, "Source": sig.url})
        clickable(view, sig.ods_code, "newsig", height=360,
                  column_config={"Type": signal_chip(), "Source": st.column_config.LinkColumn(display_text="Open")})

    st.subheader("Biggest movers")
    st.caption("Theme score in the last 3 months against the 3 months before.")
    mv = c["movers"]
    mv = mv[mv.previous > 0] if len(mv) else mv
    if len(mv) and f_type():
        mv = mv[mv.ods_code.map(kinds) == f_type()]
    if mv.empty:
        st.info("Not enough history yet: movers need board papers from two three-month periods.")
    else:
        cols = {"organisation": "Organisation", "Theme": "Theme", "recent": "Last 3 months", "previous": "3 months before", "change": "Change"}
        mv = mv.assign(Theme=mv.theme.map(LABEL)).round({"recent": 0, "previous": 0, "change": 0})
        a, b = st.columns(2)
        with a:
            st.markdown("**Rising**")
            up = mv.head(12).reset_index(drop=True)
            clickable(up[list(cols)].rename(columns=cols), up.ods_code, "rising", themes=up.theme)
        with b:
            st.markdown("**Falling**")
            down = mv.tail(12).iloc[::-1].reset_index(drop=True)
            clickable(down[list(cols)].rename(columns=cols), down.ods_code, "falling", themes=down.theme)

    with st.expander("Full digest (also written weekly to data/digests/)"):
        body = render(c, TAX)
        st.download_button("Download as Markdown", body.encode(), file_name=f"digest-{date.today().isoformat()}.md", mime="text/markdown")
        st.markdown(body)


def organisation():
    if empty_state():
        return
    o = orgs()
    have = set(q("SELECT DISTINCT ods_code FROM documents WHERE status='analysed'").ods_code)
    o = o[o.ods_code.isin(have)]
    ranked = ranking()
    codes, name_of = o.ods_code.tolist(), dict(zip(o.ods_code, o.name))
    cur = st.session_state.get("org") or st.query_params.get("org")
    if cur not in codes:
        top_ranked = ranked[ranked.ods_code.isin(codes)]
        cur = top_ranked.ods_code.iloc[0] if len(top_ranked) else codes[0]
    code = st.selectbox("Organisation", codes, index=codes.index(cur), format_func=name_of.get, key=f"org_pick_{nav()}")
    st.session_state["org"] = code
    org = o[o.ods_code == code].iloc[0]

    st.title(org["name"])
    st.caption(f"{org.ods_code} · {settings.org_type_label(org.org_type)}"
               + (f" · {org.icb_name}" if isinstance(org.icb_name, str) and org.icb_name else "")
               + (f" · [{org.website}]({org.website})" if isinstance(org.website, str) and org.website else ""))

    docs = q("""SELECT meeting_date, COALESCE(doc_type, 'board') AS doc_type, kind, title, page_count, ocr_pages, url, path FROM documents
                WHERE ods_code = :c AND status = 'analysed' ORDER BY meeting_date DESC""", c=code)
    board = docs[(docs.doc_type == BOARD) & docs.meeting_date.notna()].sort_values(["meeting_date", "page_count"], ascending=False)
    sig = signals_frame(code)
    new_sig = int((pd.to_datetime(sig.created) >= pd.Timestamp.now() - pd.Timedelta(days=7)).sum()) if len(sig) else 0
    r = ranked[ranked.ods_code == code]
    same = ranked[ranked.org_type == org.org_type].reset_index(drop=True)
    place = int(same.index[same.ods_code == code][0]) + 1 if len(r) else None
    k = st.columns(5)
    k[0].metric("Priority rank", f"{place} of {len(same)}" if place else "Not ranked",
                help=f"Among {settings.org_type_label(org.org_type).lower()}s" + (f"; {int(r['rank'].iloc[0])} of {len(ranked)} overall" if place else ""))
    k[1].metric("Priority score", f"{r.score.iloc[0]:.0f}" if place else "n/a", help="0 to 100")
    k[2].metric("Latest board paper", pd.to_datetime(board.meeting_date.max()).strftime("%d %b %y") if len(board) else "None")
    k[3].metric("Documents analysed", len(docs))
    k[4].metric("Signals", len(sig), delta=f"{new_sig} new this week" if new_sig else None, delta_color="off")

    df = scores(f_since())
    df = df[df.ods_code == code]
    top = df.groupby("theme_label").score.sum().sort_values(ascending=False)
    a, b = st.columns([3, 2])
    with a.container(border=True):
        st.markdown("**Why now**")
        why = [w.strip() for w in str(r.why.iloc[0]).split(" | ") if w.strip()] if place else []
        st.markdown("\n".join(f"- {_plain(w)}" for w in why) or "Nothing stands out yet.")
        if len(top):
            st.markdown("Strongest themes: " + " ".join(f":blue-badge[{_plain(t)}]" for t in top.index[:3]))
    with b.container(border=True):
        st.markdown("**Latest board paper**")
        if len(board):
            p = board.iloc[0]
            pages = f" · {int(p.page_count)} pages" if pd.notna(p.page_count) else ""
            st.markdown(f"{_plain(p.title)}  \n:gray[{_day(p.meeting_date)}{pages}]")
            if page_link(p.url, 1):
                st.markdown(f"[Open the paper]({p.url})")
        else:
            st.markdown("No dated board paper has been collected.")

    st.subheader("Timeline")
    st.caption(f"{PERIODS[st.session_state.get('f_months', 12)]}. Each circle is a theme at one meeting, sized by its score. "
               "Diamonds on the top row are signals. Hover for detail.")
    org_timeline(df, sig, top)

    st.subheader("Signals")
    signals_table(sig, f"orgsig_{code}", show_org=False, height=min(400, 38 * (len(sig) + 1) + 4) if len(sig) else None)

    published_figures(code, org.org_type)

    st.subheader("Excerpts")
    themes_here = top.index.tolist()
    if not themes_here:
        st.caption("No dated mentions in this period. Widen the period in the sidebar.")
    else:
        want = LABEL.get(st.session_state.get("org_theme") or "")
        default = want if want in themes_here else themes_here[0]
        theme = st.pills("Theme", themes_here, default=default, key=f"ex_theme_{code}_{nav()}") or default
        tkey = next((k for k, v in LABEL.items() if v == theme), theme)
        meeting = st.columns([1, 2])[0].selectbox("Meeting", ["All meetings"] + docs.meeting_date.dropna().astype(str).unique().tolist(), key=f"ex_meet_{code}")
        ex = q(f"""SELECT m.ods_code, o.name AS organisation, m.meeting_date, d.title, d.url, m.page_no, m.term, m.count, m.snippet, m.money,
                          {SCORE_SQL} AS s FROM mentions m JOIN documents d ON d.id = m.document_id
                   JOIN organisations o ON o.ods_code = m.ods_code
                   WHERE m.ods_code = :c AND m.theme = :t ORDER BY s DESC, m.meeting_date DESC""", c=code, t=tkey)
        if meeting != "All meetings":
            ex = ex[ex.meeting_date.astype(str) == meeting]
        excerpt_cards(ex, f"orgex_{code}", show_org=False)

    st.subheader("Documents")
    docs["Folder"] = docs.path.map(lambda p: str(settings.CORPUS_DIR / p))
    docs["kind"] = [k if t == BOARD else DOCTYPES.label(t) for k, t in zip(docs.kind, docs.doc_type)]
    st.dataframe(
        docs[["meeting_date", "kind", "title", "page_count", "ocr_pages", "url", "Folder"]].rename(columns={
            "meeting_date": "Date", "kind": "Type", "title": "Document", "page_count": "Pages",
            "ocr_pages": "Pages without text", "url": "Source"}),
        hide_index=True, width="stretch", column_config={"Source": st.column_config.LinkColumn(display_text="Open")},
    )


def org_timeline(df: pd.DataFrame, sig: pd.DataFrame, top: pd.Series) -> None:
    """Themes and signals on one time axis."""
    s = sig.dropna(subset=["meeting_date"]).assign(meeting_date=lambda d: pd.to_datetime(d.meeting_date)) if len(sig) else sig
    if len(s) and f_since():
        s = s[s.meeting_date >= pd.Timestamp(f_since())]
    if df.empty and not len(s):
        st.info("No dated mentions or signals in this period. Widen the period in the sidebar.")
        return
    rows = ["Signals"] + top.index.tolist()
    y = alt.Y("row:N", sort=rows, scale=alt.Scale(domain=rows), title=None, axis=alt.Axis(labelLimit=280, grid=True))
    x = alt.X("meeting_date:T", title=None, axis=alt.Axis(format="%b %y", labelAngle=0, grid=False))
    layers = []
    if not df.empty:
        layers.append(alt.Chart(df.assign(row=df.theme_label)).mark_circle(color=BLUE, opacity=0.85, stroke=SURFACE, strokeWidth=2).encode(
            x=x, y=y, size=alt.Size("score:Q", scale=alt.Scale(range=[50, 700]), legend=alt.Legend(title="Theme score", orient="bottom")),
            tooltip=[alt.Tooltip("theme_label", title="Theme"), alt.Tooltip("meeting_date:T", title="Meeting", format="%d %b %Y"),
                     alt.Tooltip("score", format=".0f", title="Score"), alt.Tooltip("mentions", title="Mentions")]))
    if len(s):
        sg = s.groupby("meeting_date").agg(n=("title", "size"), what=("title", lambda t: "; ".join(list(dict.fromkeys(t))[:4]))).reset_index()
        sg["row"] = "Signals"
        layers.append(alt.Chart(sg).mark_point(shape="diamond", filled=True, color=ACCENT, size=150, opacity=1, stroke=SURFACE, strokeWidth=2).encode(
            x=x, y=y, tooltip=[alt.Tooltip("meeting_date:T", title="Meeting or period", format="%d %b %Y"),
                               alt.Tooltip("n", title="Signals"), alt.Tooltip("what", title="Including")]))
    st.altair_chart(alt.layer(*layers).properties(height=30 * len(rows) + 30), width="stretch")
    if not df.empty:
        with st.expander("View as a table"):
            st.dataframe(df.pivot_table(index="meeting_date", columns="theme_label", values="score", aggfunc="sum").fillna(0).round(0)
                         .sort_index(ascending=False), width="stretch")


def themes():
    st.title("Themes")
    if empty_state():
        return
    view = st.segmented_control("View", ["One theme", "All themes", "Map"], default="One theme", key="theme_view") or "One theme"
    df = by_type(scores(f_since()))
    if view == "Map":
        icb_map()
    elif df.empty:
        st.info("No dated mentions in this period. Widen the period in the sidebar.")
    elif view == "All themes":
        heat_map(df)
    else:
        one_theme(df)


def heat_map(df: pd.DataFrame) -> None:
    st.subheader("Where each organisation's attention sits")
    st.caption("Share of each organisation's theme score that goes to each theme, so large and small boards compare fairly. "
               "Organisations are in priority order. Click a cell to open that organisation at that theme.")
    everyone = st.toggle("Show every organisation", value=False, help="Otherwise the 20 highest-priority of each type")
    prio = ranking().set_index("ods_code").score
    order = df.groupby("theme_label").score.sum().sort_values(ascending=False).index.tolist()
    kinds = sorted(df.org_type.unique())
    for kind in kinds:
        sub = df[df.org_type == kind]
        heat = sub.groupby(["ods_code", "organisation", "theme", "theme_label"], as_index=False).score.sum()
        heat["share"] = heat.score / heat.groupby("ods_code").score.transform("sum")
        names = heat.drop_duplicates("ods_code").assign(p=lambda d: d.ods_code.map(prio).fillna(-1)).sort_values("p", ascending=False)
        keep = names if everyone else names.head(20)
        heat = heat[heat.ods_code.isin(keep.ods_code)]
        if len(kinds) > 1:
            st.markdown(f"**{settings.org_type_label(kind)}s**" + ("" if everyone or len(names) <= 20 else f" · top 20 of {len(names)}"))
        pick = alt.selection_point(name="cell", fields=["ods_code", "theme"])
        ev = st.altair_chart(
            alt.Chart(heat).mark_rect(stroke=SURFACE, strokeWidth=2).encode(
                x=alt.X("theme_label:N", sort=order, title=None, axis=alt.Axis(labelAngle=-30, labelLimit=220, orient="top", labelAlign="left", labelOverlap=False),
                     scale=alt.Scale(domain=order)),
                y=alt.Y("organisation:N", sort=keep.organisation.tolist(), title=None, axis=alt.Axis(labelLimit=340, labelOverlap=False)),
                color=alt.Color("share:Q", scale=alt.Scale(range=SEQ), legend=alt.Legend(title="Share of score", format=".0%")),
                tooltip=[alt.Tooltip("organisation", title="Organisation"), alt.Tooltip("theme_label", title="Theme"),
                         alt.Tooltip("share", format=".0%", title="Share"), alt.Tooltip("score", format=".0f", title="Score")],
            ).add_params(pick).properties(height=150 + 26 * len(keep)),
            width="stretch", on_select="rerun", key=f"heat_{kind}_{nav()}",
        )
        hit = _picked(ev, "cell")
        if hit and hit.get("ods_code"):
            open_org(hit["ods_code"], hit.get("theme"))
    with st.expander("View as a table"):
        st.dataframe(df.pivot_table(index="organisation", columns="theme_label", values="score", aggfunc="sum").fillna(0).round(0),
                     width="stretch")


def one_theme(df: pd.DataFrame) -> None:
    keys = list(LABEL)
    start = st.session_state.get("org_theme") if st.session_state.get("org_theme") in LABEL else ("neighbourhood" if "neighbourhood" in LABEL else keys[0])
    key = st.selectbox("Theme", keys, index=keys.index(start), format_func=LABEL.get)
    st.caption(TAX.themes[key].why)
    kind = f_type()
    df = df[df.theme == key]
    if df.empty:
        st.info("No mentions of this theme in the period.")
        return

    left, right = st.columns(2)
    by_org = df.groupby(["ods_code", "organisation"], as_index=False).agg(
        score=("score", "sum"), mentions=("mentions", "sum"), meetings=("meeting_date", "nunique"))
    by_org["per_meeting"] = by_org.score / by_org.meetings
    by_org = by_org.sort_values("per_meeting", ascending=False)
    with left:
        st.subheader("Organisations")
        st.caption("Average score per meeting. Click a bar to open the organisation.")
        pick = alt.selection_point(name="bar", fields=["ods_code"])
        ev = st.altair_chart(
            alt.Chart(by_org.head(25)).mark_bar(color=BLUE, size=14).encode(
                x=alt.X("per_meeting:Q", title=None),
                y=alt.Y("organisation:N", sort="-x", title=None, axis=alt.Axis(labelLimit=300)),
                tooltip=[alt.Tooltip("organisation", title="Organisation"), alt.Tooltip("per_meeting", format=".0f", title="Score per meeting"),
                         alt.Tooltip("mentions", title="Mentions"), alt.Tooltip("meetings", title="Meetings")],
            ).add_params(pick).properties(height=max(200, 24 * min(len(by_org), 25))),
            width="stretch", on_select="rerun", key=f"themebar_{key}_{nav()}",
        )
        hit = _picked(ev, "bar")
        if hit and hit.get("ods_code"):
            open_org(hit["ods_code"], key)
    trend = df.assign(quarter=df.meeting_date.dt.to_period("Q").dt.start_time).groupby("quarter", as_index=False).agg(
        score=("score", "sum"), orgs=("ods_code", "nunique"), meetings=("meeting_date", "nunique"))
    trend["per_meeting"] = trend.score / trend.meetings
    right.subheader("Trend")
    right.caption("Average score per meeting across the organisations shown, by quarter.")
    right.altair_chart(
        alt.Chart(trend).mark_line(color=BLUE, point=alt.OverlayMarkDef(size=70, color=BLUE)).encode(
            x=alt.X("quarter:T", title=None, axis=alt.Axis(format="%b %Y", tickCount=max(len(trend), 1))),
            y=alt.Y("per_meeting:Q", title=None, scale=alt.Scale(zero=True)),
            tooltip=[alt.Tooltip("quarter:T", title="Quarter starting", format="%b %Y"),
                     alt.Tooltip("per_meeting", format=".0f", title="Score per meeting"), alt.Tooltip("orgs", title="Organisations")],
        ).properties(height=300),
        width="stretch",
    )

    st.subheader("Terms used")
    terms = q("""SELECT m.term AS Term, SUM(m.count) AS Mentions, COUNT(DISTINCT m.ods_code) AS Organisations
                 FROM mentions m JOIN organisations o ON o.ods_code = m.ods_code
                 WHERE m.theme = :t AND m.meeting_date >= :s AND (:k IS NULL OR o.org_type = :k) GROUP BY m.term ORDER BY 2 DESC""",
              t=key, s=since_iso(), k=kind)
    st.dataframe(terms, hide_index=True, width="stretch", height=250,
                 column_config={"Mentions": st.column_config.ProgressColumn(min_value=0, max_value=int(terms.Mentions.max() or 1), format="%d")})

    st.subheader("Strongest excerpts")
    term = st.selectbox("Term", ["All terms"] + terms.Term.tolist())
    ex = q(f"""SELECT m.ods_code, o.name AS organisation, o.org_type, m.theme, m.meeting_date, d.title, d.url, m.page_no, m.term, m.count,
                      m.snippet, m.money, {SCORE_SQL} AS s FROM mentions m JOIN documents d ON d.id = m.document_id
               JOIN organisations o ON o.ods_code = m.ods_code
               WHERE m.theme = :t AND m.meeting_date >= :s AND (:k IS NULL OR o.org_type = :k)
               ORDER BY s DESC, m.meeting_date DESC LIMIT 400""", t=key, s=since_iso(), k=kind)
    if term != "All terms":
        ex = ex[ex.term == term]
    excerpt_cards(ex, f"themeex_{key}")


# --------------------------------------------------------------------------------------- map --
def _icb_key(name: str) -> str:
    return re.sub(r"[^a-z]", "", re.sub(r"\b(nhs|integrated care board|icb)\b", "", name.lower().replace("&", "and")))


def _clockwise(ring: list, want: bool) -> list:
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in pairwise(ring))
    return ring if (area < 0) == want else ring[::-1]


@st.cache_data
def icb_shapes() -> list[dict]:
    """ICB outlines (ONS, April 2026), with rings wound the way the chart library expects."""
    path = settings.CONFIG_DIR / "geo" / "icb-2026.geojson"
    if not path.exists():
        return []
    out = []
    for f in json.loads(path.read_text())["features"]:
        g = f["geometry"]
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        polys = [[_clockwise(ring, i == 0) for i, ring in enumerate(p)] for p in polys]
        out.append({"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": polys}, "name": _icb_key(f["properties"]["ICB26NM"])})
    return out


def icb_map() -> None:
    shapes = icb_shapes()
    if not shapes:
        st.info("The boundary file config/geo/icb-2026.geojson is missing.")
        return
    st.subheader("Integrated care boards across England")
    options = {"priority": "Priority score"} | LABEL
    a, _ = st.columns([1, 2])
    pick = a.selectbox("Colour by", list(options), format_func=options.get)
    icbs = orgs()
    icbs = icbs[icbs.org_type == "icb"]
    if pick == "priority":
        vals, unit = ranking().set_index("ods_code").score, "Priority score"
    else:
        df = scores(f_since())
        g = df[df.theme == pick].groupby("ods_code").agg(score=("score", "sum"), meetings=("meeting_date", "nunique"))
        vals, unit = g.score / g.meetings, "Score per meeting"
    st.caption(("Position among ICBs, 0 to 100. " if pick == "priority" else f"{PERIODS[st.session_state.get('f_months', 12)]}. ")
               + "Click an area or tick a row to open that board. Grey means no dated board paper in the period. "
               "Trusts are not mapped because their areas overlap. Boundaries: Office for National Statistics, April 2026.")
    code_of, name_of = {_icb_key(n): c for c, n in zip(icbs.ods_code, icbs.name)}, dict(zip(icbs.ods_code, icbs.name))
    feats = []
    for s in shapes:
        code = code_of.get(s["name"])
        v = vals.get(code) if code else None
        feats.append(s | {"ods_code": code, "organisation": name_of.get(code, "Not in the organisation list"),
                          "value": None if v is None or pd.isna(v) else round(float(v), 1)})
    left, right = st.columns([3, 2])
    with left:
        sel = alt.selection_point(name="area", fields=["ods_code"])
        ev = st.altair_chart(
            alt.Chart(alt.Data(values=feats)).mark_geoshape(stroke=SURFACE, strokeWidth=1).encode(
                color=alt.condition("isValid(datum.value)", alt.Color("value:Q", scale=alt.Scale(range=SEQ), legend=alt.Legend(title=unit, orient="top-left")),
                                    alt.value(EMPTY)),
                tooltip=[alt.Tooltip("organisation:N", title="Board"), alt.Tooltip("value:Q", title=unit)],
            ).project(type="mercator").add_params(sel).properties(height=640),
            width="stretch", on_select="rerun", key=f"map_{pick}_{nav()}",
        )
        hit = _picked(ev, "area")
        if hit and hit.get("ods_code"):
            open_org(hit["ods_code"], None if pick == "priority" else pick)
    with right:
        table = pd.DataFrame([{"ods_code": f["ods_code"], "Board": f["organisation"], unit: f["value"]} for f in feats if f["ods_code"]])
        table = table.sort_values(unit, ascending=False, na_position="last").reset_index(drop=True)
        top = float(table[unit].max()) if table[unit].notna().any() else 1.0
        clickable(table[["Board", unit]], table.ods_code, f"maptable_{pick}", height=640,
                  themes=None if pick == "priority" else pd.Series([pick] * len(table)),
                  column_config={"Board": st.column_config.TextColumn(width="medium"),
                                 unit: st.column_config.ProgressColumn(min_value=0, max_value=max(top, 1.0), format="%.0f")})


def search():
    st.title("Search")
    if empty_state():
        return
    term = st.text_input("Search every page of every paper", placeholder='e.g. "out of area" spend, clozapine clinic, remote monitoring')
    st.caption('Use quotes for an exact phrase, OR between alternatives, and * for word endings (relaps*). '
               'The organisation type and period in the sidebar apply; undated documents are always included.')
    if not term:
        return
    try:
        df = q("""SELECT o.ods_code, o.name AS organisation, o.org_type, d.meeting_date, d.title, d.url, p.page_no, p.section,
                         snippet(pages_fts, 0, '**', '**', ' … ', 48) AS snippet
                  FROM pages_fts JOIN pages p ON p.id = pages_fts.rowid
                  JOIN documents d ON d.id = p.document_id JOIN organisations o ON o.ods_code = d.ods_code
                  WHERE pages_fts MATCH :t AND (d.meeting_date IS NULL OR d.meeting_date >= :s) ORDER BY bm25(pages_fts) LIMIT 300""",
               t=term, s=since_iso())
    except Exception:
        st.warning("That search could not be read. Check that quotes are closed, or simplify it.")
        return
    df = by_type(df)
    st.write(f"{len(df)} pages" + (" (first 300)" if len(df) == 300 else "") + f" across {df.organisation.nunique()} organisations")
    excerpt_cards(df, "search", limit=60)


def signals():
    st.title("Signals")
    if empty_state():
        return
    st.caption("Rule-based flags. They point at passages worth reading; they are not conclusions. Tick a row to open the organisation.")
    kinds = st.multiselect("Type", list(SIGNAL_NAMES), format_func=SIGNAL_NAMES.get)
    df = by_type(signals_frame())
    if f_since():
        when = pd.to_datetime(df.meeting_date)
        df = df[when.isna() | (when >= pd.Timestamp(f_since()))]
    if kinds:
        df = df[df.signal_type.isin(kinds)]
    df = collapse(df)
    counts = df.signal_type.value_counts()
    if len(counts):
        st.markdown(" ".join(f":{_SIGNAL_FAMILY.get(s, 'orange')}-badge[{_plain(SIGNAL_NAMES.get(s, s))} {n}]" for s, n in counts.items()))
    signals_table(df, "allsig", limit=500, height=620)


def coverage():
    st.title("Coverage and health")
    df = q("""SELECT o.ods_code, o.name, o.org_type,
                     (SELECT GROUP_CONCAT(DISTINCT s.status) FROM sources s WHERE s.ods_code = o.ods_code AND s.enabled) AS listing,
                     (SELECT MAX(s.last_ok) FROM sources s WHERE s.ods_code = o.ods_code) AS last_ok,
                     (SELECT MAX(s.last_error) FROM sources s WHERE s.ods_code = o.ods_code AND s.enabled AND s.status != 'ok') AS problem,
                     SUM(d.status = 'analysed') AS analysed,
                     SUM(d.status IN ('discovered','fetched','extracted')) AS waiting,
                     SUM(d.status = 'blocked') AS blocked, SUM(d.status = 'failed') AS failed,
                     SUM(COALESCE(d.ocr_pages, 0)) AS no_text_pages,
                     MAX(CASE WHEN d.status = 'analysed' AND COALESCE(d.doc_type, 'board') = 'board' THEN d.meeting_date END) AS latest
              FROM organisations o LEFT JOIN documents d ON d.ods_code = o.ods_code
              WHERE o.status = 'active' GROUP BY o.ods_code ORDER BY o.org_type DESC, o.name""")
    df["listing"] = df.listing.fillna("no listing URL")
    counts_cols = ["analysed", "waiting", "blocked", "failed", "no_text_pages"]
    df[counts_cols] = df[counts_cols].fillna(0).astype(int)

    def state(r):
        if r.blocked or "blocked" in r.listing:
            return "Blocked: use inbox"
        if r.listing == "no listing URL":
            return "No listing URL"
        if "new" in r.listing and not r.analysed:
            return "Not run yet"
        if not r.analysed:
            return "Nothing collected"
        if r.listing != "ok":
            return "Listing problem"
        return "OK"

    df["State"] = df.apply(state, axis=1)
    df = by_type(df)
    counts = df.State.value_counts()
    cols = st.columns(len(counts))
    for col, (name, n) in zip(cols, counts.items()):
        col.metric(name, int(n))
    only = st.toggle("Only show organisations needing attention")
    view = df[df.State != "OK"] if only else df
    st.dataframe(
        view[["State", "ods_code", "name", "analysed", "waiting", "failed", "blocked", "no_text_pages", "latest", "last_ok", "problem"]].rename(columns={
            "ods_code": "ODS", "name": "Organisation", "analysed": "Analysed", "waiting": "Waiting", "failed": "Failed",
            "blocked": "Blocked", "no_text_pages": "Pages without text", "latest": "Latest meeting",
            "last_ok": "Listing last read", "problem": "Problem"}),
        hide_index=True, width="stretch", height=600,
    )
    st.caption(f"For blocked sites, save the PDFs into `{settings.INBOX_DIR}/<ODS code>/` and run `uv run papers ingest`.")
    nat = q("""SELECT dataset AS Dataset, release AS Release, fetched_at AS Fetched, rows_loaded AS "Figures loaded", release_url AS Source
               FROM national_files ORDER BY dataset""")
    st.subheader("National datasets")
    if nat.empty:
        st.caption("None downloaded yet. Run `uv run papers national`.")
    else:
        st.dataframe(nat, hide_index=True, width="stretch", column_config={"Source": st.column_config.LinkColumn(display_text="Open")})
    pace = q("""SELECT host AS Site, ROUND(delay, 1) AS "Seconds between requests", ROUND(floor, 1) AS "Fastest allowed",
                       crawl_delay AS "Site's stated crawl delay", last_run_requests AS "Requests last run",
                       last_run_rejections AS "Pushed back last run", throttled AS "Throttled (all time)",
                       dropped AS "Dropped (all time)", blocked AS "Refused (all time)"
                FROM host_stats ORDER BY last_run_rejections DESC, delay DESC""")
    st.subheader("Pacing")
    if pace.empty:
        st.caption("No run has recorded pacing yet.")
    else:
        req, rej = int(pace["Requests last run"].sum()), int(pace["Pushed back last run"].sum())
        c = st.columns(4)
        c[0].metric("Requests last run", f"{req:,}")
        c[1].metric("Pushed back", f"{rej / max(req, 1):.1%}")
        c[2].metric("Sites at fastest allowed pace", int((pace["Seconds between requests"] <= pace["Fastest allowed"]).sum()))
        c[3].metric("Sites slowed down", int((pace["Seconds between requests"] > pace["Fastest allowed"]).sum()))
        st.caption("Each site speeds up while it keeps answering and slows down when it pushes back; the pace it settles at is kept for the next run.")
        st.dataframe(pace, hide_index=True, width="stretch", height=260)
    runs = q("SELECT started, finished, command, summary FROM runs ORDER BY id DESC LIMIT 10")
    st.subheader("Recent runs")
    st.dataframe(runs, hide_index=True, width="stretch")
    errs = q("""SELECT e.at, e.ods_code, e.stage, e.level, e.message FROM run_events e
                WHERE e.level != 'info' ORDER BY e.id DESC LIMIT 200""")
    with st.expander(f"Warnings and errors from recent runs ({len(errs)})"):
        st.dataframe(errs, hide_index=True, width="stretch")


def export():
    st.title("Export")
    if empty_state():
        return
    st.caption("One row per organisation with its top themes, rising themes, signals and key excerpts over the last 12 months. "
               "Column names import into HubSpot as company properties; match on ODS code or company name.")
    df = pd.DataFrame(crm_rows(ENGINE, TAX))
    st.download_button("Download CSV", df.to_csv(index=False).encode("utf-8-sig"),
                       file_name=f"crm-organisations-{date.today().isoformat()}.csv", mime="text/csv")
    st.dataframe(df, hide_index=True, width="stretch", height=600)


@st.cache_data(ttl=300)
def peer_figures(org_type: str) -> pd.DataFrame:
    """The latest value of every published measure for every active organisation of one type."""
    return q("""SELECT m.dataset, m.measure, m.ods_code, m.value FROM metrics m JOIN organisations o ON o.ods_code = m.ods_code
                WHERE o.org_type = :t AND o.status = 'active' AND m.period = (
                    SELECT MAX(x.period) FROM metrics x WHERE x.dataset = m.dataset AND x.measure = m.measure AND x.ods_code = m.ods_code)""",
             t=org_type)


def _num(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 100 or float(v).is_integer() else f"{v:,.2f}"


def published_figures(ods_code: str, org_type: str) -> None:
    """Figures NHS England publishes for this organisation, set against others of its type."""
    m = q("""SELECT dataset, measure, label, period, value FROM metrics WHERE ods_code = :c ORDER BY period""", c=ods_code)
    if m.empty:
        return
    kind = settings.org_type_label(org_type).lower() + "s"
    st.subheader("Published figures")
    st.caption(f"From national datasets (config/national.yaml), against the middle value for {kind}. Position runs from the lowest "
               f"of the {kind} (0) to the highest (100); whether high is good depends on the measure. "
               "Counts are not adjusted for population, so larger organisations sit higher.")
    m["period"] = pd.to_datetime(m.period)
    latest = m.sort_values("period").groupby(["dataset", "measure"]).tail(1)
    peers = peer_figures(org_type)
    rows = []
    for r in latest.itertuples():
        others = peers[(peers.dataset == r.dataset) & (peers.measure == r.measure)].value
        if len(others) >= 5:
            mid, pos = float(others.median()), 100 * float((others <= r.value).mean())
            gap = "About the same" if mid == 0 or abs(r.value - mid) <= 0.05 * abs(mid) else ("Above" if r.value > mid else "Below")
        else:
            mid, pos, gap = None, None, "Too few to compare"
        rows.append({"Measure": r.label, "Month": r.period.strftime("%b %Y"), "This organisation": _num(r.value),
                     "Middle value": _num(mid) if mid is not None else "", "Against the middle": [gap], "Position": pos,
                     "Compared with": len(others), "Dataset": r.dataset})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=min(520, 38 * (len(rows) + 1) + 4), column_config={
        "Measure": st.column_config.TextColumn(width="large"),
        "Position": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d"),
        "Against the middle": st.column_config.MultiselectColumn(options=["Above", "Below", "About the same", "Too few to compare"],
                                                                color=["orange", "blue", "gray", "gray"])})
    m["panel"] = m.label.str.slice(0, 70)
    if m.groupby("panel").period.nunique().max() > 1:
        with st.expander("Trends over time"):
            st.caption("Each panel has its own scale; hover for values. Small numbers are suppressed by the publisher and show as gaps.")
            st.altair_chart(
                alt.Chart(m).mark_line(color=BLUE, point=alt.OverlayMarkDef(size=30, color=BLUE)).encode(
                    x=alt.X("period:T", title=None, axis=alt.Axis(format="%b %y", labelAngle=0, tickCount=4)),
                    y=alt.Y("value:Q", title=None, scale=alt.Scale(zero=True)),
                    tooltip=[alt.Tooltip("label", title="Measure"), alt.Tooltip("period:T", title="Month ending", format="%d %b %Y"),
                             alt.Tooltip("value", format=",.0f", title="Value")],
                ).properties(width=220, height=110).facet(
                    facet=alt.Facet("panel:N", title=None, header=alt.Header(labelFontSize=11, labelAnchor="start", labelLimit=230)),
                    columns=3,
                ).resolve_scale(y="independent"),
            )


# ------------------------------------------------------------------------------------ manage --
LISTING_COLUMNS = ["url", "type", "follow", "include", "exclude", "depth", "link_only", "render", "disabled"]
RUN_PID = settings.DATA_DIR / "dashboard-run.pid"


def _changed():
    """Config was edited: load it into the database and drop cached queries."""
    with session() as s:
        registry.sync_registry(s)
    st.cache_data.clear()


def _run_in_progress() -> int | None:
    import os

    try:
        pid = int(RUN_PID.read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def _start_run(args: list[str], command: str = "run") -> None:
    import subprocess
    import sys

    settings.ensure_dirs()
    log = settings.LOG_DIR / f"dashboard-run-{pd.Timestamp.now():%Y%m%d-%H%M%S}.log"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, "-m", "paperscraper.cli", command, *args], stdout=out, stderr=subprocess.STDOUT,
                                cwd=settings.ROOT, start_new_session=True)
    RUN_PID.write_text(str(proc.pid))


def failure_log():
    st.caption("Everything that needs a person: listing pages that stopped working and documents that would not download.")
    src = q("""SELECT o.ods_code AS ODS, o.name AS Organisation, s.status AS Problem, s.failures AS "Failed runs",
                      s.last_error AS Detail, s.last_ok AS "Last worked", s.url AS Listing
               FROM sources s JOIN organisations o ON o.ods_code = s.ods_code
               WHERE s.enabled AND o.status = 'active' AND s.status IN ('error', 'empty', 'blocked')
               ORDER BY s.failures DESC, o.name""")
    st.markdown(f"**Listing pages not working ({len(src)})**")
    if src.empty:
        st.success("Every listing page was read on its last run.")
    else:
        st.dataframe(src, hide_index=True, width="stretch", column_config={"Listing": st.column_config.LinkColumn(display_text="Open")})
        st.caption("Fix one under **Edit organisation**. A run also looks for a replacement by itself once a listing "
                   f"has failed {settings.HEAL_AFTER} runs in a row. Blocked sites need the manual inbox.")
    docs = q("""SELECT d.id, o.name AS Organisation, d.status AS Problem, d.error AS Detail, d.title AS Document, d.url AS Link
                FROM documents d JOIN organisations o ON o.ods_code = d.ods_code
                WHERE d.status IN ('failed', 'blocked') ORDER BY o.name, d.id DESC""")
    st.markdown(f"**Documents not collected ({len(docs)})**")
    if docs.empty:
        st.success("No failed downloads.")
        return
    st.dataframe(docs.drop(columns="id"), hide_index=True, width="stretch",
                 column_config={"Link": st.column_config.LinkColumn(display_text="Open")})
    a, b, _ = st.columns([1, 1, 3])
    if a.button("Retry all on next run"):
        with ENGINE.begin() as c:
            c.execute(text("UPDATE documents SET status = 'discovered', error = NULL WHERE status IN ('failed', 'blocked')"))
        st.cache_data.clear()
        st.rerun()
    if b.button("Clear the log", help="Stop trying these documents. They stay recorded as skipped."):
        with ENGINE.begin() as c:
            c.execute(text("UPDATE documents SET status = 'skipped', error = 'dismissed: ' || COALESCE(error, '') WHERE status IN ('failed', 'blocked')"))
        st.cache_data.clear()
        st.rerun()


def _listing_rows(listings: list[dict]) -> pd.DataFrame:
    rows = [{c: l.get(c) for c in LISTING_COLUMNS} for l in listings] or [dict.fromkeys(LISTING_COLUMNS)]
    df = pd.DataFrame(rows, columns=LISTING_COLUMNS)
    for c in ("link_only", "render", "disabled"):
        df[c] = df[c].fillna(False).astype(bool)
    for c in ("url", "type", "follow", "include", "exclude"):
        df[c] = df[c].astype("string")
    df["depth"] = pd.to_numeric(df["depth"], errors="coerce")
    return df


def _listings_from(df: pd.DataFrame, original: list[dict]) -> list[dict]:
    """Rows of the editor back into sources.yaml form, keeping options the editor does not show."""
    extras = {l["url"]: {k: v for k, v in l.items() if k not in LISTING_COLUMNS} for l in original}
    out = []
    for r in df.to_dict("records"):
        url = (r.get("url") or "").strip() if isinstance(r.get("url"), str) else ""
        if not url:
            continue
        listing = {"url": url} | extras.get(url, {})
        for k in LISTING_COLUMNS[1:]:
            v = r.get(k)
            if v is None or v is False or (isinstance(v, float) and pd.isna(v)) or v is pd.NA or v == "":
                continue
            listing[k] = int(v) if k == "depth" else v
        out.append(listing)
    return out


def edit_organisation():
    rows = registry.load_orgs_csv()
    sources = registry.load_sources_yaml()
    by_name = {f"{r['name']} ({r['ods_code']})" + ("" if r["status"] == "active" else " · closed"): r for r in sorted(rows, key=lambda r: r["name"])}
    row = by_name[st.selectbox("Organisation", list(by_name))]
    code = row["ods_code"]
    entry = sources.get(code, {})
    types = sorted({r["org_type"] for r in rows} | set(settings.ORG_TYPE_LABELS))

    a, b = st.columns(2)
    name = a.text_input("Name", row["name"], key=f"name{code}")
    website = b.text_input("Website (home page)", row["website"], key=f"web{code}")
    c, d, e = st.columns(3)
    org_type = c.selectbox("Type", types, index=types.index(row["org_type"]), format_func=settings.org_type_label, key=f"type{code}")
    status = d.selectbox("Status", ["active", "closed"], index=0 if row["status"] == "active" else 1, key=f"status{code}",
                         help="Closed organisations keep their documents but are no longer read.")
    successor = e.text_input("Succeeded by (ODS code)", row["successor_code"], key=f"succ{code}",
                             help="For a merger: the code of the organisation that took over.")

    st.markdown("**Listing pages**")
    st.caption("One row per page that links to documents. Leave *type* empty for board papers, or choose `publications` for a page of "
               "annual reports and strategies. *follow*, *include* and *exclude* are patterns matched against link text and address.")
    edited = st.data_editor(
        _listing_rows(entry.get("listings") or []), num_rows="dynamic", hide_index=True, width="stretch", key=f"listings{code}",
        column_config={
            "url": st.column_config.TextColumn("Page address", width="large", required=True),
            "type": st.column_config.SelectboxColumn("Type", options=[PUBLICATIONS] + [t for t in DOCTYPES.types if t != BOARD]),
            "follow": st.column_config.TextColumn("Follow"), "include": st.column_config.TextColumn("Include"),
            "exclude": st.column_config.TextColumn("Exclude"),
            "depth": st.column_config.NumberColumn("Depth", min_value=0, max_value=4, step=1),
            "link_only": st.column_config.CheckboxColumn("Links without file names"),
            "render": st.column_config.CheckboxColumn("Needs a browser"),
            "disabled": st.column_config.CheckboxColumn("Paused"),
        })
    notes = st.text_area("Notes", entry.get("notes", ""), key=f"notes{code}", height=70)
    verified = st.checkbox("Checked by a person", bool(entry.get("verified")), key=f"ver{code}",
                           help="Protects these listings from being replaced automatically.")
    listings = _listings_from(edited, entry.get("listings") or [])

    a, b, c, d = st.columns(4)
    if a.button("Save", type="primary", key=f"save{code}"):
        bad = [f"{l['url']}: {k}" for l in listings for k in ("follow", "include", "exclude") if l.get(k) and not _valid_pattern(l[k])]
        if not name.strip():
            st.error("The organisation needs a name.")
        elif bad:
            st.error("These patterns are not valid: " + "; ".join(bad))
        else:
            registry.save_org({**row, "name": name.strip(), "website": website.strip(), "org_type": org_type, "status": status,
                               "successor_code": successor.strip().upper()}, listings=listings, notes=notes.strip(), verified=verified)
            _changed()
            st.success("Saved. The next run will use it.")
    if b.button("Test listings", key=f"test{code}", help="Reads the pages now and shows what would be collected. Nothing is downloaded."):
        _test_listings(code, listings)
    if c.button("Find automatically", key=f"find{code}", help="Looks for the board papers page starting from the website."):
        from paperscraper.finder import find_listing
        from paperscraper.http import Fetcher

        with st.spinner("Reading the website; this takes a minute or two ..."):
            hits = find_listing(Fetcher(), website.strip()) if website.strip() else []
        if hits:
            st.dataframe(pd.DataFrame(hits, columns=["Page", "Documents found"]), hide_index=True, width="stretch")
            st.caption("Copy the best one into the table above, test it, then save.")
        else:
            st.warning("Nothing found. The site may block automated reading or keep its papers somewhere unusual.")
    if d.button("Collect now", key=f"run{code}", disabled=bool(_run_in_progress()), help="Runs the pipeline for this organisation in the background."):
        _start_run(["--org", code])
        st.success("Started. Progress is under the Run tab.")


def _valid_pattern(p: str) -> bool:
    import re

    try:
        re.compile(p)
        return True
    except re.error:
        return False


def _test_listings(code: str, listings: list[dict]) -> None:
    from paperscraper.discover import discover_source
    from paperscraper.http import Blocked, Fetcher, FetchError
    from paperscraper.models import Source

    fetcher = Fetcher()
    for l in [x for x in listings if not x.get("disabled")]:
        src = Source(ods_code=code, url=l["url"], options={k: v for k, v in l.items() if k != "url"})
        try:
            with st.spinner(f"Reading {l['url']} ..."):
                cands = discover_source(fetcher, src, max_pages=8)
        except (Blocked, FetchError) as e:
            st.error(f"{l['url']}: {e}")
            continue
        if not cands:
            st.warning(f"{l['url']}: no document links found.")
            continue
        df = pd.DataFrame([{"Date": c.meeting_date, "Type": DOCTYPES.label(c.doc_type), "Title": c.title, "Link": c.url} for c in cands])
        cut = settings.SINCE.isoformat()
        st.success(f"{l['url']}: {len(df)} documents found (first 8 pages read). Board papers dated before {cut} are listed but not downloaded.")
        st.dataframe(df.sort_values("Date", ascending=False, na_position="last"), hide_index=True, width="stretch", height=260,
                     column_config={"Link": st.column_config.LinkColumn(display_text="Open")})


def add_organisation():
    st.caption("Any NHS organisation can be added by its ODS code: its name and website are looked up in the NHS directory.")
    a, b = st.columns([1, 2])
    code = a.text_input("ODS code", placeholder="e.g. RV5").strip().upper()
    types = sorted({r["org_type"] for r in registry.load_orgs_csv()} | set(settings.ORG_TYPE_LABELS))
    org_type = b.selectbox("Type", types, format_func=settings.org_type_label)
    if st.button("Look up and add", type="primary", disabled=not code):
        if any(r["ods_code"] == code for r in registry.load_orgs_csv()):
            st.warning("That organisation is already in the list; edit it under Edit organisation.")
            return
        try:
            row = registry.lookup_org(code)
        except Exception:
            st.error("That code was not found in the NHS directory.")
            return
        registry.save_org(row | {"org_type": org_type, "icb_name": ""}, listings=[], notes="Added from the dashboard; add a listing page.")
        _changed()
        st.success(f"Added {row['name']}. Open it under Edit organisation and use **Find automatically** to locate its board papers.")
    st.divider()
    st.caption("Mergers and closures: this checks every organisation against the NHS directory, marks closed ones, "
               "adds successors and passes listings on to them.")
    if st.button("Check for mergers and closures"):
        with st.spinner("Checking the NHS directory ..."):
            changes = registry.refresh_registry()
        if changes:
            _changed()
            st.write("\n".join(f"- {c}" for c in changes))
        else:
            st.success("No changes: the list matches the NHS directory.")
    problems = registry.check_config()
    with st.expander(f"Config check ({len(problems)} thing(s) to look at)"):
        st.write("\n".join(f"- {p}" for p in problems) or "Nothing to fix.")


def run_tab():
    pid = _run_in_progress()
    a, b, _ = st.columns([1, 1, 3])
    if a.button("Collect everything now", type="primary", disabled=bool(pid)):
        _start_run([])
        st.rerun()
    if b.button("Refresh"):
        st.cache_data.clear()
    logs = sorted(settings.LOG_DIR.glob("dashboard-run-*.log"))
    if pid:
        st.info("A run is in progress. Refresh to see new lines.")
    if logs:
        st.caption(f"Latest run started from the dashboard: {logs[-1].name}")
        st.code("\n".join(logs[-1].read_text(errors="replace").splitlines()[-40:]) or "(starting)", language=None)
    else:
        st.caption("No run has been started from the dashboard yet. Scheduled and terminal runs appear under Coverage and health.")


def _lines(text: str) -> list[str]:
    """One entry per non-empty line, without repeats."""
    return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))


def edit_themes():
    from paperscraper import themes as T

    raw = T.load_raw()
    all_themes = raw["themes"]
    st.caption("A theme is a list of words and phrases the tool looks for on every page. Saving changes the theme file "
               f"(config/{settings.TAXONOMY_YAML.name}) and keeps a copy of the old one in data/backups/. Papers already collected only "
               "pick up a change once they have been read again.")
    for kind, msg in st.session_state.pop("th_msgs", []):
        getattr(st, kind)(msg)
    if T.pending_marker().exists():
        a, b = st.columns([3, 1], vertical_alignment="center")
        a.warning("The themes have changed since the papers were last read, so the charts still show the old themes.")
        if b.button("Read the papers again now", type="primary", disabled=bool(_run_in_progress()),
                    help="Takes about 10 minutes. Nothing is downloaded. Progress is under the Run tab."):
            T.pending_marker().unlink(missing_ok=True)
            _start_run([], "analyse")
            st.session_state["th_msgs"] = [("success", "Started. Progress is under the Run tab; press Refresh there when it finishes.")]
            st.rerun()

    new, n = "Add a new theme", st.session_state.get("th_n", 0)
    keys = [new, *all_themes]
    cur_key = st.session_state.get("th_cur")
    pick = st.selectbox("Theme", keys, index=keys.index(cur_key) if cur_key in keys else min(1, len(keys) - 1), key=f"th_pick_{n}",
                        format_func=lambda k: k if k == new else all_themes[k].get("label", k))
    st.session_state["th_cur"] = pick
    cur = {} if pick == new else all_themes[pick]
    k = f"{pick}_{n}"

    a, b = st.columns([3, 1])
    label = a.text_input("Name", cur.get("label", ""), key=f"th_label_{k}", placeholder="e.g. Peer support and recovery")
    weight = b.number_input("Weight", 0.0, 50.0, float(cur.get("weight", 1)), 0.5, key=f"th_weight_{k}",
                            help="How much each mention adds to an organisation's score. Most themes use 1 to 3; raise it for rarer, more telling language.")
    why = st.text_input("Why it matters", cur.get("why", ""), key=f"th_why_{k}", help="Shown on the Themes page, to remind readers what the theme is for.")
    c, d = st.columns(2)
    terms = _lines(c.text_area("Words and phrases, one per line", "\n".join(map(str, cur.get("terms") or [])), height=330, key=f"th_terms_{k}",
                               help="Capitals do not matter. Plurals ending in s are found too, and a space also matches a hyphen."))
    acronyms = _lines(d.text_area("Acronyms, one per line", "\n".join(map(str, cur.get("acronyms") or [])), height=130, key=f"th_acr_{k}",
                                  help="Capitals matter here, so DNA does not match 'dna'."))
    either = terms + acronyms
    was = {str(g).lower() for g in cur.get("needs_context") or []}
    guarded = d.multiselect("Only count these when the page has another match", either, default=[t for t in either if t.lower() in was],
                            key=f"th_guard_{k}", help="For words with other meanings, such as ARMS or CPA.")
    money = d.checkbox("Also note £ figures quoted nearby", bool(cur.get("capture_money")), key=f"th_money_{k}")
    with st.expander("Advanced: extra weight for single terms, and patterns"):
        st.caption("A multiplier of 2 makes one term count double within this theme. Patterns are regular expressions, "
                   "for wording that a plain phrase cannot describe.")
        e, f = st.columns(2)
        boost = e.data_editor(pd.DataFrame([{"Term": t, "Multiplier": float(m)} for t, m in (cur.get("boost") or {}).items()],
                                           columns=["Term", "Multiplier"]).astype({"Term": "string", "Multiplier": "float"}),
                              num_rows="dynamic", hide_index=True, width="stretch", key=f"th_boost_{k}")
        patterns = f.data_editor(pd.DataFrame([{"Name": name, "Pattern": pat} for name, pat in (cur.get("patterns") or {}).items()],
                                              columns=["Name", "Pattern"]).astype("string"),
                                 num_rows="dynamic", hide_index=True, width="stretch", key=f"th_pat_{k}")

    data = dict(cur) | {
        "label": label.strip(), "weight": weight, "why": why.strip(), "capture_money": money, "terms": terms, "acronyms": acronyms,
        "needs_context": guarded,
        "boost": {str(r["Term"]).strip(): float(r["Multiplier"]) for r in boost.to_dict("records")
                  if isinstance(r["Term"], str) and r["Term"].strip() and pd.notna(r["Multiplier"])},
        "patterns": {str(r["Name"]).strip(): str(r["Pattern"]) for r in patterns.to_dict("records")
                     if isinstance(r["Name"], str) and r["Name"].strip() and isinstance(r["Pattern"], str) and r["Pattern"].strip()}}

    a, b, _ = st.columns([1, 2, 3])
    if a.button("Save theme", type="primary", key=f"th_save_{k}"):
        bad = [name for name, pat in data["patterns"].items() if not _valid_pattern(pat)]
        if not data["label"]:
            st.error("Give the theme a name.")
        elif not (terms or acronyms or data["patterns"]):
            st.error("Add at least one word, phrase or acronym.")
        elif bad:
            st.error("These patterns are not valid: " + ", ".join(bad))
        else:
            key = T.slug(data["label"], all_themes) if pick == new else pick
            try:
                T.save_theme(key, data)
            except Exception as err:
                st.error(f"Not saved: {err}")
            else:
                st.cache_data.clear()
                st.session_state.update(th_cur=key, th_n=n + 1, th_msgs=[("success", f"Saved '{data['label']}'.")])
                st.rerun()
    if b.button("Check how often these appear", key=f"th_check_{k}",
                help="Counts pages already collected that contain each word or phrase. Approximate: capitals are ignored here."):
        rows = []
        for t in either:
            try:
                found = int(q("SELECT COUNT(*) AS n FROM pages_fts WHERE pages_fts MATCH :t", t='"' + t.replace('"', " ") + '"').n[0])
            except Exception:
                found = None
            rows.append({"Word or phrase": t, "Pages found": found})
        if rows:
            df = pd.DataFrame(rows).sort_values("Pages found", ascending=False, na_position="last")
            st.dataframe(df, hide_index=True, width="stretch", height=min(420, 38 * (len(df) + 1) + 4),
                         column_config={"Pages found": st.column_config.ProgressColumn(min_value=0, max_value=max(int(df["Pages found"].max() or 1), 1), format="%d")})
            st.caption("A term found on thousands of pages is probably too general; one found on none may be worded differently in the papers.")

    if pick != new:
        with st.expander("Remove this theme"):
            used = T.references(raw, pick)
            if used:
                st.warning("This theme cannot be removed yet because it is used by " + ", ".join(used) + ". Those rules are in the "
                           f"`signals:` part of config/{settings.TAXONOMY_YAML.name} and need changing first. To stop a theme counting without "
                           "removing it, set its weight to 0.")
            else:
                sure = st.checkbox(f"Yes, remove '{cur.get('label', pick)}'", key=f"th_sure_{k}")
                if st.button("Remove theme", disabled=not sure, key=f"th_del_{k}"):
                    T.remove_theme(pick)
                    st.cache_data.clear()
                    st.session_state.update(th_cur=None, th_n=n + 1, th_msgs=[("success", "Removed. A copy of the old file is in data/backups/.")])
                    st.rerun()


def manage():
    st.title("Manage")
    tabs = st.tabs(["Failure log", "Themes", "Edit organisation", "Add organisation and mergers", "Run"])
    with tabs[0]:
        failure_log()
    with tabs[1]:
        edit_themes()
    with tabs[2]:
        edit_organisation()
    with tabs[3]:
        add_organisation()
    with tabs[4]:
        run_tab()


ORG_PAGE = st.Page(organisation, title="Organisations", url_path="organisation")
page = st.navigation({
    "Act": [
        st.Page(this_week, title="This week", url_path="this-week", default=True),
        st.Page(signals, title="Signals", url_path="signals"),
        st.Page(export, title="Export", url_path="export"),
    ],
    "Explore": [
        ORG_PAGE,
        st.Page(themes, title="Themes", url_path="themes"),
        st.Page(search, title="Search", url_path="search"),
    ],
    "Upkeep": [
        st.Page(coverage, title="Coverage and health", url_path="coverage"),
        st.Page(manage, title="Manage", url_path="manage"),
    ],
})
sidebar_filters()
page.run()
