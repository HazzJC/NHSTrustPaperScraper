"""The on-disk corpus: one folder per document, laid out so a person or an LLM can pick it up cold."""

from __future__ import annotations

import csv
import json
import re
import shutil
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from . import settings
from .analyse import Taxonomy, score
from .doctypes import load_doctypes
from .extract import Extracted
from .models import Document, Mention, Organisation, Page, Signal

CORPUS_README = """\
# Board paper corpus

Public board papers from NHS mental health trusts and integrated care boards (ICBs) in England,
collected by PaperScraper. Everything here is generated; do not edit by hand.

## Layout

```
<ODS code>-<organisation>/
  README.md                     organisation profile: themes, signals, index of papers
  <meeting date>-<title>-d<id>/
    source.pdf | source.docx    the paper exactly as published
    document.md                 full text; `<!-- page N -->` marks each page of the source
    metadata.json               organisation, meeting date, source URL, hash, themes found
    mentions.md                 excerpts that matched a theme, grouped by theme, with page numbers
```

`undated-...` folders are papers whose meeting date could not be worked out. Folders for documents
other than board papers carry their type after the date (`2026-03-31-annual-report-...`); for those
the date is the end of the year the document covers, not a meeting.

## Reading a paper

- Page numbers everywhere refer to pages of `source.pdf`, so any claim can be checked at source.
- `## headings` inside `document.md` come from the PDF's bookmarks and usually mark agenda items.
- `metadata.json > themes` lists each theme with a score, the number of mentions and the pages.
  Themes and their terms are defined in `config/taxonomy.yaml` in the project.
- Scores are keyword counts with weights. They show where to look; they are not a judgement.
- `pages_without_text` counts scanned pages that have no text layer and were not read.

## Giving papers to Claude

Start with `mentions.md` to see why a paper was flagged, then attach `document.md` (or only the
pages listed in `metadata.json`) for the full context. Useful prompts:

- "Using only the attached board paper, summarise what the trust says about out of area
  placements: scale, cost, causes, and what it plans to do. Cite page numbers."
- "List every risk, incident theme or regulator concern in this paper that relates to people
  with psychosis disengaging from community services. Quote the text and give the page."
- "Compare the attached papers from <first date> and <last date>. What has changed in how the
  board talks about neighbourhood teams and digital tools for community mental health?"
- "From this paper, who are the named executives responsible for digital, community mental
  health and transformation, and what have they committed to and by when?"

`papers pack --org <ODS code> --theme <theme> --since <date>` builds a ready-made bundle of the
relevant pages across several papers.

## Licence

Copyright in each paper stays with the publishing organisation. This corpus is for internal
analysis: link to the source and quote short extracts; do not republish the papers.
"""


def slug(text: str, n: int = 50) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].strip("-") or "paper"


def doc_folder_name(doc: Document) -> str:
    stamp = doc.meeting_date.isoformat() if doc.meeting_date else "undated"
    kind = "" if (doc.doc_type or "board") == "board" else f"{doc.doc_type.replace('_', '-')}-"
    return f"{stamp}-{kind}{slug(doc.title)}-d{doc.id}"


def doc_dir(doc: Document) -> Path:
    return settings.CORPUS_DIR / doc.path


def write_corpus_readme() -> None:
    settings.CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    (settings.CORPUS_DIR / "README.md").write_text(CORPUS_README)


def write_document(doc: Document, org: Organisation, ex: Extracted) -> None:
    folder = doc_dir(doc)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# {doc.title}",
        "",
        f"- Organisation: {org.name} ({org.ods_code})",
        f"- Meeting date: {doc.meeting_date.isoformat() if doc.meeting_date else 'unknown'}",
        f"- Type: {load_doctypes().label(doc.doc_type)} ({doc.kind})",
        f"- Source: {doc.url}",
        f"- Pages: {len(ex.pages)}",
        "",
        "---",
    ]
    for i, text in enumerate(ex.pages, start=1):
        lines += ["", f"<!-- page {i} -->"]
        if i in ex.sections:
            lines += ["", f"## {ex.sections[i]}"]
        lines += ["", text or "_(no text on this page)_"]
    (folder / "document.md").write_text("\n".join(lines) + "\n")
    write_metadata(doc, org, ex.sections, {})


def write_metadata(doc: Document, org: Organisation, sections: dict[int, str] | None, themes: dict) -> None:
    path = doc_dir(doc) / "metadata.json"
    if sections is None and path.exists():
        sections_out = json.loads(path.read_text()).get("sections", [])
    else:
        sections_out = [{"page": p, "title": t} for p, t in sorted((sections or {}).items())]
    meta = {
        "document_id": doc.id,
        "organisation": {"ods_code": org.ods_code, "name": org.name, "type": org.org_type, "icb": org.icb_name},
        "title": doc.title,
        "kind": doc.kind,
        "doc_type": doc.doc_type or "board",
        "meeting_date": doc.meeting_date.isoformat() if doc.meeting_date else None,
        "meeting_date_from": doc.date_source,
        "source_url": doc.url,
        "listing_url": doc.listing_url,
        "sha256": doc.sha256,
        "bytes": doc.bytes,
        "version": doc.version,
        "fetched_at": doc.fetched_at.isoformat(timespec="seconds") if doc.fetched_at else None,
        "page_count": doc.page_count,
        "pages_without_text": doc.ocr_pages,
        "files": {"source": f"source.{doc.file_ext}", "text": "document.md", "mentions": "mentions.md"},
        "themes": themes,
        "sections": sections_out,
    }
    path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")


def theme_summary(mentions: list[Mention]) -> dict:
    out: dict[str, dict] = {}
    for m in mentions:
        t = out.setdefault(m.theme, {"score": 0.0, "mentions": 0, "pages": set(), "terms": defaultdict(int)})
        t["score"] += score(m.count, m.weight)
        t["mentions"] += m.count
        t["pages"].add(m.page_no)
        t["terms"][m.term] += m.count
    return {
        k: {
            "score": round(v["score"], 1),
            "mentions": v["mentions"],
            "pages": sorted(v["pages"]),
            "terms": dict(sorted(v["terms"].items(), key=lambda kv: -kv[1])),
        }
        for k, v in sorted(out.items(), key=lambda kv: -kv[1]["score"])
    }


def write_mentions(doc: Document, org: Organisation, mentions: list[Mention], tax: Taxonomy) -> dict:
    themes = theme_summary(mentions)
    lines = [
        f"# Theme mentions: {doc.title}",
        "",
        f"{org.name} · meeting {doc.meeting_date.isoformat() if doc.meeting_date else 'date unknown'} · "
        f"[source]({doc.url})",
        "",
        "Excerpts that matched a theme keyword. Page numbers refer to the source file.",
    ]
    if not themes:
        lines += ["", "_No theme keywords were found in this paper._"]
    by_theme: dict[str, list[Mention]] = defaultdict(list)
    for m in mentions:
        by_theme[m.theme].append(m)
    for key, summary in themes.items():
        theme = tax.themes.get(key)
        lines += ["", f"## {theme.label if theme else key}", ""]
        if theme and theme.why:
            lines += [f"_{theme.why}_", ""]
        lines += [f"Score {summary['score']} · {summary['mentions']} mentions on {len(summary['pages'])} pages", ""]
        for m in sorted(by_theme[key], key=lambda m: (m.page_no, -m.count)):
            money = f" · figures nearby: {m.money}" if m.money else ""
            lines.append(f"- **p.{m.page_no}** · `{m.term}` ×{m.count}{money}  \n  {m.snippet}")
    (doc_dir(doc) / "mentions.md").write_text("\n".join(lines) + "\n")
    write_metadata(doc, org, None, themes)
    return themes


def write_org_readme(session, org: Organisation, tax: Taxonomy) -> None:
    docs = (
        session.query(Document)
        .filter(Document.ods_code == org.ods_code, Document.path.isnot(None))
        .order_by(Document.meeting_date.desc().nullslast(), Document.id)
        .all()
    )
    if not docs:
        return
    folder = settings.CORPUS_DIR / org.folder
    folder.mkdir(parents=True, exist_ok=True)
    mentions = session.query(Mention).filter_by(ods_code=org.ods_code).all()
    by_doc: dict[int, list[Mention]] = defaultdict(list)
    for m in mentions:
        by_doc[m.document_id].append(m)
    totals = theme_summary(mentions)
    signals = session.query(Signal).filter_by(ods_code=org.ods_code).order_by(Signal.score.desc()).limit(25).all()

    lines = [
        f"# {org.name}",
        "",
        f"- ODS code: {org.ods_code}",
        f"- Type: {'Mental health trust' if org.org_type == 'mh_trust' else 'Integrated care board'}",
    ]
    if org.icb_name:
        lines.append(f"- ICB: {org.icb_name}")
    if org.website:
        lines.append(f"- Website: {org.website}")
    dated = [d.meeting_date for d in docs if d.meeting_date]
    if dated:
        lines.append(f"- Papers held: {len(docs)}, meetings from {min(dated).isoformat()} to {max(dated).isoformat()}")
    lines += ["", f"_Generated {datetime.now():%Y-%m-%d %H:%M}. See `../README.md` for how to read this corpus._"]

    lines += ["", "## Themes across all papers", "", "| Theme | Score | Mentions | Most used terms |", "|---|---|---|---|"]
    for key, s in totals.items():
        label = tax.themes[key].label if key in tax.themes else key
        terms = ", ".join(list(s["terms"])[:5])
        lines.append(f"| {label} | {s['score']} | {s['mentions']} | {terms} |")

    if signals:
        lines += ["", "## Signals", ""]
        for s in signals:
            when = s.meeting_date.isoformat() if s.meeting_date else "undated"
            lines.append(f"- **{s.title}** ({when}) {s.detail}")

    lines += ["", "## Papers", "", "| Meeting | Type | Paper | Pages | Top themes |", "|---|---|---|---|---|"]
    for d in docs:
        top = list(theme_summary(by_doc.get(d.id, [])).items())[:3]
        top_txt = ", ".join(f"{tax.themes[k].label if k in tax.themes else k} ({v['score']})" for k, v in top)
        name = Path(d.path).name
        title = d.title.replace("|", "/")
        lines.append(
            f"| {d.meeting_date.isoformat() if d.meeting_date else 'undated'} | {d.kind if (d.doc_type or 'board') == 'board' else load_doctypes().label(d.doc_type)} | "
            f"[{title}]({name}/mentions.md) | {d.page_count or ''} | {top_txt} |"
        )
    (folder / "README.md").write_text("\n".join(lines) + "\n")


def build_pack(session, tax: Taxonomy, org_code: str | None, theme: str | None, since: date | None,
               max_pages: int = 150) -> Path:
    """Bundle the full text of every matching page into one folder to hand to an LLM."""
    q = session.query(Mention, Document).join(Document, Mention.document_id == Document.id)
    if org_code:
        q = q.filter(Mention.ods_code == org_code)
    if theme:
        q = q.filter(Mention.theme == theme)
    if since:
        q = q.filter(Mention.meeting_date >= since)
    page_score: dict[tuple[int, int], float] = defaultdict(float)
    page_terms: dict[tuple[int, int], set[str]] = defaultdict(set)
    docs: dict[int, Document] = {}
    for m, d in q:
        key = (d.id, m.page_no)
        page_score[key] += score(m.count, m.weight)
        page_terms[key].add(m.term)
        docs[d.id] = d
    if not page_score:
        raise ValueError("nothing matched those filters")
    chosen = sorted(page_score, key=lambda k: -page_score[k])[:max_pages]
    orgs = {o.ods_code: o for o in session.query(Organisation)}

    label = "-".join(filter(None, [org_code or "all", theme or "all-themes", since.isoformat() if since else None]))
    out = settings.PACKS_DIR / f"{datetime.now():%Y%m%d-%H%M}-{slug(label, 80)}"
    out.mkdir(parents=True, exist_ok=True)

    by_doc: dict[int, list[int]] = defaultdict(list)
    for doc_id, page_no in chosen:
        by_doc[doc_id].append(page_no)
    ordered = sorted(by_doc, key=lambda i: (docs[i].ods_code, docs[i].meeting_date or date.min))
    body = ["# Excerpts", ""]
    rows = []
    for doc_id in ordered:
        d = docs[doc_id]
        org = orgs[d.ods_code]
        when = d.meeting_date.isoformat() if d.meeting_date else "undated"
        body += [f"## {org.name} · {when} · {d.title}", "", f"Source: {d.url}", ""]
        for page_no in sorted(by_doc[doc_id]):
            page = session.query(Page).filter_by(document_id=doc_id, page_no=page_no).one()
            terms = ", ".join(sorted(page_terms[(doc_id, page_no)]))
            body += [f"### Page {page_no}" + (f" · {page.section}" if page.section else ""), "", f"_Matched: {terms}_", "", page.text, ""]
            rows.append([org.ods_code, org.name, when, d.title, page_no, round(page_score[(doc_id, page_no)], 1), terms, d.url])
    (out / "excerpts.md").write_text("\n".join(body) + "\n")
    with (out / "index.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ods_code", "organisation", "meeting_date", "paper", "page", "score", "matched_terms", "source_url"])
        w.writerows(rows)
    theme_label = tax.themes[theme].label if theme in tax.themes else "all themes"
    (out / "README.md").write_text(
        f"# Briefing pack: {theme_label}\n\n"
        f"- Organisation: {orgs[org_code].name if org_code in orgs else 'all organisations'}\n"
        f"- Meetings since: {since.isoformat() if since else 'any date'}\n"
        f"- Built: {datetime.now():%Y-%m-%d %H:%M}\n"
        f"- Contents: {len(chosen)} pages from {len(ordered)} board papers"
        + (f" (the {max_pages} highest-scoring pages; more matched)\n" if len(page_score) > max_pages else "\n")
        + "\n`excerpts.md` holds the full text of every page of NHS board papers that matched the theme's\n"
        "keywords, grouped by organisation and meeting. Page numbers refer to the published PDF at the\n"
        "source URL. `index.csv` lists the same pages with scores.\n\n"
        "## Suggested prompt\n\n"
        "> The attached excerpts are pages from NHS board papers. Using only this material, identify\n"
        "> (1) the problems these organisations describe, with scale and cost where given, (2) what they\n"
        "> say they will do and by when, (3) differences between organisations, and (4) openings for a\n"
        "> digital remote-monitoring service for people with psychosis. Cite organisation, meeting date\n"
        "> and page for every point, and say where the excerpts are too thin to support a conclusion.\n"
    )
    return out


def file_source(staged: Path, doc: Document) -> None:
    """Move a downloaded file from staging into its corpus folder."""
    folder = doc_dir(doc)
    folder.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged), folder / f"source.{doc.file_ext}")
