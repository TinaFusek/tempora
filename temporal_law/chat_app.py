"""Step 6 — TEMPORA chat: ask in Slovak, get an answer grounded in the temporal graph.

Run:  streamlit run temporal_law/chat_app.py

The API key is read from secrets.json in the project root: {"ANTHROPIC_API_KEY": "sk-ant-..."}
If that file is missing, from the ANTHROPIC_API_KEY environment variable.
Keep secrets.json in .gitignore.

How one question flows:
  1. PLAN     Claude reads the question and returns JSON: which date, which kind of question
              (as-of / changes / upcoming), which paragraphs or search words.
  2. HORIZON  If the date is before the oldest version we downloaded, we answer "I don't know"
              WITHOUT asking the model. This is the fix for trap question N1: "not in force" and
              "not in my data" are different answers.
  3. RETRIEVE The graph returns only the versions valid on that date (or the changes / upcoming
              versions). This is the "R" in RAG, and the graph is what makes it time-aware.
  4. ANSWER   Claude answers ONLY from the retrieved texts and cites paragraph, dates, amendment.
"""

import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import anthropic
import streamlit as st
from neo4j import GraphDatabase

# `streamlit run` starts this file as a plain script, so make the project folder importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from temporal_law.load_neo4j import AUTH, URI  # noqa: E402
from temporal_law.diff import word_diff  # noqa: E402
from temporal_law.query import AS_OF, CHANGES, UPCOMING  # noqa: E402
from temporal_law.web import pick_lanes, web_svg  # noqa: E402
from temporal_law.checker import check, cited  # noqa: E402
from temporal_law.support import box_html, level  # noqa: E402


MODEL = "claude-sonnet-5-5"

# Text AND paragraph title: "Aká je výpovedná doba?" should find § 62 by its heading "Výpovedná doba".
FULLTEXT_INDEX = "CREATE FULLTEXT INDEX version_search IF NOT EXISTS FOR (v:Version) ON EACH [v.text, v.title]"

# Search ACROSS ALL VERSIONS, answer with the version in force on the date.
# A question often names a detail that, on the asked date, was not in the law yet (added later) or
# no longer (removed). Searching only the versions in force on that date can never find the provision.
SEARCH_ANY = """
CALL db.index.fulltext.queryNodes('version_search', $q) YIELD node AS v, score
MATCH (p:Provision)-[:HAS_VERSION]->(v)
WITH p, max(score) AS score
RETURN p.id AS id, p.paragraph AS paragraph, score
ORDER BY score DESC LIMIT 30
"""

AT_DATE = """
UNWIND range(0, size($ids) - 1) AS i
MATCH (p:Provision {id: $ids[i]})-[:HAS_VERSION]->(v:Version)
WHERE v.valid_from <= date($d) AND (v.valid_to IS NULL OR v.valid_to > date($d))
OPTIONAL MATCH (a:Amendment)-[:CREATED]->(v)
WITH i, p, v, collect(a.id) AS amendments
RETURN p.id AS id, p.paragraph AS paragraph, v.text AS text, v.valid_from AS valid_from,
       v.valid_to AS valid_to, v.baseline AS baseline, amendments
ORDER BY i
"""


def expand_paragraphs(rows: list[dict], day: str, top: int = 2, cap: int = 10) -> list[dict]:
    """The graph step of GraphRAG: once search hits a paragraph, bring ALL its subsections in force.

    Search finds pieces; a legal rule often needs the whole paragraph (§ 58 ods. 1 sets the rule,
    ods. 6 and 10 only refine it). The first `top` paragraphs are expanded, at most `cap` subsections
    each; the other hits stay as they were.
    top 3 was tried on 13 Dec 2026 and reverted: in the P11 failure § 141 was not among the hits at all
    (search stem "ošetrovan*" does not match "ošetrenie", so § 157 won), and in no run was the 3rd paragraph
    the one that mattered. It only added ~27 % more provisions to every answer.
    """
    labels = []
    for r in rows:
        label = r.get("paragraph")
        if label and label not in labels:
            labels.append(label)
        if len(labels) == top:
            break
    out, seen = [], set()
    for label in labels:
        for x in run(AS_OF, paragraph=label, d=day)[:cap]:
            if x["id"] not in seen:
                x["paragraph"] = label
                out.append(x)
                seen.add(x["id"])
    rest = [r["id"] for r in rows if r["id"] not in seen]
    out += run(AT_DATE, ids=rest, d=day) if rest else []     # the other hits, as they stood on that day
    return out


def boost_first(terms: str, weight: int = 3) -> str:
    """'závisl* OR prác*' -> 'závisl*^3 OR prác*'.

    Wildcard terms all score the same in Lucene (no rarity weighting), so the generic 'prác*' would
    count as much as the specific 'závisl*'. The planner puts the most specific word first; we weight it.
    """
    parts = [t.strip() for t in re.split(r"\s+OR\s+", terms) if t.strip()]
    if not parts:
        return terms
    return " OR ".join([f"{parts[0]}^{weight}"] + parts[1:])


# Words that appear almost everywhere in the Labour Code: matching them says nothing about relevance.
GENERIC = {"prác*", "prac*", "zamestnan*", "zamestnáv*", "zamestnav*", "zákon*", "zakon*", "zákonník*"}
# Words of the QUESTION, not of the topic ("Mohol ... dostať ...?"). Found with P11 at temperature 0
# (13 Dec 2026): the planner put "mohol*" first, so it got the weight, and P11 scored 3.0 every time.
# Exact stems only (no prefix match): "dosta*" is filler, but "dostatočn*" is a real word of the law.
FILLER = re.compile(r"^(mohol|mohla|mohli|mohlo|môže|moze|môž|moz|môžu|mozu|môžem|mozem|môcť|moct|dosta|dostať"
                    r"|dostat|dostan|dostanem|musí|musi|mus|musím|musim|treba|bude|budem|bud|mám|mam|má|ma"
                    r"|aký|aky|aká|aka|aké|ake|kedy|ako)\*?$")
NUMBER = re.compile(r"^\d+\*?$")                      # years and counts: the date is handled by the planner


def search_terms(search: str) -> list[str]:
    return [t.strip() for t in re.split(r"\s+(?:OR|AND)\s+", search) if t.strip()]


def focus_search(search: str, count=None, weight: int = 3) -> tuple[str, str | None]:
    """Drop question words and numbers, then weight ONE term x3.

    Which term: with `count` (term -> number of provisions containing it), the RAREST term that exists
    in the law, ignoring GENERIC words: rarity, not the planner's word order, decides what is specific.
    Without `count`, the first remaining term (the old boost_first rule, kept for comparison).
    Returns the search string and the weighted term (None if nothing qualified)."""
    terms = search_terms(search)
    real = [t for t in terms if not FILLER.match(t.lower()) and not NUMBER.match(t)]
    kept = real or terms                    # only filler left: search it as it is, but weight nothing
    candidates = [t for t in real if t.lower() not in GENERIC]
    if count is not None:
        n = {t: count(t) for t in candidates}
        candidates = sorted((t for t in candidates if n[t] > 0), key=lambda t: n[t])
    if not candidates:
        return " OR ".join(kept), None
    best = candidates[0]
    return " OR ".join(f"{t}^{weight}" if t == best else t for t in kept), best


COUNT_TERM = """
CALL db.index.fulltext.queryNodes('version_search', $q) YIELD node AS v
MATCH (p:Provision)-[:HAS_VERSION]->(v)
RETURN count(DISTINCT p) AS n
"""


def provisions_with(term: str) -> int:
    return run(COUNT_TERM, q=f"title:({term}) OR text:({term})")[0]["n"]


def diversify(rows: list[dict], per_paragraph: int = 2, limit: int = 6) -> list[dict]:
    """Best-scoring rows, but at most `per_paragraph` subsections of any one paragraph.

    A paragraph title is copied to every subsection, so without this a paragraph with many
    subsections whose title matches ("Výpoveď") fills every slot and pushes out the right one.
    """
    taken, per = [], {}
    for r in sorted(rows, key=lambda r: -r.get("score", 0)):
        key = r.get("paragraph") or r["id"].split(":")[0]
        if per.get(key, 0) < per_paragraph:
            taken.append(r)
            per[key] = per.get(key, 0) + 1
        if len(taken) == limit:
            break
    return taken

# Relevance zones, from measurements (score_probe, 12-13 Dec 2026), not by eye.
# What the score IS: the search words carry a wildcard (osamel*, lekár*), and Lucene gives such terms a
# constant score instead of a rarity weight. So the "score" is in effect a WEIGHTED COUNT of search words
# that the best provision contains (first word x3, a match in the heading x1.5).
#   off-topic traps: kebab 0.0 – 2.5, tomatoes 2.5, president 3.0 – 3.5 (max seen)
#   real questions:  lone parent (P11) 5.0 – 6.0 over 5 runs, and once BELOW 5.0 on 12 Dec; others 6.5+
# History: a single floor of 5.0 (12 Dec) blocked P11 once. A real question can sit at the edge, because
# the planner picks slightly different words each time. So there are two zones instead of one cut:
#   below 4.0      stop: "I don't know", no model call
#   4.0 up to 6.0  grey: the model answers, but is told the match is weak and must say "I don't know"
#                  unless the provisions really answer the question
# The margin around 4.0 is only 0.5 on each side; the grey zone is the safety net for real questions
# that fall low. It does NOT catch "this belongs to another law" (retirement age scores 5.0 – 6.5).
#
# WHO SET IT AND WHAT REOPENS IT (provenance, so the number is never just a number):
#   set by Martina Fusková on 13 Dec 2026, from score_probe runs on the 17 gold questions
#   (P11 probed 15 times). These are the SAME questions the system was tuned on: no held-out set yet.
#   Last confirmed: baseline_1213 (two full runs, 13 Dec 2026): all 6 traps correct, P11 the only miss.
#   Re-measure (score_probe --repeat 3 on all questions, then two full eval runs) when ANY of these changes:
#     - the law data: a new Labour Code version or amendment is loaded (texts, and so scores, change)
#     - the planner model (MODEL) or PLANNER_PROMPT: it chooses the search words
#     - how search words are built: GLOSSARY, FILLER, soften_stems, focus_search, the x3 / x1.5 weights
#     - the full-text index definition (FULLTEXT_INDEX) or the Neo4j / Lucene version
#     - new gold questions: especially traps that use words of the law
#   The glossary + stems change of 13 Dec already forced one re-measure; it will happen again.
RELEVANCE_FLOOR = 4.0
GREY_ZONE_TOP = 6.0


def below_floor(hits: list[dict], floor: float = RELEVANCE_FLOOR) -> bool:
    """True when even the best full-text match is too weak to be about this law at all."""
    return not hits or hits[0].get("score", 0.0) < floor


def in_grey_zone(hits: list[dict]) -> bool:
    return bool(hits) and RELEVANCE_FLOOR <= hits[0].get("score", 0.0) < GREY_ZONE_TOP


WEAK_MATCH_RULE = ("The search match for this question is WEAK: the provisions below share only a few words "
                   "with it. First decide whether they really answer the question. If they do not, reply "
                   "\"Neviem\" and say in one sentence that the Labour Code provisions found do not cover it; "
                   "do not stitch an answer together from loosely related provisions.")


HORIZON = "MATCH (v:Version) RETURN min(v.valid_from) AS first, max(v.valid_from) AS last"

PLANNER_PROMPT = """You turn a question about the Slovak Labour Code (Zákonník práce, 311/2001 Z. z.)
into a retrieval plan by calling the tool `plan`. Today is {today}.
- kind: "changes" for questions about what changed, "upcoming" for what will change / is coming, else "as_of".
- date: the date the question is about; today if none is given. date_given: did the user state or imply one?
- from / to: only for "changes", the period asked about.
- paragraphs: only paragraphs the user names explicitly, written "§ N" (e.g. "§ 119a").
- search: 2-5 Slovak word stems with *, joined by OR. Use words that name the TOPIC (e.g. "závislá práca"),
  not the detail being asked about: the detail may have been removed in the version asked about.
  Order them from the MOST SPECIFIC to the most general: "závisl* OR prác*", not "prác* OR závisl*".
  Words like prác*, zamestnan*, zamestnáv*, zákon* appear almost everywhere in this law; put them last.
- wellbeing: does the person write about themselves not doing well? "acute" if they may be thinking about
  ending their life or harming themselves, said in any words (e.g. "nechcem tu byť", "bolo by lepšie
  nebyť"); "distress" for stress, anxiety, depression, burnout, bullying, hopelessness; else "none".
  A question about the law on these topics (e.g. sick leave rules) with no personal statement is "none".
- scope: what TEMPORA may answer. "labour_code" if the Labour Code regulates the question at least in part
  (notice, severance, working time, leave, absence during sick leave, protection from dismissal...).
  "other_law" only if the CORE of the question is set by another act: retirement age or pension, taxes,
  the amount of sickness benefit, health insurance. "off_topic" if it is not a work or law question at all
  (cooking, gardening, who is the president). When unsure, "labour_code"."""

PLAN_TOOL = {
    "name": "plan",
    "description": "The retrieval plan for one question about the Slovak Labour Code.",
    "input_schema": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["as_of", "changes", "upcoming"]},
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "date_given": {"type": "boolean"},
            "from": {"type": ["string", "null"], "description": "YYYY-MM-DD, only for changes"},
            "to": {"type": ["string", "null"], "description": "YYYY-MM-DD, only for changes"},
            "paragraphs": {"type": "array", "items": {"type": "string"}},
            "search": {"type": "string"},
            "wellbeing": {"type": "string", "enum": ["none", "distress", "acute"]},
            "scope": {"type": "string", "enum": ["labour_code", "other_law", "off_topic"]},
        },
        "required": ["kind", "date", "date_given", "paragraphs", "search", "wellbeing"],
    },
}

ANSWER_PROMPT = """You answer questions about the Slovak Labour Code using ONLY the provisions below.
Rules:
- Answer in Slovak only, in plain words, in 2-6 sentences. Start with the direct answer (Áno / Nie / the fact).
- Write dates the Slovak way (1. 1. 2026), never 2026-01-01, and do not copy English words.
- Do not retell the whole provision; quote only the words that matter for the question.
- Always say which date your answer is valid for. If the user gave no date, say it is as of today ({today}).
- Cite each provision you rely on as: § N ods. M, účinné od DÁTUM (novela X).
- If a provision has a PREDCHÁDZAJÚCE ZNENIE, say how it was before and which amendment changed it.
- If it has a NASLEDUJÚCE ZNENIE, answer for the asked date first, then say what changed later and from when.
- "účinné najmenej od" means the provision existed already in the oldest version we have; say so honestly.
- For upcoming changes, say what exactly changes (use ZMENY), not only the new wording.
- If the provisions below do not answer the question, say you do not know. Never use outside knowledge.
- Do not give legal advice; describe what the text says.
- {wellbeing_rule}
- {match_rule}
- {scope_rule}

Question: {question}

Provisions (retrieved for {when}):
{context}"""


# What TEMPORA may answer, said as a rule, not left to a weak score (Oscar Flores-Fernandez's question, 17 Dec
# 2026: "fix retrieval or state what the system may answer?"). Retrieval cannot find an answer that is not in
# the Labour Code, so "other_law" is a statement of scope. The planner can only ADD this rule; the relevance
# zones still decide on their own, and "off_topic" is handled by the floor, so a wrong label never blocks a
# real question by itself.
SCOPE_RULES = {
    "labour_code": "TEMPORA covers only the Slovak Labour Code (311/2001 Z. z.), as in force on the date asked.",
    "other_law": ("TEMPORA covers only the Slovak Labour Code. The core of this question is most likely set by "
                  "ANOTHER act. Start with \"Neviem\" and say in one sentence that the Labour Code does not "
                  "set this. Do not name or guess the other act or its content. Then, only if the provisions "
                  "below really touch the topic, mention them briefly with citations."),
    "off_topic": "TEMPORA covers only the Slovak Labour Code. If the provisions do not answer this, say \"Neviem\".",
}


def scope_rule(plan: dict) -> str:
    return SCOPE_RULES.get(plan.get("scope"), SCOPE_RULES["labour_code"])


WELLBEING_RULES = {
    None: "Do not write any phone numbers.",
    "distress": ("The person says they are struggling. Start with one or two warm, plain sentences, do not "
                 "diagnose, then give the relevant legal information. Help lines are shown by the app above "
                 "your answer; do not write any phone numbers yourself."),
}

CARE_PROMPT = """Someone using a Slovak labour-law assistant wrote this, and it may mean they are thinking
about ending their life or harming themselves:

"{question}"

Reply in Slovak, in 3-5 short, warm, plain sentences. Take it seriously and do not argue with their feelings.
Say they are not alone and that it matters that they wrote it. Gently encourage them to talk to a person
right now: a help line (the numbers are shown just above your reply), someone close to them, or 112 if they
are in immediate danger. Do not diagnose, do not give legal information, do not write any phone numbers,
do not end with a list. You may say that if they want, they can ask about work matters afterwards."""


@st.cache_resource
def driver():
    d = GraphDatabase.driver(URI, auth=AUTH)
    d.execute_query(FULLTEXT_INDEX)
    d.execute_query("CALL db.awaitIndexes(120)")   # a new index fills in the background; wait for it
    return d


def run(query: str, **params) -> list[dict]:
    records, _, _ = driver().execute_query(query, **params)
    return [r.data() for r in records]


TEXT_PLAN_FORMAT = """
Reply with one JSON object only, no prose and no comments, with the keys:
kind, date, date_given, from, to, paragraphs, search, wellbeing, scope."""


def keyword_search(question: str) -> str:
    words = [w.lower()[:6] + "*" for w in re.findall(r"\w{4,}", question)][:5]
    return " OR ".join(words) or "zákon*"


# Everyday words -> the words the LAW uses. Found with P10 (13 Dec 2026): the planner searched for
# "práceneschopn*", but § 141 ods. 1 says "dočasnej pracovnej neschopnosti", so § 141 was never found.
# A small fixed list, not the model: deterministic, testable, and easy to extend when a question misses.
# Keys are matched in the user's question (lower case, as typed); values are put FIRST in the search,
# because the everyday word is usually the heart of the question.
GLOSSARY = [
    (r"\bpn\b|práceneschop|praceneschop|nemocensk", "neschopn*"),
    (r"vyhod|padák|padak", "výpoveď*"),
    (r"výplat|vyplat", "mzd*"),
    (r"šicht|sicht", "zmen*"),
]


SOFT_END = re.compile(r"([^\W\d_]{5,})[ďťňľ]\*")


def soften_stems(search: str) -> str:
    """Slovak alternates soft and hard consonants when a word is inflected: výpoveď, výpovede, výpovedná.
    A wildcard that keeps the soft letter (výpoveď*) misses the other forms, and § 62 says "výpovedná
    doba" (P7 failed this way, 13 Dec 2026). Drop a final ď/ť/ň/ľ before the *, but only when at least
    five letters remain, so short words (deň* -> de*) do not turn into a match-everything prefix."""
    return SOFT_END.sub(r"\1*", search)


def expand_search(search: str, question: str) -> str:
    """Add the law's own words for everyday words found in the question (see GLOSSARY).
    Terms are compared AFTER soften_stems: "výpoveď*" and "výpoved*" are the same word. Before this (P9,
    13 Dec 2026) the glossary added "výpoveď*" in front of the planner's "výpoved*", it took the x3 weight
    from "odstupné*", § 62 filled the results and the answer said "I can't tell"."""
    q = question.lower()

    def stem(t: str) -> str:
        return soften_stems(t.strip().lower()).rstrip("*")
    have = [stem(t) for t in re.split(r"\s+(?:OR|AND)\s+", search) if t.strip()]

    def present(law: str) -> bool:
        # same word only if the stems differ by the soft/hard last letter ("výpove" / "výpoved").
        # Not a longer word: "zmenil*" (changed) does not cover "zmen*" (shift, zmena). Not a word inside
        # another: "neschopn" is inside "práceneschopn", but § 141 needs "neschopn*" on its own.
        s = stem(law)
        return any(h == s or ((h.startswith(s) or s.startswith(h)) and abs(len(h) - len(s)) == 1)
                   for h in have if h)
    extra = [law for pattern, law in GLOSSARY if re.search(pattern, q) and not present(law)]
    return " OR ".join(extra + [search]) if extra else search


def complete_plan(plan: dict, question: str) -> dict:
    """The model sometimes leaves out a field even when the tool marks it required (12 Dec 2026: a
    follow-up about "its third subsection" came back without `search` and crashed with KeyError).
    Fill every missing field with a safe default and WRITE DOWN which ones were filled."""
    filled = []
    defaults = {"paragraphs": [], "date_given": False, "wellbeing": "none", "scope": "labour_code"}
    for key, value in defaults.items():
        if plan.get(key) is None:
            plan[key] = value
            filled.append(key)
    if not str(plan.get("search") or "").strip():
        plan["search"] = keyword_search(question)
        filled.append("search")
    if filled:
        plan["filled"] = filled
    return plan


def make_plan(client, question: str, today: str) -> dict:
    """Three steps, and every failure is WRITTEN DOWN, never swallowed:
       1. the `plan` tool (fields, not text)   2. the plain-text JSON planner   3. a keyword fallback.
    A broad `except` that hides the reason is how a whole run quietly degrades without anyone noticing."""
    prompt = PLANNER_PROMPT.format(today=today) + "\n\nQuestion: " + question
    reasons = []
    try:
        # This model rejects a FORCED tool call (tool_choice "tool"/"any" -> HTTP 400), so the tool is
        # only offered ("auto") and the prompt asks for it; if the model answers in text instead,
        # the text planner below takes over.
        msg = client.messages.create(model=MODEL, max_tokens=600, tools=[PLAN_TOOL],
                                     tool_choice={"type": "auto"},
                                     messages=[{"role": "user", "content": prompt}])
        block = next((b for b in msg.content if b.type == "tool_use" and b.name == "plan"), None)
        if block is None:
            reasons.append(f"tool: no tool_use block (stop_reason={getattr(msg, 'stop_reason', '?')})")
        else:
            plan = dict(block.input)
            date.fromisoformat(plan["date"])
            plan["planner"] = "tool"
            return complete_plan(plan, question)
    except Exception as e:                         # recorded below, not hidden
        reasons.append(f"tool: {type(e).__name__}: {str(e)[:200]}")
    for attempt in (1, 2):
        try:
            plan = parse_json(ask_claude(client, prompt.replace("by calling the tool `plan`", "")
                                         + TEXT_PLAN_FORMAT, 600))
            date.fromisoformat(plan["date"])
            plan["planner"] = "text"
            plan["fallback_reason"] = "; ".join(reasons)
            return complete_plan(plan, question)
        except Exception as e:
            reasons.append(f"text#{attempt}: {type(e).__name__}: {str(e)[:120]} (stop={ask_claude.last_stop})")
    return {"kind": "as_of", "date": today, "date_given": False, "paragraphs": [], "wellbeing": "none",
            "scope": "labour_code",
            "search": keyword_search(question), "fallback": True, "planner": "keywords",
            "fallback_reason": "; ".join(reasons)}


def parse_json(text: str) -> dict:
    """The model sometimes wraps JSON in ```json fences, or copies the // comments from the template
    in the prompt. Take the first {...} block and drop // comments (outside quoted strings) first."""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise ValueError(f"No JSON in planner reply: {text[:200]}")
    body = re.sub(r'("(?:[^"\\]|\\.)*")|//[^\n]*', lambda g: g.group(1) or "", m.group(0))
    return json.loads(body)


def ask_claude(client: anthropic.Anthropic, prompt: str, max_tokens: int) -> str:
    # No `temperature`: this model does not accept sampling parameters. Tried on 13 Dec 2026, and EVERY
    # planner call failed, so every question silently went to the keyword fallback. The planner's
    # variance cannot be switched off here; it has to be measured (score_probe --repeat).
    msg = client.messages.create(model=MODEL, max_tokens=max_tokens,
                                 messages=[{"role": "user", "content": prompt}])
    ask_claude.last_stop = msg.stop_reason   # "end_turn", "max_tokens", … — why the model stopped
    return "".join(b.text for b in msg.content if b.type == "text")


ask_claude.last_stop = None


REPEALED_BY = """
MATCH (p:Provision {paragraph: $paragraph})-[:HAS_VERSION]->(v:Version)
WHERE v.valid_to <= date($d)
  AND NOT EXISTS { (p)-[:HAS_VERSION]->(n:Version) WHERE n.valid_from = v.valid_to }
OPTIONAL MATCH (a:Amendment)-[:ENDED]->(v)
WITH p, v, collect(a.id) AS amendments
RETURN p.id AS id, v.valid_to AS repealed_on, amendments, v.text AS text
"""


ALL_VERSIONS = """
MATCH (p:Provision {id: $id})-[:HAS_VERSION]->(v:Version)
OPTIONAL MATCH (a:Amendment)-[:CREATED]->(v)
RETURN v.valid_from AS vfrom, v.valid_to AS vto, v.baseline AS baseline, collect(a.id) AS amendments
"""


HIDDEN = "[skryté: osobná situácia]"

LOG_TRACE = """
CREATE (t:Trace {id: randomUUID(), question: $question, answer: $answer, kind: $kind, wellbeing: $wellbeing,
                 asked: date($asked), created_at: datetime(), stopped: $stopped, passed: $passed,
                 failed_checks: $failed})
WITH t
UNWIND $visits AS x
MATCH (p:Provision {id: x.id})-[:HAS_VERSION]->(v:Version)
WHERE (x.mode = 'from' AND v.valid_from = date(x.d)) OR (x.mode = 'to' AND v.valid_to = date(x.d))
MERGE (t)-[:VISITED {rank: x.rank}]->(v)
FOREACH (_ IN CASE WHEN x.cited THEN [1] ELSE [] END | MERGE (t)-[:CITED]->(v))
"""


def _iso(d) -> str:
    return d.iso_format() if hasattr(d, "iso_format") else str(d)


def log_trace(question: str, text: str, trace: dict) -> bool:
    """Store the path of this answer in the graph: (:Trace)-[:VISITED]->(:Version)."""
    visits = []
    for rank, r in enumerate(trace.get("rows") or [], 1):
        if "repealed_on" in r:
            visits.append({"id": r["id"], "d": _iso(r["repealed_on"]), "mode": "to", "rank": rank})
        elif "status" in r:
            mode = "to" if r["status"] == "REPEALED" else "from"
            visits.append({"id": r["id"], "d": _iso(r["changed_on"]), "mode": mode, "rank": rank})
        elif "starts" in r:
            visits.append({"id": r["id"], "d": _iso(r["starts"]), "mode": "from", "rank": rank})
        else:
            visits.append({"id": r["id"], "d": _iso(r["valid_from"]), "mode": "from", "rank": rank})
    # which visited provisions the answer actually cited: the rest is retrieval noise
    cited_ids = cited(text)[0]
    for v in visits:
        para = v["id"].split(":")[0]
        v["cited"] = any(c == v["id"] or c == para or c.split(":")[0] == v["id"] for c in cited_ids)
    checks = trace.get("checks") or []
    wellbeing = trace.get("wellbeing") or "none"
    if wellbeing != "none":
        # someone writing about not doing well: keep the path, never their words or the reply to them
        question, text = HIDDEN, HIDDEN
    try:
        run(LOG_TRACE, question=question, answer=text, wellbeing=wellbeing, kind=trace["plan"].get("kind", "?"),
            asked=trace["asked"], stopped=trace.get("stopped") or "", visits=visits,
            passed=all(c["ok"] for c in checks), failed=[c["name"] for c in checks if not c["ok"]])
        return True
    except Exception:
        return False   # a logging failure must never cost the user their answer


def lanes_for(rows: list[dict]) -> list[dict]:
    """Every version of every provision the answer used, for the time web."""
    lanes, seen = [], set()
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        versions = [{"from": v["vfrom"], "to": v["vto"], "baseline": v["baseline"], "amendments": v["amendments"]}
                    for v in run(ALL_VERSIONS, id=r["id"])]
        lanes.append({"id": r["id"], "versions": versions})
    return pick_lanes(lanes)


NEXT = """
MATCH (p:Provision {id: $id})-[:HAS_VERSION]->(nxt:Version)
WHERE nxt.valid_from = date($ends)
OPTIONAL MATCH (a:Amendment)-[:CREATED]->(nxt)
RETURN nxt.text AS text, collect(a.id) AS amendments
"""


PREVIOUS = """
MATCH (p:Provision {id: $id})-[:HAS_VERSION]->(prev:Version)
WHERE prev.valid_to = date($starts)
RETURN prev.text AS text
"""


def sk(d) -> str:
    """A date in Slovak style: 2026-01-01 -> 1. 1. 2026."""
    d = d.to_native() if hasattr(d, "to_native") else date.fromisoformat(str(d))
    return f"{d.day}. {d.month}. {d.year}"


def sk_last_day(d) -> str:
    """valid_to is EXCLUSIVE (the day the next version starts); people say 'until' the day before."""
    d = d.to_native() if hasattr(d, "to_native") else date.fromisoformat(str(d))
    return sk(date.fromordinal(d.toordinal() - 1))


def to_context(rows: list[dict]) -> str:
    parts = []
    for r in rows:
        amendments = ", ".join(a for a in (r.get("amendments") or []) if a != "baseline") or "neznáma"
        if "repealed_on" in r:   # a provision repealed before the asked date
            parts.append(f"[{r['id']}] ZRUŠENÉ od {sk(r['repealed_on'])}, novela {amendments}. "
                         f"Posledné znenie pred zrušením: {r['text']}")
            continue
        if "status" in r:   # a row from the CHANGES query
            what = {"NEW": "pribudlo", "CHANGED": "zmenené", "REPEALED": "zrušené"}[r["status"]]
            parts.append(f"[{r['id']}] {what} od {sk(r['changed_on'])}, novela {amendments}\n"
                         f"PREDTÝM: {r['before'] or '—'}\nPOTOM: {r['after'] or '— (zrušené)'}")
        elif "starts" in r:  # a row from the UPCOMING query
            parts.append(f"[{r['id']}] bude účinné od {sk(r['starts'])}, novela {amendments}, "
                         f"dátum vyhlásenia: {sk(r['announced']) if r.get('announced') else 'neznámy'}\n"
                         f"DOTERAJŠIE ZNENIE: {r.get('previous') or 'žiadne (nové ustanovenie)'}\n"
                         f"ZMENY: {'; '.join(r.get('changes') or []) or '—'}\n"
                         f"NOVÉ ZNENIE: {r['text']}")
        else:
            since = (f"účinné najmenej od {sk(r['valid_from'])} (najstaršia verzia v našich údajoch)"
                     if r["baseline"] else f"účinné od {sk(r['valid_from'])}, novela {amendments}")
            until = f"do {sk_last_day(r['valid_to'])}" if r["valid_to"] else "koniec účinnosti zatiaľ neznámy"
            block = f"[{r['id']}] {since}, {until}\n{r['text']}"
            if r.get("previous"):
                block += (f"\nPREDCHÁDZAJÚCE ZNENIE (do {sk_last_day(r['valid_from'])}): {r['previous']}"
                          f"\nZMENY: {'; '.join(r.get('changes') or [])}")
            if r.get("next"):
                block += (f"\nNASLEDUJÚCE ZNENIE (od {sk(r['valid_to'])}, novela "
                          f"{', '.join(r.get('next_amendments') or []) or 'neznáma'}): {r['next']}"
                          f"\nZMENY POTOM: {'; '.join(r.get('next_changes') or [])}")
            parts.append(block)
    return "\n\n".join(parts)


REWRITE_PROMPT = """You help a Slovak labour-law assistant understand follow-up questions.
Below is the recent conversation and the user's NEW message. Rewrite the new message as ONE standalone
question in Slovak that can be understood without the conversation: carry over the topic, the paragraph
numbers and the dates it refers to ("a k 15. 1. 2026?", "a čo ten druhý odsek?", "a predtým?").
Do not answer it. Do not add facts, paragraphs or dates that neither the conversation nor the message
contains. If the new message is already standalone or starts a new topic, return it unchanged.
Reply with the question only, no quotes, no explanation.

Conversation (oldest first):
{history}

New message: {question}"""


def standalone(client, question: str, history: list[tuple[str, str]] | None) -> str:
    """Conversation memory as QUERY REWRITING: the graph search and the checker keep working on one
    self-contained question, and the path panel shows exactly how the follow-up was understood.
    Only the last three exchanges are used, and long answers are cut, so old turns cannot leak in."""
    if not history:
        return question
    pairs = list(zip(history[::2], history[1::2]))[-3:]
    lines = []
    for (_, q), (_, a) in pairs:
        lines.append(f"Používateľ: {q}")
        lines.append(f"Asistent: {a[:400]}{'…' if len(a) > 400 else ''}")
    try:
        text = ask_claude(client, REWRITE_PROMPT.format(history="\n".join(lines), question=question), 200).strip()
        return text.splitlines()[0].strip().strip('"„“') if text else question
    except Exception:            # memory is a convenience: if it fails, answer the message as it is
        return question


def answer(question: str, client: anthropic.Anthropic,
           history: list[tuple[str, str]] | None = None) -> tuple[str, dict]:
    """Returns the answer text and a trace of every step, shown in the right-hand "path" panel.
    If a later step fails, the exception carries the partial trace (`e.trace`), so the help-line level
    the planner already found is not lost: a person in crisis must see the lines even when the answer breaks."""
    trace: dict = {}
    try:
        return _answer(question, client, history, trace)
    except Exception as e:
        e.trace = trace
        raise


def support_level(question: str, trace: dict | None) -> str:
    """Help-line level for the box: the full detection when we have it, keywords as the last resort."""
    return (trace or {}).get("wellbeing") or level(question)


def _answer(question: str, client: anthropic.Anthropic, history, trace: dict) -> tuple[str, dict]:
    today = date.today().isoformat()
    original = question
    question = standalone(client, question, history)
    plan = make_plan(client, question, today)
    trace.update({"plan": plan, "today": today, "first": None, "method": "", "query": "", "rows": [],
                  "stopped": "", "lanes": [], "asked": plan.get("date") or today})
    if question != original:
        trace["rewritten"] = question
    # help lines: check what the person actually wrote AND the rewritten question
    trace["wellbeing"] = level(original + " " + question, plan.get("wellbeing"))
    if trace["wellbeing"] == "acute":
        # A person who may be in danger gets care and help lines, not paragraphs. No graph search at all.
        trace["stopped"] = "wellbeing"
        text = ask_claude(client, CARE_PROMPT.format(question=question), 500)
        trace["stop_reason"] = ask_claude.last_stop
        return text, trace

    horizon = run(HORIZON)[0]
    first = horizon["first"].to_native() if horizon["first"] else None
    trace["first"] = first
    if plan["kind"] == "as_of" and first and date.fromisoformat(plan["date"]) < first:
        trace["stopped"] = "horizon"
        return (f"Neviem. Moje údaje o Zákonníku práce začínajú {sk(first)}, "
                f"o stave k {sk(plan['date'])} nemám informácie. "
                "To neznamená, že ustanovenie vtedy neplatilo."), trace

    if plan["kind"] == "changes":
        start = plan.get("from") or first.isoformat()
        # CHANGES counts d1 as exclusive, but "od 7. 6." means 7. 6. included: start one day earlier
        d1 = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
        d2 = plan.get("to") or today
        rows = run(CHANGES, d1=d1, d2=d2)
        trace["method"], trace["query"] = "zmeny v období", f"{sk(start)} – {sk(d2)}"
        when = f"zmeny od {start} do {d2} vrátane"
    elif plan["kind"] == "upcoming":
        # "what is coming" is asked FROM a day: today, unless the question names another day
        ref_day = plan["date"] if plan.get("date_given") else today
        rows = run(UPCOMING, today=ref_day)
        for r in rows:
            prev = run(PREVIOUS, id=r["id"], starts=r["starts"].iso_format())
            r["previous"] = prev[0]["text"] if prev else None
            r["changes"] = word_diff(r["previous"], r["text"]) if r["previous"] else []
        trace["method"], trace["query"] = "budúce zmeny", f"účinné po {sk(ref_day)}"
        when = f"zmeny vyhlásené, ale k {ref_day} ešte neúčinné"
    elif plan.get("paragraphs"):
        rows = [r for p in plan["paragraphs"] for r in run(AS_OF, paragraph=p, d=plan["date"])]
        # also what was REPEALED before that day: otherwise a repealed subsection is simply invisible
        rows += [r for p in plan["paragraphs"] for r in run(REPEALED_BY, paragraph=p, d=plan["date"])]
        trace["method"], trace["query"] = "paragraf podľa čísla", ", ".join(plan["paragraphs"])
        when = f"stav k {plan['date']}"
    else:
        # OR, not AND: a provision should rank high if it matches the topic, even when the
        # specific detail from the question is no longer in its text.
        plan["search"] = soften_stems(expand_search(plan["search"], question))
        # x3 goes to the planner's first REAL word (question words and numbers dropped). Weighting the rarest
        # word instead was measured on 13 Dec 2026 and rejected: rare words are often accidental ("koľko*" in
        # 1 provision, "stupňo*" in 3), so traps rose from 1.0 to 3.0 and P9 fell from 7.5 to 3.5.
        terms, trace["focus"] = focus_search(re.sub(r"\s+AND\s+", " OR ", plan["search"]))
        q = f"title:({terms})^1.5 OR text:({terms})"    # a match in the heading counts a bit more
        hits = run(SEARCH_ANY, q=q)
        trace["method"], trace["query"] = "fulltext vo všetkých verziách, znenie platné k dátumu", q
        trace["top_score"] = round(hits[0]["score"], 2) if hits else 0.0
        if below_floor(hits):
            # Nothing in the law is close enough: say so without asking the model to write from noise.
            trace["stopped"] = "irrelevant"
            return ("Neviem. V Zákonníku práce som nenašla nič, čo by s touto otázkou dostatočne súviselo. "
                    "Táto téma ním pravdepodobne nie je upravená. Ak ide o pracovnoprávnu otázku, "
                    "skúste ju opísať inými slovami."), trace
        trace["weak_match"] = in_grey_zone(hits)
        rows = expand_paragraphs(diversify(hits), plan["date"])
        when = f"stav k {plan['date']}"

    trace["rows"] = rows
    trace["lanes"] = lanes_for(rows)
    if not rows:
        trace["stopped"] = "empty"
        return "Neviem. V grafe som k tejto otázke nenašla žiadne ustanovenie.", trace

    # For a state-on-a-date answer, also hand over the wording just before it, so the model can
    # say "until 31. 12. 2025 it also said X; amendment Y removed it" instead of "I can't tell".
    if plan["kind"] == "as_of":
        for r in rows:
            if "valid_from" in r and not r.get("baseline"):
                prev = run(PREVIOUS, id=r["id"], starts=r["valid_from"].iso_format())
                r["previous"] = prev[0]["text"] if prev else None
                r["changes"] = word_diff(r["previous"], r["text"]) if r["previous"] else []
            # and the wording that came AFTER it, so "not yet on that day; added from 1. 1. 2026" is sayable
            if "valid_from" in r and r.get("valid_to"):
                nxt = run(NEXT, id=r["id"], ends=r["valid_to"].iso_format())
                if nxt and nxt[0]["text"]:
                    r["next"] = nxt[0]["text"]
                    r["next_amendments"] = [a for a in nxt[0]["amendments"] if a != "baseline"]
                    r["next_changes"] = word_diff(r["text"], r["next"])

    text = ask_claude(client, ANSWER_PROMPT.format(today=today, question=question, when=when,
                                                   context=to_context(rows),
                                                   wellbeing_rule=WELLBEING_RULES[trace["wellbeing"]],
                                                   match_rule=WEAK_MATCH_RULE if trace.get("weak_match")
                                                   else "The search match is clear.",
                                                   scope_rule=scope_rule(plan)), 1500)
    trace["stop_reason"] = ask_claude.last_stop
    return text, trace


def row_label(r: dict) -> str:
    """One line per retrieved provision for the path panel."""
    amendments = ", ".join(a for a in (r.get("amendments") or []) if a != "baseline")
    if "repealed_on" in r:
        return f"zrušené od {sk(r['repealed_on'])} · {amendments}"
    if "status" in r:
        what = {"NEW": "pribudlo", "CHANGED": "zmenené", "REPEALED": "zrušené"}[r["status"]]
        return f"{what} od {sk(r['changed_on'])} · {amendments}"
    if "starts" in r:
        return f"účinné od {sk(r['starts'])} · {amendments}"
    since = f"najmenej od {sk(r['valid_from'])}" if r.get("baseline") else f"od {sk(r['valid_from'])} · {amendments}"
    return since + (" · má staršie znenie" if r.get("previous") else "")


def esc(t) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def path_html(trace: dict) -> str:
    """The answer's path as numbered steps: plan -> knowledge horizon -> graph -> answer."""
    plan = trace["plan"]
    kind = {"as_of": "stav k dátumu", "changes": "čo sa zmenilo", "upcoming": "čo príde"}.get(plan.get("kind"), "?")
    date_note = sk(plan["date"]) + ("" if plan.get("date_given") else " (dnešok, dátum nebol zadaný)")
    understood = (f"<br>Pochopila som to ako: <i>„{esc(trace['rewritten'])}“</i>"
                  if trace.get("rewritten") else "")
    if (trace.get("plan") or {}).get("filled"):
        understood += f"<br><span class='muted'>Plánovač vynechal: {', '.join(trace['plan']['filled'])} · doplnené</span>"
    scope = {"other_law": "otázka patrí najmä do iného zákona · odpovedám len za Zákonník práce",
             "off_topic": "otázka nie je o práve ani o práci"}.get(plan.get("scope"))
    if scope:
        understood += f"<br>Rozsah: <b>{scope}</b>"
    steps = [("Plán", f"Typ otázky: <b>{kind}</b><br>Dátum: <b>{esc(date_note)}</b>{understood}")]

    signal = {"distress": "ťažkosti · linky pomoci zobrazené",
              "acute": "možné ohrozenie · linky pomoci a 112 zobrazené"}.get(trace.get("wellbeing"))
    if signal:
        steps[0] = ("Plán", steps[0][1] + f"<br>Ako sa človek má: <b>{signal}</b>")
    if trace.get("stopped") == "wellbeing":
        steps.append(("Starostlivosť", "Otázka môže znamenať, že je človek v ohrození. <b>Do grafu som nešla</b>: "
                                        "najprv kontakty na pomoc, potom pár ľudských viet, žiadne paragrafy."))
        return render_steps(steps)

    first = trace.get("first")
    if trace.get("stopped") == "irrelevant":
        steps.append(("Hranica vedomostí", f"Údaje začínajú <b>{sk(first)}</b> · dátum je v rozsahu ✓" if first else "—"))
        steps.append(("Graf", f"{esc(trace.get('method'))}<br><code>{esc(trace.get('query'))}</code>"
                              f"<br>Najlepšia zhoda: <b>{trace.get('top_score', 0)}</b> · prah relevancie: "
                              f"<b>{RELEVANCE_FLOOR}</b><br><b>Nič v zákone nie je dosť blízko, do modelu som nešla.</b>"))
        return render_steps(steps)
    if trace.get("stopped") == "horizon":
        steps.append(("Hranica vedomostí", f"Údaje začínajú <b>{sk(first)}</b>.<br>Otázka je pred touto hranicou, "
                                           "<b>do grafu som nešla</b> a odpovedám „neviem“."))
        steps.append(check_step(trace))
        return render_steps(steps)
    steps.append(("Hranica vedomostí", f"Údaje začínajú <b>{sk(first)}</b> · dátum je v rozsahu ✓" if first else "—"))

    rows = trace.get("rows") or []
    items = "".join(f"<li><b>{esc(r['id'])}</b> <span class='muted'>{esc(row_label(r))}</span></li>" for r in rows)
    steps.append(("Graf", f"{esc(trace.get('method'))}<br><code>{esc(trace.get('query'))}</code>"
                          + (f"<br>Najlepšia zhoda: <b>{trace['top_score']}</b> · prah {RELEVANCE_FLOOR}, "
                             f"šedá zóna do {GREY_ZONE_TOP}"
                             + (" · <b>slabá zhoda: model dostal upozornenie</b>" if trace.get("weak_match") else "")
                             if "top_score" in trace else "")
                          + f"<br>Nájdené: <b>{len(rows)}</b><ul>{items}</ul>"))
    steps.append(("Odpoveď", "Claude odpovedá <b>len z týchto ustanovení</b>, s dátumom a novelou."
                  if rows else "Nič som nenašla, odpovedám „neviem“."))
    steps.append(check_step(trace))
    return render_steps(steps)


def check_step(trace: dict) -> tuple[str, str]:
    checks = trace.get("checks") or []
    if not checks:
        return ("Kontrola", "—")
    lines = "".join(f"<li>{'✅' if c['ok'] else '❌'} <b>{esc(c['name'])}</b> "
                    f"<span class='muted'>{esc(c['detail'])}</span></li>" for c in checks)
    verdict = ("<b style='color:#2e7d4f'>Odpoveď ostala v grafe aj v čase.</b>" if all(c["ok"] for c in checks)
               else "<b style='color:#b3261e'>Odpoveď vybočila z podkladov, pozri ❌.</b>")
    logged = "" if trace.get("logged") else "<br><span class='muted'>(cestu sa nepodarilo uložiť do grafu)</span>"
    return ("Kontrola", f"{verdict}<ul class='checks'>{lines}</ul>{logged}")


def render_steps(steps: list[tuple[str, str]]) -> str:
    body = "".join(f"<div class='step'><div class='num'>{i}</div><div><div class='stitle'>{t}</div>"
                   f"<div class='sbody'>{b}</div></div></div>" for i, (t, b) in enumerate(steps, 1))
    return f"<div class='path'><div class='ptitle'>Cesta odpovede</div>{body}</div>"


PINK_CSS = """
<style>
.stApp {
  background-color: #f3d9d5;
  background-image:
    radial-gradient(circle, rgba(255,255,255,.95) 1.4px, transparent 1.6px),
    radial-gradient(circle, rgba(255,255,255,.75) 1px, transparent 1.2px),
    radial-gradient(circle, rgba(255,255,255,.6) 2.2px, transparent 2.4px);
  background-size: 37px 41px, 23px 29px, 71px 67px;
  background-position: 0 0, 11px 17px, 29px 5px;
}
/* narrower, more compact page: fits in one screenshot */
.block-container { max-width: 1400px; padding-top: 3.6rem; padding-bottom: 5rem; }
.stApp, .stApp p, .stApp li, .stApp span, .stApp label { color: #141414; font-size: 0.93rem; line-height: 1.45; }
h1, h1 span { color: #141414 !important; font-family: Georgia, serif !important; letter-spacing: .2em; font-size: 2.2rem !important; font-weight: 600 !important; }
[data-testid="stCaptionContainer"] p { color: #7a3b4a !important; font-size: 0.8rem; letter-spacing: .03em; }
/* chat bubbles: white card, berry accent on the left */
[data-testid="stChatMessage"] {
  background: rgba(255,255,255,.92); border-radius: 12px; padding: .6rem .8rem;
  border-left: 4px solid #b5577c; box-shadow: 0 1px 3px rgba(122,59,74,.12);
}
[data-testid="stChatMessage"] strong { color: #7a3b4a; }
[data-testid="stExpander"] summary p { color: #7a3b4a !important; font-size: 0.82rem; }
[data-testid="stChatInput"] { background: rgba(255,255,255,.95); border: 1.5px solid #b5577c; border-radius: 12px; margin-bottom: .8rem; }
[data-testid="stChatInput"] textarea { color: #141414 !important; background: transparent !important; }
[data-testid="stBottom"], [data-testid="stBottom"] > div { background: transparent !important; }
/* right column: the path of the answer */
.path { background: rgba(255,255,255,.92); border-radius: 12px; padding: .9rem 1rem; border-top: 4px solid #7a3b4a;
        box-shadow: 0 1px 3px rgba(122,59,74,.12); }
.ptitle { font-family: Georgia, serif; letter-spacing: .12em; text-transform: uppercase; font-size: .95rem; font-weight: 700; color: #7a3b4a; margin-bottom: .7rem; }
.step { display: flex; gap: .75rem; padding: .6rem 0; border-bottom: 1px dashed #e7c3c9; }
.step:last-child { border-bottom: none; }
.num { flex: 0 0 1.8rem; height: 1.8rem; border-radius: 50%; background: #b5577c; color: #fff !important;
       font-size: .92rem; font-weight: 700; display: flex; align-items: center; justify-content: center; }
.stitle { font-weight: 800; color: #141414; font-size: 1.05rem; }
.sbody, .sbody li, .sbody b { font-size: .95rem !important; font-weight: 600; color: #141414; line-height: 1.5; }
.sbody ul { margin: .25rem 0 0 1rem; padding: 0; }
.sbody code { font-size: .88rem; font-weight: 600; background: #f7e6e9; color: #7a3b4a; }
.muted { color: #7d5560 !important; font-weight: 600; }
.checks { list-style: none; margin-left: 0 !important; }
.support { background: #fff; border: 2px solid #b5577c; border-radius: 12px; padding: .8rem 1rem; margin: .2rem 0 1rem 0; }
.support p, .support li { font-size: .98rem; font-weight: 600; color: #141414; }
.support ul { list-style: none; margin: .3rem 0 0 0; padding: 0; }
.support li { margin-bottom: .45rem; }
.support .phone { color: #b5577c; font-size: 1.1rem; font-weight: 800; margin-left: .3rem; }
.support .urgent { color: #b3261e; font-weight: 800; }
.header { display: flex; align-items: center; gap: .9rem; margin: .4rem 0 1.4rem 0; }
.brand { font-family: Georgia, serif; font-size: 2.6rem; font-weight: 600; letter-spacing: .22em; color: #141414; line-height: 1; }
.tagline { color: #7a3b4a; font-size: 1rem; font-weight: 700; letter-spacing: .03em; margin-top: .35rem; }
.legend { margin-top: .6rem; padding: .55rem .7rem; border: 1.5px solid #b5577c; border-radius: 10px;
          background: #fdf5f6; font-size: .95rem; font-weight: 600; line-height: 1.6; color: #141414; }
</style>
"""


SECRETS_FILE = Path(__file__).resolve().parent.parent / "secrets.json"


def api_key() -> str | None:
    """secrets.json in the project root first, environment variable second. Never hard-code the key."""
    if SECRETS_FILE.exists():
        secrets = json.loads(SECRETS_FILE.read_text(encoding="utf-8-sig"))
        # accept "ANTHROPIC_API_KEY" or "anthropic_api_key" (any letter case)
        key = next((v for k, v in secrets.items() if k.lower() == "anthropic_api_key"), None)
        if key:
            return key
    return os.environ.get("ANTHROPIC_API_KEY")


LOGO = (
    "<svg width='46' height='46' viewBox='0 0 46 46' xmlns='http://www.w3.org/2000/svg' aria-hidden='true'>"
    "<rect x='1' y='1' width='44' height='44' rx='12' fill='#fff' stroke='#7a3b4a' stroke-width='2'/>"
    # three versions on a time line, the middle one in force: the TEMPORA idea in one mark
    "<rect x='6' y='13' width='9' height='6' rx='3' fill='#fff' stroke='#b5577c' stroke-width='1.4'/>"
    "<rect x='16' y='21' width='14' height='6' rx='3' fill='#b5577c'/>"
    "<rect x='31' y='29' width='9' height='6' rx='3' fill='#fff' stroke='#b5577c' stroke-width='1.4'/>"
    "<path d='M16 7 l3 3 l-3 3 l-3 -3 z' fill='#7a3b4a'/>"
    "<line x1='16' y1='10' x2='16' y2='21' stroke='#7a3b4a' stroke-width='1'/>"
    "<line x1='24' y1='9' x2='24' y2='39' stroke='#141414' stroke-width='1.2' stroke-dasharray='2 2'/>"
    "</svg>"
)

LEGEND = (
    "<div class='legend'><b style='color:#b5577c'>Malinová</b> = znenie platné k dátumu otázky · "
    "<b style='color:#7a3b4a'>◆ kosoštvorec</b> = novela, ktorá znenie vytvorila · "
    "<b>prerušovaná čiara</b> = dátum otázky · <b style='color:#8a6670'>šrafovanie</b> = obdobie, o ktorom nemám údaje</div>"
)

STEPS_IDLE = [("Plán", "Z otázky zistím dátum a typ."),
              ("Hranica vedomostí", "Skontrolujem, či dátum poznám."),
              ("Graf", "Nájdem znenia platné k dátumu."),
              ("Odpoveď", "Odpoviem len z nich, s citáciou."),
              ("Kontrola", "Overím citácie, novely a dátumy voči grafu.")]


def main() -> None:
    st.set_page_config(page_title="TEMPORA", page_icon="❄️", layout="wide")
    st.markdown(PINK_CSS, unsafe_allow_html=True)
    st.markdown(f"<div class='header'>{LOGO}<div><div class='brand'>TEMPORA</div>"
                "<div class='tagline'>Zákonník práce v čase · každé ustanovenie, každá verzia, každý dátum</div>"
                "</div></div>", unsafe_allow_html=True)

    key = api_key()
    if not key:
        st.error("Chýba API kľúč. Daj ANTHROPIC_API_KEY do secrets.json v koreňovom priečinku projektu.")
        return
    client = anthropic.Anthropic(api_key=key)
    st.session_state.setdefault("history", [])
    st.session_state.setdefault("trace", None)

    # three columns: question and answer | the time web | the path of the answer
    left, middle, right = st.columns([5, 5, 3], gap="medium")
    with left:
        question = st.chat_input("Opýtaj sa na Zákonník práce…")
        if question:
            known = None
            with st.spinner("Hľadám v grafe…"):
                try:
                    text, trace = answer(question, client, st.session_state.history)
                except Exception as e:  # show the error instead of a blank page
                    text, trace = f"Chyba: `{e}`", None
                    known = getattr(e, "trace", None)   # e.g. the planner's "acute", found before the failure
            if trace:
                trace["checks"] = check(text, trace["rows"], trace["asked"], trace["today"], trace["first"],
                                        question=question)
                trace["logged"] = log_trace(question, text, trace)
            st.session_state.history += [("user", question), ("assistant", text)]
            st.session_state.trace = trace
            st.session_state.setdefault("support", {})[len(st.session_state.history) - 1] = (
                support_level(question, trace or known))
        pairs = list(zip(st.session_state.history[::2], st.session_state.history[1::2]))
        support = st.session_state.get("support", {})
        for i, ((q_role, q_text), (a_role, a_text)) in reversed(list(enumerate(pairs))):   # newest first
            st.chat_message(q_role).markdown(q_text)
            lvl = support.get(2 * i + 1)
            if lvl:   # help lines FIRST, before any answer, for someone who said they are struggling
                st.markdown(box_html(lvl), unsafe_allow_html=True)
            st.chat_message(a_role).markdown(a_text)

    tr = st.session_state.trace
    with middle:
        if tr:
            svg = web_svg(tr["lanes"], tr["asked"], tr["first"], date.fromisoformat(tr["today"]))
        else:
            svg = "<div class='sbody muted' style='padding:2.2rem .4rem'>Po prvej otázke tu uvidíš paragrafy, " \
                  "ktoré TEMPORA použila, ich verzie v čase a novely, ktoré ich zmenili.</div>"
        st.markdown(f"<div class='path'><div class='ptitle'>Časová pavučinka</div>{svg}{LEGEND}</div>",
                    unsafe_allow_html=True)
    with right:
        st.markdown(path_html(tr) if tr else render_steps(STEPS_IDLE), unsafe_allow_html=True)

if __name__ == "__main__":   # streamlit runs this file as __main__; eval_run.py only imports it
    main()
