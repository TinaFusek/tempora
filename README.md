# zakonnik-temporal

A temporal knowledge graph over the versions of the Slovak Labour Code (Zákonník práce, 311/2001 Z. z.).

**Question this project answers:** can a graph that knows *when* each provision was in force answer date-bound legal questions better than a plain RAG that sees all versions at once?

---

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# secrets.json (project root, in .gitignore): {"ANTHROPIC_API_KEY": "...", "NEO4J_PASSWORD": "..."}
.\start.ps1                   # passes the password to Docker, starts Neo4j (localhost only) and the app
pytest -q                     # 4 tests on hand-written sample text, no network or database needed
```

## The pipeline

| Step | Command | Output |
|---|---|---|
| 0 | edit `data/versions.csv` | which versions you work with |
| 1 | `python -m temporal_law.download` | `data/raw/*.pdf` and `*.txt` |
| 2 | `python -m temporal_law.parse` | `data/parsed/{YYYYMMDD}.json` |
| 3 | `python -m temporal_law.diff --show` | report of what changed between versions |
| 4 | `python -m temporal_law.load_neo4j` | the graph |
| 5 | `python -m temporal_law.query ...` | answers to date-bound questions |

---

## Step 0: choose the versions (`data/versions.csv`)

Open the history table at `static.slov-lex.sk/static/SK/ZZ/2001/311/` and pick about 5 versions spanning 2–3 years. Each row needs:

- `effective_from`: the date the version takes effect
- `amendment`: the act that produced it (`baseline` for the first row)
- `announced`: when that act was published. This is optional but needed for the "upcoming" query.

**Why manual:** choosing the versions is part of the experiment design. Include at least one large amendment, and if possible a version that is already published but not yet in effect.

## Step 1: download (`download.py`)

The script fetches each version as a PDF from a predictable URL (`.../pdf/SK/ZZ/2001/311/ZZ_2001_311_{YYYYMMDD}.pdf`) and extracts the text with `pypdf`.

**Concept: verify your input.** Every Slov-Lex PDF states its validity window in the header. `check_header` compares that date with the one you requested. If they differ, you asked for a date that is not a version boundary.

## Step 2: cut into provisions (`parse.py`)

The script turns one long text into a list of provisions such as `§62:1` (paragraph 62, subsection 1).

The key decisions are:

- **The ID comes from numbers, not positions.** Amendments insert paragraphs like `§ 62a`. If IDs were "the 140th provision", everything after an insertion would shift and the diff would report hundreds of fake changes.
- **A paragraph heading must be alone on its line.** The regex `^§\s*(\d+[a-z]{0,2})\s*$` does not match a cross-reference like `podľa § 62 ods. 1` that wraps onto a new line.
- **Noise is removed before parsing.** This covers page numbers, the Collection header, and structural headings such as "PRVÁ ČASŤ". Words hyphenated across line breaks are rejoined.
- **Repealed provisions are detected.** Text starting with `zrušený` or `vypustený` counts as not in force.
- **Paragraph titles are a heuristic.** A short line right after `§ N` is treated as the title. Titles are not used in IDs or the diff, so a wrong guess does no damage.

**What to check after the first run:** the script prints the number of paragraphs it found. The Labour Code has a few hundred, including the `a`/`b` variants. If you get 40 or 2000, the PDF text looks different from what the regexes expect. Open the `.txt` file and adjust `PARA_RE` or `NOISE_RES`.

## Step 3: diff (`diff.py`)

The script compares two versions and gives each provision one status: `UNCHANGED`, `CHANGED`, `NEW` or `REPEALED`.

**Concept: normalise before comparing.** Different line breaks, typographic quotes (`„“` vs `"`) and footnote markers (`predpisu5)`) are not legal changes. `normalize()` removes them. The script warns when fewer than 90 % of provisions are unchanged, which usually means a parser problem rather than a revolution in labour law.

## Step 4: temporal model (`timeline.py`, `load_neo4j.py`)

This is the heart of the project.

`build_timeline` walks through the snapshots in date order and keeps one *open* version per provision:

- If the text is unchanged, the version simply continues. A provision that never changed gets **one** version, not five copies.
- If the text changed, the old version is closed (`valid_to = date of the new snapshot`) and a new one is opened.
- If the provision disappeared or was repealed, its version is closed and nothing new is opened.

**Interval convention:** `valid_from` is inclusive and `valid_to` is exclusive. "In force on day d" means `valid_from <= d < valid_to`. With this convention two neighbouring versions never overlap and never leave a gap. The test `test_timeline_intervals` checks the boundary day explicitly.

**Two honesty markers:**
- `baseline = true` marks a version that already existed in your first snapshot. Its real start date is earlier, but you don't know it, so queries say "at least since".
- `valid_to = null` means "still in force as of the last version you downloaded", not "in force today". Your knowledge has a horizon, and the graph should not pretend otherwise.

The graph model looks like this:

```
(:Law)-[:HAS_PROVISION]->(:Provision)-[:HAS_VERSION]->(:Version {text, valid_from, valid_to})
(:Amendment {effective_from, announced})-[:CREATED]->(:Version)
(:Amendment)-[:ENDED]->(:Version)
```

`Amendment` carries **two dates**. Between `announced` and `effective_from` the law *is* one thing and *will be* another. Telling those apart is what static RAG cannot do.

## Step 5: queries (`query.py`)

```bash
python -m temporal_law.query as-of "§ 62" 2023-02-28
python -m temporal_law.query changes 2023-01-01 2025-01-01
python -m temporal_law.query upcoming --today 2026-11-13
```

1. **as-of** returns the version whose interval contains the date.
2. **changes** returns versions that *started* in the window (`NEW` or `CHANGED`, depending on whether a predecessor exists), plus versions that *ended* without a successor (`REPEALED`).
3. **upcoming** returns versions starting after "today" whose amendment is already published.

The date is always a parameter. The same question asked on different days gets different, correct answers.

---

## Known limitations

- Annexes (Príloha) are skipped.
- Footnote texts may end up attached to the last provision. They are identical across versions, so they don't create false changes.
- PDF text extraction is not perfect. The tests use hand-written sample text, so the first run on real PDFs will probably need regex adjustments.
- The Cypher queries were written for Neo4j 5 but not yet run against a live database.

## Next steps

6. LLM layer: extract the date and topic from a question, call the matching query, and answer only from the returned text with citations.
7. Evaluation set: 30 questions (10 as-of, 10 changes, 5 upcoming, 5 traps), with answers written by hand.
8. Baseline: a plain vector RAG over all versions, compared on temporal correctness.
