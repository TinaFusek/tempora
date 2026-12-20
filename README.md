# TEMPORA · zakonnik-temporal

A temporal GraphRAG over the versions of the Slovak Labour Code (Zákonník práce, 311/2001 Z. z.).
Ask in Slovak, get an answer grounded in the provision **as it was in force on the date you ask about**,
with the paragraph, the effective date and the amendment that created that wording.

**Question this project answers:** can a graph that knows *when* each provision was in force answer
date-bound legal questions better than a plain RAG that sees all versions at once, and can it say
"I don't know" when it should?

A private learning project. It describes what the law text says; it is not legal advice.

![TEMPORA answering "Was a change to § 3 ods. 2 already announced on 23 Nov 2026?": yes, amendment 262/2026 adds platform workers from 2 Dec 2026, not yet in force on the date asked. The time web shows the current wording and the coming one; the path panel shows the plan, the knowledge horizon, the graph query, the answer and the checks](docs/images/app.png)

*A question about a change that was announced but not yet in force on the date asked: the kind of answer a
RAG over all versions at once cannot give.*

---

## Setup (Windows, PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -q                      # 39 tests, no network, no database, no API calls
```

Create `secrets.json` in the project root (it is in `.gitignore`, never commit it):

```json
{ "ANTHROPIC_API_KEY": "sk-ant-...", "NEO4J_PASSWORD": "choose-one" }
```

Then:

```powershell
.\start.ps1    # passes the password to Docker, starts Neo4j (localhost only) and the chat app
```

Neo4j listens on `127.0.0.1` only (browser UI at http://localhost:7474). The password is read from
`secrets.json`; there is no password in the code or in `docker-compose.yml`.

## The pipeline

| Step | Command | Output |
|---|---|---|
| 0 | edit `data/versions.csv` | which versions you work with |
| 1 | `python -m temporal_law.download` | `data/raw/*.pdf` and `*.txt` |
| 2 | `python -m temporal_law.parse` | `data/parsed/{YYYYMMDD}.json` |
| 3 | `python -m temporal_law.diff --show` | report of what changed between versions |
| 4 | `python -m temporal_law.load_neo4j` | the graph |
| 5 | `python -m temporal_law.query ...` | answers to date-bound questions |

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

![Time web: § 1 ods. 2 changed on 1. 1. 2026 by amendments 261/2025 and 406/2025, § 11 ods. 1 did not; the dashed line is the date asked about, the hatched area is the period before the data starts](docs/images/time-web.png)

*The time web in the app: each lane is a provision, the filled bar is the version in force on the date asked
(dashed line), the diamond marks the amendment that created it, and the hatched area is time the data does not cover.*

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

## Step 6: the chat (`chat_app.py`)

`streamlit run temporal_law/chat_app.py` (or `start.ps1`). One question flows like this:

1. **Memory.** A follow-up ("a k 15. 1. 2026?") is rewritten into one standalone question from the last
   three exchanges. The path panel shows how it was understood.
2. **Plan.** Claude returns a plan through a tool call: date, kind of question (as-of / changes / upcoming),
   named paragraphs, search words, a wellbeing signal and the **scope** (Labour Code / another act / off topic).
   If the tool call fails, a text planner and then a keyword fallback take over, and the reason is recorded.
3. **Knowledge horizon.** A date before the oldest downloaded version gets "I don't know" without a model call:
   "not in force" and "not in my data" are different answers.
4. **Retrieve.** Named paragraphs are read directly. Otherwise full-text search runs over **all** versions
   (the detail asked about may have been added or removed later), then the version in force on the date is
   taken, and the top two paragraphs are expanded to all their subsections (the graph step).
5. **Relevance zones.** The best full-text score decides: below 4.0 the app answers "I don't know" without a
   model call; 4.0 to 6.0 is a grey zone where the model is told the match is weak; 6.0 and above is a clear
   match. The comment next to `RELEVANCE_FLOOR` records who set it, from what, and what must trigger a re-measure.

   ![Best-match score per question: traps (kebab, tomatoes, president) stay below 4.0, real questions above 5.0; the lone-parent question wobbles between 5.0 and 6.0 over 15 runs, so a single floor of 5.0 was replaced by a stop zone, a grey zone and a clear zone](docs/images/threshold.png)
6. **Answer.** Claude answers only from the retrieved provisions, cites `§ N ods. M, účinné od … (novela …)`,
   and says what changed before or after the date.
7. **Checker.** Every cited paragraph, amendment and date is checked against the graph; the path of the answer
   is stored as `(:Trace)-[:VISITED|CITED]->(:Version)`.

**Help lines.** When someone writes that they are not doing well, the app shows fixed, human-checked help-line
numbers **above** the answer (keywords plus the planner's signal; the planner can raise the level, never lower
it). A possible acute crisis gets care and 112 instead of paragraphs, with no graph search at all. The numbers
are never generated by the model; see `support.py` for where and when they were verified. Questions with a
wellbeing signal are stored without their text.

## Step 7: evaluation (`eval/`, `eval_run.py`, `score_probe.py`)

`eval/questions.csv` holds 17 hand-written questions: 11 real (as-of, changes, upcoming) and 6 traps
(a date before the data, a repealed subsection, kebab, retirement age, tomatoes, the president).

```powershell
python -m temporal_law.eval_run --label mylabel            # all questions
python -m temporal_law.eval_run --only P7,P9 --label fix   # only the questions a change touches
python -m temporal_law.score_probe --repeat 3              # planner + search only, no answers: cheap
```

Each run is saved as a CSV with the plan, retrieved provisions, answer, score and zone. Measured per question:

- **retrieval**: the expected provision (or subsection; `A|B` for alternatives) is among the retrieved ones
- **answer**: the answer contains what it must (`^Nie` = starts with "Nie")
- **checker**: no citation, amendment or date outside the graph
- **noise**: retrieved provisions the answer never cited (strict citation form only)

![My best score was an illusion: noise was 52% under the old metric and 85% when the same run was re-scored, because the kebab trap answer named § 91, § 141 and § 143 only to reject them, and the old metric counted every mention as a citation](docs/images/noise-metric.png)

*Why "strict citation form only": the first noise metric counted a provision the answer named only to reject it
as cited. Re-scoring the same run moved noise from 52 % to 85 % (numbers from the 12-question set of 12 Dec 2026).*

Latest results (20 Dec 2026, two full runs, `claude-sonnet-5-5`):

| | run 1 | run 2 |
|---|---|---|
| retrieval | 11/11 | 11/11 |
| answer | 17/17 | 17/17 |
| checker | 17/17 | 17/17 |

One full run costs about **0.32 USD**. The planner is not deterministic (this model accepts no `temperature`),
so every change is run twice; one good run proves little.

## Known limitations

- **Tuned on its own questions.** The relevance zones, the glossary and the stem handling were tuned on the
  same 17 questions they are measured on. There is no held-out set yet; the next step is new questions the
  system has never seen, including traps that use words of the law.
- **P11 depends on the planner's words.** When the planner searches "ošetrovan*", it finds § 157 (nursing a
  family member) instead of § 141 ("ošetrenie"), and the answer fails. It passed in the latest runs, failed in
  both runs of 13 Dec.
- **The score is a word count.** Wildcard terms get a constant Lucene score, so the "relevance" score is a
  weighted count of matched search words, not a semantic similarity. Margins are small (the president trap
  scores 3.0 – 3.5 against a floor of 4.0).
- **Scope comes from the planner.** "Another act" adds a rule to the answer prompt; it never blocks an answer by
  itself, so a wrong label makes an answer more careful, not missing.
- **Long answers can be cut** at 1500 tokens (seen once, on the notice-period question).
- **Announcement dates** of amendments are not loaded yet, so "upcoming" answers say "unknown".
- Annexes (Príloha) are skipped. Footnote texts may end up attached to the last provision.
- The Slov-Lex PDFs (`data/raw`) and the database (`neo4j-data`) are not in the repository; download and load
  them with steps 1–4.

## What was tried and reverted (measured, not guessed)

- `temperature=0` for the planner: this model rejects it, every plan silently fell back to keywords.
- Weighting the rarest search word instead of the planner's first: traps rose from 1.0 to 3.0, a real question
  fell below the floor.
- Expanding three paragraphs instead of two: did not fix P11, added ~27 % more text to every answer.
