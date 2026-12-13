# PaperScraper

Collects public board papers, annual reports, quality accounts and strategies from NHS
organisations in England, mirrors national datasets alongside them, files everything in a
documented corpus, tags passages against a taxonomy of themes, and shows what each organisation is
focusing on and how that changes.

Nothing in the code is specific to one clinical area. What is tracked, which organisations, which
document types and which national figures are all config files (see [Changing what it tracks](#changing-what-it-tracks)).
The shipped configuration covers mental health trusts and ICBs, with example themes for SMI and
psychosis services, relapse and crisis, out of area placements, antipsychotic medicines,
neighbourhood teams and digital therapeutics. That is the default and what the tests run against.
To keep your own themes and product names private, copy `config/taxonomy.yaml` to
`config/taxonomy.local.yaml`: the tool then uses that copy, and git ignores it.

No external LLM is used. Analysis is keyword and rule based; the corpus is laid out so that any
paper, or a bundle of relevant pages, can be handed to Claude later.

New to this, or setting it up on another Mac? Read [GUIDE.md](GUIDE.md): double-click set-up, everyday use,
editing themes, what works offline, and where the tool can miss things.

## Quick start

On a Mac, without a terminal: download or clone this repository, double-click **Set up PaperScraper.command**,
then **Start PaperScraper.command**. [GUIDE.md](GUIDE.md) walks through it.

From a terminal, with [uv](https://docs.astral.sh/uv/) installed:

```bash
git clone https://github.com/HazzJC/NHSTrustPaperScraper.git && cd NHSTrustPaperScraper
uv sync                               # install Python and dependencies
uv run playwright install chromium    # once per machine: the browser used for JavaScript-built pages
uv run papers registry sync           # load config/ into the database
uv run papers run                     # discover, download, extract and analyse
uv run papers national                # latest national datasets
uv run streamlit run dashboard/app.py # open the dashboard
```

## Commands

| Command | What it does |
|---|---|
| `papers run` | Whole pipeline for every active organisation, 24 at a time. `-o RXV -o RT2` limits it to some; `--type icb` to one kind; `--docs board` or `--docs publications` to one kind of document; `--workers 8` changes how many organisations are worked on at once; `--limit 5` caps downloads per organisation; `--no-fetch` only reads listings |
| `papers national` | Downloads the latest release of each dataset in `config/national.yaml` and loads organisation-level figures. `-d oaps` for one |
| `papers digest` | Writes the "what changed" summary for the last 7 days (`--days`) to `data/digests/` and records today's priority ranking |
| `papers tidy` | Re-applies the current document-type and date rules to everything already collected. Run after editing `config/document_types.yaml` |
| `papers ocr` | Re-reads collected documents that have pages with no text, using the Mac's text recognition |
| `papers signals` | Rebuilds every organisation's signals after a rule change |
| `papers status` | Coverage table. `--problems` shows only organisations needing attention |
| `papers ingest` | Files PDFs you saved by hand into `data/inbox/<ODS code>/` |
| `papers analyse` | Re-tags everything already collected. Run after editing `config/taxonomy.yaml` |
| `papers pack --org RXV --theme inpatient_flow --since 2026-01-01` | Builds a folder of the matching pages, with a README and prompt, to give to Claude |
| `papers export` | Writes the per-organisation CSV for CRM import to `data/exports/` |
| `papers themes` | Lists theme keys |
| `papers registry add <ODS code> --type acute_trust` | Adds any organisation: looks up its name and website in the NHS directory and finds its board-papers page |
| `papers registry refresh` | Checks every organisation against the NHS directory: marks closures, records successors, adds merged organisations and passes listings on to them. `--dry-run` to preview |
| `papers registry verify` | Reads every listing page and checks it still returns current documents: publications pages saved as board listings are retyped, dead and duplicate listings removed where a working one remains. `--dry-run` to preview |
| `papers registry check` | Lists mistakes and gaps in the config files |
| `papers registry find` | Looks for the board-papers page of every organisation whose listing is missing or broken, starting from its home page, and saves what it finds as unverified. `--publications` looks for annual reports, quality accounts and strategies instead |
| `papers registry build <seed folder>` | Rebuilds the organisation list from scratch from the NHS directory and a seed list |
| `papers registry sync` | Loads `config/` into the database |

## How it works

1. **Registry.** `config/organisations.csv` lists the organisations (from the NHS Organisation Data
   Service, including which ICBs were abolished and what replaced them). `config/sources.yaml`
   lists each one's board-paper listing pages and is meant to be edited by hand.
2. **Discover.** Each listing page is read for links to PDF and Word files. Linked year pages,
   page-per-meeting pages and paged listings are followed. Meeting dates come from the link text
   and its surroundings first, the file name second, the document's first pages last.
3. **Fetch.** New board papers for meetings in the last three months (`PAPERSCRAPER_MONTHS`) are
   downloaded, newest first. Annual documents have no time limit: the newest edition of each type
   is kept however old it is (`keep` in `config/document_types.yaml`). Organisations are worked on
   in parallel, but each site gets one request at a time at its own pace. Identical files are
   recognised by hash.
4. **Extract.** Text is taken page by page; PDF bookmarks become agenda-item headings. Scanned pages
   are read with the Mac's built-in text recognition (`PAPERSCRAPER_OCR`: `fast`, `accurate` or `off`).
5. **Analyse.** Every page is matched against `config/taxonomy.yaml`; each hit is stored with its
   page number and an excerpt. Rule-based signals are rebuilt from those hits.

Every stage records its state in `data/paperscraper.db`, so an interrupted run carries on where it
stopped and re-running never downloads the same paper twice.

## Where things are

```
config/organisations.csv   organisations in scope
config/sources.yaml        listing pages per organisation (edit here or on the dashboard's Manage page)
config/taxonomy.yaml       themes, terms, weights and signal rules (what is tracked)
config/document_types.yaml kinds of document collected and how many of each
config/national.yaml       national datasets and the measures loaded from them
data/national/<dataset>/   downloaded national files, each with a metadata sidecar
data/corpus/               the papers; start with data/corpus/README.md
data/inbox/<ODS code>/     drop hand-downloaded PDFs here
data/packs/                bundles built by `papers pack`
data/exports/              CRM CSVs
data/paperscraper.db       SQLite database
```

`data/` is not in git: the papers are other organisations' copyright and name their staff.

## Behaviour towards NHS websites

- One request at a time per site. Parallel workers go to different sites; two organisations that
  share a site still take turns.
- The pace adapts per site. Each site starts 3 seconds apart, speeds up towards 1 second while it
  keeps answering, and slows sharply when it pushes back (HTTP 429 or 503, dropped connections),
  honouring `Retry-After`. The pace that was rejected is not tried again, and what each site
  tolerated is remembered for the next run.
- A site's own robots.txt `Crawl-delay` is recorded and shown on the Coverage page but not obeyed:
  the pace is set by how the site actually responds. Set `PAPERSCRAPER_RESPECT_CRAWL_DELAY=1` to make
  it the fastest pace for that site again (capped at 30 seconds).
- Every run ends with a pacing line (requests, share pushed back, sites at their fastest pace), and
  the dashboard's Coverage page lists each site's pace and rejections. A pushed-back share near zero
  with most sites at their fastest pace means `PAPERSCRAPER_MIN_DELAY` could go lower; a rising share
  means it is at the limit.
- A listing page that loads but shows no documents is read once in a headless browser, in case its
  links are built by JavaScript. If that works the listing is marked `render: true`.
- Requests use an ordinary browser user agent with no tool name or contact address. Set
  `PAPERSCRAPER_USER_AGENT` in `.env` to change that.
- Papers are downloaded even where a site's robots.txt disallows the download path.
- Bot challenges and access-denied responses are never worked around. The source is marked
  blocked, shown on the dashboard's coverage page, and left for the manual inbox.

## Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `PAPERSCRAPER_MONTHS` | `3` | Only meetings in the last this-many months are downloaded; older ones are listed but skipped |
| `PAPERSCRAPER_SINCE` | unset | A fixed cut-off date (YYYY-MM-DD) that replaces the rolling window |
| `PAPERSCRAPER_MAX_UNDATED_PER_ORG` | `2` | Papers with no date on the listing downloaded per organisation per run |
| `PAPERSCRAPER_DELAY` | `3` | Starting seconds between requests to one site |
| `PAPERSCRAPER_MIN_DELAY` | `1` | Fastest pace a site is ever taken to |
| `PAPERSCRAPER_RESPECT_CRAWL_DELAY` | `0` | `1` makes a site's own stated crawl delay the fastest pace for that site |
| `PAPERSCRAPER_BACKOFF_MAX` | `120` | Slowest a site is taken to after pushing back |
| `PAPERSCRAPER_MAX_FETCH_PER_ORG` | `40` | Downloads per organisation per run |
| `PAPERSCRAPER_MAX_LISTING_PAGES` | `30` | Listing pages read per source per run |
| `PAPERSCRAPER_SOURCE_BUDGET` | `240` | Seconds allowed for reading one listing and its sub-pages |
| `PAPERSCRAPER_USER_AGENT` | a Safari string | User agent sent with requests |
| `PAPERSCRAPER_WORKERS` | `24` | Organisations read and downloaded at once (threads) |
| `PAPERSCRAPER_ANALYSE_WORKERS` | CPU cores minus 2 | Processes reading and tagging documents |
| `PAPERSCRAPER_HEAL_AFTER` | `2` | Failed runs in a row before a run looks for a listing's new address |
| `PAPERSCRAPER_PAGE_DEADLINE` / `PAPERSCRAPER_FILE_DEADLINE` | `120` / `900` | Seconds allowed for a whole page or file, so a slow site cannot stall a run |
| `PAPERSCRAPER_OCR` | `fast` | Text recognition for scanned pages: `fast` (about 0.1s a page), `accurate` (about 2s) or `off` |
| `PAPERSCRAPER_TAXONOMY` | `config/taxonomy.yaml` | Taxonomy file to use |

## Keeping it working

Most upkeep is on the dashboard's **Manage** page:

Run `uv run papers registry verify` after listings are found automatically, or whenever coverage looks
thin: it reads every listing and fixes or flags the ones that are not doing their job, and records
the date under `checked:` in `config/sources.yaml`.

- **Failure log**: listing pages that stopped working and documents that would not download, with
  buttons to retry or clear them.
- **Edit organisation**: name, website, status and listing pages. *Test listings* reads the pages
  and shows what would be collected before you save; *Find automatically* looks for the board-papers
  page from the home page; *Collect now* runs that organisation.
- **Add organisation and mergers**: add any organisation by ODS code, and check the whole list
  against the NHS directory.
- **Run**: start a full run and watch its log.

What happens without anyone doing anything:

- **A listing page moves.** After two failed runs in a row, the run looks for the new page from the
  organisation's home page, saves it as unverified and reads it straight away.
- **A page starts needing JavaScript.** It is retried in a browser and remembered.
- **A site blocks automated reading.** It is marked blocked and left alone; save its PDFs into
  `data/inbox/<ODS code>/` and run `papers ingest`.

What the weekly schedule also does:

- **Mergers and closures.** `uv run papers registry refresh` (part of the weekly schedule) marks the old organisation closed,
  adds its successor and passes the listings on, unverified, for someone to check. Collected
  documents stay with the organisation that published them.

By hand, in `config/sources.yaml`: if papers sit on sub-pages the tool is not following, add
`follow: <regex>`; if unrelated documents are picked up, add `include:` or `exclude:`. The file's
header lists every option. Set `verified: true` once checked, then `uv run papers registry sync`.

## Meeting dates

A paper's date comes from, in order: a full date in the link's own wording; a month or day named in
the link ("July board pack"); the text around the link; the file name; and the paper's first pages.
Two checks stop the common mistakes. A date more than two weeks ahead is treated as a schedule of
future meetings and ignored. And when a pack or agenda prints a date more than 45 days from one read
off the surrounding page, the printed date wins, because listing pages often show the next meeting
beside older papers. `meeting_date_from` in each paper's `metadata.json` says which was used.

## The weekly summary and the priority list

The dashboard opens on **This week**: new documents, new signals and a ranked list of who to look at
first, with the reasons. `papers digest` writes the same thing to `data/digests/digest-<date>.md`.

The sidebar groups pages by task: **Act** (This week, Signals, Export), **Explore** (Organisations, Themes,
Search) and **Upkeep** (Coverage and health, Manage). The organisation type, period and documents-counted
filters under the page list apply on every page. Ticking a table row, or clicking a heat-map cell, a bar
or an area of the map, opens that organisation's briefing at the theme you clicked. The map of integrated
care boards (Themes, Map view) uses Office for National Statistics boundaries for April 2026, kept in
`config/geo/icb-2026.geojson`; replace that file when boards merge again.

The priority score blends three positions among organisations of the same type, each 0 to 100: what
the board has been discussing (attention), how that is changing (momentum), and the signals raised
(triggers). Window, weights and per-theme multipliers are the `priority:` section of
`config/taxonomy.yaml`. It is a sorting aid: it says where to read first, not who will buy.

Signal rules can use published figures as well as the papers (`rule: metric` in the taxonomy file):
for example, out of area bed days rising while bed flow is on the board's agenda.

## Changing what it tracks

| To track | Edit |
|---|---|
| A different product, condition or policy area | The dashboard's Manage page, **Themes** tab, for themes and their terms; `config/taxonomy.yaml` for the `signals:` rules, then `papers analyse`. Or keep several taxonomy files and point `PAPERSCRAPER_TAXONOMY` at one |
| Other kinds of organisation (acute, community, ambulance trusts) | `papers registry add <ODS code> --type acute_trust`, or the Manage page |
| Another kind of document | Add a type to `config/document_types.yaml` with the wording that identifies it |
| Another national dataset or measure | Add it to `config/national.yaml`; files in NHS England's tidy layout load with no code |

## National datasets

`papers national` finds the newest published release of each dataset, downloads the chosen file to
`data/national/` and, where `load:` is set, reads monthly organisation-level figures into the
database. They appear on each organisation's profile under *Published figures* and in the CRM
export. As shipped: out of area placements by ICB, MHSDS measures by provider and ICB (inpatient
spells, admissions with no prior contact, early intervention caseload and waits, community SMI
contacts), plus mirrored files for SMI physical health checks, QOF, the Oversight Framework and the
CQC community mental health survey.

Loaded as shipped: out of area placements; MHSDS measures; the Oversight Framework segment, score and
selected metrics for trusts (readmissions, length of stay, crisis response, finance); SMI physical
health checks and the QOF mental health register for ICBs. The CQC survey file holds national tables
only, so it is mirrored but has nothing per organisation to load. Figures for an organisation that
has closed are credited to its successor. `papers national --reload` re-reads files already
downloaded after a change to `config/national.yaml`.

## Weekly schedule

```bash
sed "s|/PATH/TO/PaperScraper|$PWD|g; s|/PATH/TO/uv|$(command -v uv)|g" ops/com.paperscraper.weekly.plist > ~/Library/LaunchAgents/com.paperscraper.weekly.plist
launchctl load ~/Library/LaunchAgents/com.paperscraper.weekly.plist
```

Every Monday at 07:00, or when the Mac next wakes, it checks the NHS directory for mergers and
closures, collects new documents, refreshes the national datasets and writes the weekly summary. Output goes to `data/logs/weekly.log`.

## Scores and signals

A theme score is the sum over pages of `min(mentions on the page, 5) × term weight`. It shows where
to look and how attention shifts; it is not a judgement of quality or intent. Signals are rules over
those mentions (the company named directly, remote-monitoring language on a page about SMI, cost
figures beside bed-flow terms, coroner's reports tied to community mental health, sharp rises, new
themes). The rules are the `signals:` section of `config/taxonomy.yaml`. Trend rules count dated
meeting papers only, so an annual report never looks like a surge.

## Tests

```bash
uv run pytest
```

The tests run the whole pipeline against a fake website and a fake NHS directory and need no network.

## History of this repository

This repository first held **NHS Evidence Scraper**, a Flask dashboard and crawler with an experimental
Gemini-based "sales intelligence" layer. PaperScraper is a new codebase written from scratch, not a
continuation of it. Nothing from the earlier code is reused; only its lists of trust and ICB website
addresses were used once, as a starting point for `config/sources.yaml`, and every listing has since been
re-checked or replaced.

| | NHS Evidence Scraper (earlier) | PaperScraper (now) |
|---|---|---|
| Interface | Flask app with a JavaScript front end | Streamlit dashboard and the `papers` command |
| Storage | Files and sidecar JSON | SQLite with full-text search, plus a documented corpus on disk |
| Analysis | Optional Gemini calls, untested | Keyword and rule based, on the machine, covered by tests |
| What it tracks | Fixed in code | Config files, editable from the dashboard |
| Install | `pip` and PowerShell scripts | `uv`, with double-click set-up on a Mac |

The earlier code remains in the git history; its last commit is `a1127f4`.

## Licence and data

The code is licensed under Apache-2.0 (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).

The licence covers the software only. Board papers and other documents remain the copyright of the
organisations that publish them: keep collected documents for internal use, quote short excerpts and
link to the source. National datasets from NHS England and the ICB boundaries in `config/geo/` (Office
for National Statistics) are published under the Open Government Licence v3.0. The `data/` folder is
never committed.
