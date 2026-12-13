# PaperScraper guide

PaperScraper collects the public board papers of NHS mental health trusts and integrated care boards,
looks through every page for the topics you choose to follow, and shows who is talking about what in
a dashboard in your web browser. It runs entirely on one Mac.

This guide is for someone using or looking after the tool. The [README](README.md) is the technical
reference for the commands and settings.

| If you want to | Go to |
|---|---|
| Install it on a Mac | [1. Setting it up](#1-setting-it-up) |
| Use it week to week | [2. Using it](#2-using-it) |
| Understand what it does and what leaves your Mac | [3. How it works](#3-how-it-works-locally-and-offline) |
| Add, change or remove a theme | [4. Themes](#4-themes) |
| Change anything else | [5. Other things you can change](#5-other-things-you-can-change) |
| Know what it can get wrong | [6. Where it might miss things](#6-where-it-might-miss-things) |
| Fix a problem | [7. If something goes wrong](#7-if-something-goes-wrong) |
| Change the code | [8. For whoever maintains the code](#8-for-whoever-maintains-the-code) |

## 1. Setting it up

You need a Mac, an internet connection for the set-up, and about 8 GB of free disk space (1 GB for
the software, the rest for the papers it collects). You do not need an administrator password.

1. Put the `PaperScraper` folder somewhere permanent, such as your Documents folder. Do not move it
   afterwards; if you do, run step 2 again.
2. Open the folder and double-click **Set up PaperScraper.command**. A black-and-white Terminal
   window opens and works through four steps. It takes a few minutes. Wait for `ALL DONE`.
3. Double-click **Start PaperScraper.command**. Your web browser opens the dashboard.
4. The first time, the dashboard is empty. Go to **Manage**, open the **Run** tab and press
   **Collect everything now**. The first collection takes roughly 15 minutes. Press **Refresh** to
   watch progress.

**If macOS refuses to open the file** ("cannot be opened because it is from an unidentified
developer", or "Apple could not verify"): this happens when the folder arrived by download, email or
AirDrop. Right-click the file, choose **Open**, then **Open** again. On newer versions of macOS, go
to System Settings, Privacy & Security, scroll down and press **Open Anyway**. You only do this once
for each of the two files.

**What the set-up installs.** Everything goes into the PaperScraper folder or your own user account:

| What | Why | Where it comes from |
|---|---|---|
| `uv` | Installs and runs the right version of Python | astral.sh, its publisher |
| Python and about 80 libraries | The tool itself is written in Python | The public Python package index |
| A copy of the Chromium browser | A few NHS sites only show their papers to a real browser | Microsoft's Playwright project |

**Moving to another Mac.** Copy the whole folder except the hidden `.venv` folder, then run the set-up
file on the new Mac. Copying the `data` folder brings the collected papers and history with you (it
is several gigabytes). Leaving `data` behind gives a clean start: the new Mac collects the last three
months again, but the history of older papers and of how rankings moved is lost.

## 2. Using it

**Starting and stopping.** Double-click **Start PaperScraper.command**. Keep the Terminal window
that appears open while you work; closing it stops the tool. Nothing is lost when it stops.

**Collecting new papers.** PaperScraper only collects when asked. Once a week, go to **Manage**,
**Run**, and press **Collect everything now**. It only downloads what is new, so a weekly run takes a
few minutes. A technical colleague can instead switch on the automatic Monday collection described
in the README under "Weekly schedule".

**The pages.**

| Group | Page | What it is for |
|---|---|---|
| Act | This week | What is new, and a ranked list of who to look at first |
| Act | Signals | Every flag the rules have raised, such as a product you follow being named in a paper |
| Act | Export | One row per organisation, as a spreadsheet for the CRM |
| Explore | Organisations | A one-page briefing on one organisation |
| Explore | Themes | One theme across everyone, all themes as a grid, or a map of England |
| Explore | Search | Search every page of every paper for any words |
| Upkeep | Coverage and health | Which organisations are being collected properly |
| Upkeep | Manage | Fix failures, edit themes and organisations, start a collection |

Ticking a row in a table, or clicking a cell, bar or map area in a chart, opens that organisation.
The three filters in the left-hand panel (organisation type, period, documents counted) apply to
every page.

**Reading the numbers.** A *score* counts how often a theme's words appear, with rarer and more
telling words counting for more. It measures how much a board talks about something. It does not say
whether the board is for or against it, or whether it will buy anything. Always open the page behind
an excerpt before acting on it.

## 3. How it works, locally and offline

Each collection does five things, in order, for every organisation:

1. **Find.** Read the organisation's board papers web page and list the documents linked from it.
2. **Download.** Fetch documents not seen before. Board papers older than three months are skipped.
3. **Read.** Turn each PDF or Word file into text, page by page. Scanned pages are read with the
   Mac's built-in text recognition.
4. **Tag.** Look on every page for each theme's words and phrases, and record each match with the
   surrounding sentence and page number.
5. **Summarise.** Work out scores, signals and the priority ranking, and load the latest national
   figures published by NHS England.

**Everything is stored in the `data` folder** inside the PaperScraper folder:

| Folder | Contents |
|---|---|
| `data/corpus` | The original documents and their text, one folder per organisation and meeting |
| `data/paperscraper.db` | The database behind the dashboard |
| `data/national` | National datasets downloaded from NHS England |
| `data/digests` | The weekly written summaries |
| `data/exports` | CRM spreadsheets |
| `data/backups` | Copies of settings files taken before each change |
| `data/inbox` | Where you put papers saved by hand (see section 7) |

**What needs the internet and what does not.**

| Works with no internet | Needs the internet |
|---|---|
| Opening the dashboard and every page on it | Collecting new papers |
| Search, charts, the map, exports | Downloading national figures |
| Editing themes and reading the papers again | Looking up a new organisation or checking for mergers |
| Opening a collected document from its folder | "Open" links, which go to the paper on the NHS website |
| | The first set-up |

**What leaves your Mac.** Only ordinary web requests to NHS and national statistics websites, the
same as visiting them in a browser. No paper, search, theme or result is sent anywhere. No AI service
is used: the tagging is done by matching words on your own Mac. The dashboard is only reachable from
the Mac it runs on.

**Sensitivity.** Board papers are public, but they name staff and sometimes patients, and copyright
stays with each organisation. Keep the `data` folder on this Mac, use excerpts and links rather than
passing whole documents on, and do not republish them.

**Backups.** PaperScraper does not back itself up. To protect the history, include the PaperScraper
folder in your normal Mac backup. The settings worth most are the four files in `config`.

## 4. Themes

A theme is a named list of words and phrases, such as "Inpatient flow and cost". Themes drive every
score, chart and ranking, so they are the main way to point the tool at a different question.

### Which file holds the themes

`config/taxonomy.yaml` is the shared example that comes with the tool. If a file called
`config/taxonomy.local.yaml` exists, the tool uses that one instead, and the Themes tab edits it. The
local file is never uploaded to GitHub, so it is the place for your own product names and anything
commercially sensitive. Wherever this guide says `config/taxonomy.yaml`, read "whichever of the two is
in use"; the Themes tab names it. Because the local file exists only on this Mac, make sure it is in
your backup.

To start a private copy, duplicate `config/taxonomy.yaml` and name the copy `taxonomy.local.yaml`.

### Adding or changing a theme

1. Go to **Manage** and open the **Themes** tab.
2. Choose a theme from the list, or choose **Add a new theme** at the top of the list.
3. Fill in or change the boxes:

| Box | What to put |
|---|---|
| Name | What the theme is called on the charts |
| Weight | How much one mention counts. Most themes use 1 to 3. Use a higher number for rare, telling language |
| Why it matters | A sentence for readers, shown on the Themes page |
| Words and phrases | One per line. Capitals do not matter. Plurals ending in "s" are found automatically, and a space also matches a hyphen, so `out of area` finds "out-of-area" |
| Acronyms | One per line. Capitals do matter, so `DNA` does not match "dna" |
| Only count these when the page has another match | Tick words that have other meanings, such as `ARMS` or `CPA`. They then only count on a page that also has a clearer match |
| Also note £ figures quoted nearby | Records sums of money mentioned next to a match |

4. Press **Check how often these appear**. It counts the pages already collected that contain each
   word. A word found on thousands of pages is too general and will drown the others. A word found on
   none may be worded differently in the papers; use Search to see how boards actually phrase it.
5. Press **Save theme**.
6. A yellow bar appears saying the themes have changed. Press **Read the papers again now**. This
   re-tags everything already collected and takes about 10 minutes; nothing is downloaded. When the Run
   tab shows it has finished, press **Refresh**. Until you do this, the charts show the old themes.

### Removing a theme

Open the theme, open **Remove this theme** at the bottom of the tab, tick the box and press the
button. Then read the papers again as in step 6.

Some themes cannot be removed straight away because a signal rule depends on them; the tab tells you
which. To stop such a theme counting, set its weight to 0 instead.

### Choosing good words

- Prefer phrases to single words: `out of area placement` rather than `placement`.
- Include the variants boards really use: the full phrase, the acronym, and common alternatives.
- Avoid words that appear in every paper (`risk`, `quality`, `patients`).
- After a change, look at the theme's **Strongest excerpts** on the Themes page. If the top excerpts
  are off topic, find the word responsible and remove it or tick it as needing another match.

### Undoing a change

Every save first copies the old theme file to `data/backups/` with the date and time in its name. To
go back, copy the wanted backup over `config/taxonomy.yaml` and read the papers again.

### What the Themes tab does not edit

Signal rules (what counts as "Product fit", "Opportunity window" and so on) and the priority weights
are lower down in the same file, `config/taxonomy.yaml`. They are edited by hand in a text editor;
the comments in the file explain each setting. This is a job for someone comfortable with such files.

## 5. Other things you can change

| To change | Where | Needs a technical person? |
|---|---|---|
| A theme's words | Manage, Themes | No |
| The web page an organisation's papers are read from | Manage, Edit organisation | No |
| Add another NHS organisation | Manage, Add organisation and mergers | No |
| Pick up mergers and closures | Manage, Add organisation and mergers | No |
| Retry or dismiss failed downloads | Manage, Failure log | No |
| Signal rules and priority weights | `config/taxonomy.yaml` | Yes |
| Which kinds of document are recognised | `config/document_types.yaml` | Yes |
| Which national datasets are loaded | `config/national.yaml` | Yes |
| How far back to collect, speed, text recognition | A file called `.env`; see "Settings" in the README | Yes |
| How anything is calculated or displayed | The code; see section 8 | Yes |

The four files in `config` are plain text and hold every decision about *what* to track. The code
decides *how*. Most changes people ask for are changes to those files.

## 6. Where it might miss things

Treat PaperScraper as a way to find passages worth reading. It is not a complete record, for these
reasons.

**Papers it does not have**

- **Sites that refuse automated visits.** Cheshire and Wirral Partnership does. The tool does not
  try to get round this; its papers have to be saved by hand (section 7).
- **Papers published somewhere unexpected.** Boards that meet jointly sometimes publish on another
  organisation's site or a partnership site. When checked in November 2026, 79 of 83 organisations
  had a board paper from the last three months; Mersey Care, South East London and South West London
  showed nothing recent on the pages the tool reads.
- **Pages that move.** NHS websites are reorganised often. A page that stops working shows on
  Coverage and health; the tool tries to find the new one after repeated failures but does not always
  succeed.
- **Only the last three months of board papers** are collected on each run, and only the newest one to three
  of each other kind of document (annual report, strategy and so on).
- **Private board sessions** and papers marked "to follow" are never published, so never collected.
- **Very large files** (over 200 MB) are skipped.

**Text it cannot read**

- **Scanned pages and pictures of tables.** The Mac's text recognition reads most of them, with
  occasional misread words. About 600 pages remain unreadable; the Organisations page shows "Pages
  without text" for each document.
- **Charts and images.** Numbers shown only in a chart are invisible to the tool.

**Meaning it cannot judge**

- **It matches words; it does not understand them.** A board saying "we have no plans for remote
  monitoring" scores the same as one announcing a programme. A topic described in words that are not
  on a theme's list is missed entirely.
- **Acronyms with several meanings** can be miscounted, even with the "needs another match" option.
- **Nobody has measured how accurate the tagging is.** No sample of pages has been checked by hand
  against the tags, so there is no figure for how much is missed or wrongly included.
- **Long papers score higher** simply because they have more pages. The grid on the Themes page shows
  shares to allow for this; the raw scores do not.

**Dates and document types**

- **Meeting dates are worked out** from link wording, web addresses and the first pages. In a check
  against the date printed in the document, about two thirds matched within a week and nine in ten
  within 45 days. Around 100 documents have no date and are left out of trends.
- **Document types are guessed from titles.** A strategy can be filed as a board paper or the
  reverse.

**Signals, ranking and national figures**

- **Signals are rules of thumb.** The thresholds in them are judgement calls, and a signal is a
  prompt to read, never a conclusion.
- **The priority rank is relative.** It compares organisations of the same type with each other, so
  someone is always first even in a quiet month.
- **Everything looks "new" at first.** New and rank-movement markers only mean something from the
  second week of use.
- **National figures lag** by one to three months, small numbers are hidden by the publisher, and
  counts are not adjusted for population, so large organisations sit higher.

**Scope**

- Only mental health trusts and integrated care boards in England are set up. Acute, community and
  ambulance trusts can be added but have not been tested.

## 7. If something goes wrong

| What you see | What to do |
|---|---|
| The dashboard does not open | Double-click **Start PaperScraper.command** again and read the last lines in the Terminal window |
| "PaperScraper has not been set up on this Mac yet" | Double-click **Set up PaperScraper.command** |
| Set-up stops with "SET-UP DID NOT FINISH" | Check the internet connection and run it again; it carries on from where it stopped |
| The dashboard is empty | Manage, Run, **Collect everything now** |
| Charts did not change after editing a theme | Manage, Themes, **Read the papers again now**, then Refresh on the Run tab |
| An organisation shows no recent papers | Coverage and health shows why. If its page moved: Manage, Edit organisation, **Find automatically**, then **Test listings**, then **Save** |
| A site is "Blocked" | Download its papers yourself in a browser, put the files in `data/inbox/` inside a folder named with the organisation's code (shown on its page, for example `RXA`), then ask a technical colleague to run `uv run papers ingest` |
| A page shows a red error box | Press Refresh in the browser. If it returns, copy the text of the box to whoever maintains the code |
| The Mac is running out of space | The `data/backups` and `data/set-aside` folders can be emptied safely |

## 8. For whoever maintains the code

Everything in sections 1 to 7 can be done without reading code. This section is for changing how the
tool behaves.

**Layout**

```
Set up PaperScraper.command   installs uv, Python, the libraries and Chromium
Start PaperScraper.command    runs the dashboard on localhost:8501
config/                       what to track: organisations, listing pages, themes, document types, national datasets
src/paperscraper/             the tool: one module per stage (discover, http, extract, analyse, signals, priority, digest ...)
dashboard/app.py              the dashboard, one function per page
tests/                        pytest; no test touches the network
data/                         everything collected; not in git
```

**Working on it**

```bash
uv sync
```

```bash
uv run pytest
```

```bash
uv run ruff check .
```

```bash
uv run papers --help
```

- The dashboard and the `papers` command share the same code and database, so anything the dashboard
  does can also be run from the terminal.
- Each stage records what it has done in the database, so a run that stops can simply be started
  again.
- `src/paperscraper/themes.py` rewrites only the block of the theme being edited, which is why the
  comments and the signal rules in `config/taxonomy.yaml` survive edits made from the dashboard.
- After changing the theme file by hand, run `uv run papers analyse`.
- After changing how dates, document types or signals are worked out, run `uv run papers tidy` and
  `uv run papers signals`.
- The `data` folder holds names of NHS staff. Keep it out of git and off shared drives.
