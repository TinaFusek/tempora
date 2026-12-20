"""Step 7 — the path checker: did the answer stay inside what the graph returned, in time?

Three checks after every answer, all deterministic (no model involved):
  1. CITATIONS  every paragraph the answer cites was among the retrieved provisions
  2. AMENDMENTS every amendment the answer names is tied to a retrieved provision's versions
  3. DATES      every date the answer states is one the graph knows: the question's date, today,
                the knowledge horizon, or a start/end day of a retrieved version

Text inside Slovak quotes („…“) is skipped: that is the law quoted verbatim, and the law itself
mentions other paragraphs and dates that the answer is not claiming.
"""

import re
from datetime import date, timedelta

# A Slovak opening quote „ may be closed by “, ” or a plain " — the model is not consistent.
# Closing on the FIRST of them keeps one quote from swallowing the rest of the answer.
QUOTED = re.compile(r"„[^“”\"]*[“”\"]|\"[^\"]*\"")
CITE = re.compile(r"§\s*(\d+[a-z]{0,2})(?:\s*ods\.\s*(\d+[a-z]?))?")
AMENDMENT = re.compile(r"\b(\d{1,3}/\d{4})\b")
SK_DATE = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})\b")
# The law writes dates in words: "1. apríla 2002". The answer may write "1. 4. 2002". Both count.
MONTHS = ["januára", "februára", "marca", "apríla", "mája", "júna", "júla", "augusta",
          "septembra", "októbra", "novembra", "decembra"]
SK_WORD_DATE = re.compile(r"\b(\d{1,2})\.\s*(" + "|".join(MONTHS) + r")\s+(\d{4})\b", re.IGNORECASE)


def _dates_in(text: str) -> set[date]:
    found = set()
    for d, m, y in SK_DATE.findall(text):
        try:
            found.add(date(int(y), int(m), int(d)))
        except ValueError:
            pass
    for d, month, y in SK_WORD_DATE.findall(text):
        try:
            found.add(date(int(y), MONTHS.index(month.lower()) + 1, int(d)))
        except ValueError:
            pass
    return found


def _paragraphs_in(text: str) -> set[str]:
    """Every paragraph a text mentions, as '§63:1' AND '§63', so either form of a later citation matches."""
    out = set()
    for p, o in CITE.findall(text):
        out.add(f"§{p}")
        if o:
            out.add(f"§{p}:{o}")
    return out


def _d(x) -> date:
    if hasattr(x, "to_native"):
        return x.to_native()
    return x if isinstance(x, date) else date.fromisoformat(str(x))


def _sk(d: date) -> str:
    return f"{d.day}. {d.month}. {d.year}"


def cited(answer: str) -> tuple[set[str], set[str], set[date]]:
    """Paragraph ids, amendment numbers and dates the answer itself states (quotes removed)."""
    text = QUOTED.sub(" ", answer)
    paragraphs = {f"§{p}:{o}" if o else f"§{p}" for p, o in CITE.findall(text)}
    amendments = set(AMENDMENT.findall(text))
    return paragraphs, amendments, _dates_in(text)


def known_facts(rows: list[dict]) -> tuple[set[str], set[str], set[date], set[str]]:
    """What the graph actually handed to the model: provision ids, amendments, dates, and the
    paragraphs the retrieved LAW TEXT itself mentions ("okrem § 5 ods. 2 až 5 a § 241 až 250").
    Repeating what a retrieved provision says about another paragraph is grounded; citing a
    paragraph nobody handed over is not."""
    ids, amendments, dates, mentioned = set(), set(), set(), set()
    for r in rows:
        ids.add(r["id"])
        amendments.update(a for a in (r.get("amendments") or []) if a != "baseline")
        amendments.update(r.get("next_amendments") or [])
        # act numbers the retrieved law text itself mentions ("zákon č. 65/1965 Zb.") are grounded too
        for key in ("text", "previous", "next", "before", "after"):
            body = r.get(key) or ""
            amendments.update(AMENDMENT.findall(body))
            dates |= _dates_in(body)
            mentioned |= _paragraphs_in(body)
        for key in ("valid_from", "starts", "changed_on", "repealed_on"):
            if r.get(key):
                dates.add(_d(r[key]))
                dates.add(_d(r[key]) - timedelta(days=1))   # "do 31. 12. 2025" = day before the next version
        if r.get("valid_to"):
            dates.add(_d(r["valid_to"]))
            dates.add(_d(r["valid_to"]) - timedelta(days=1))
        if r.get("announced"):
            dates.add(_d(r["announced"]))
    return ids, amendments, dates, mentioned


def _matches(cite: str, retrieved: set[str]) -> bool:
    """'§1:2' must be retrieved exactly; a bare '§1' is fine if any subsection of § 1 was retrieved."""
    if cite in retrieved:
        return True
    if ":" not in cite:
        return any(r == cite or r.startswith(cite + ":") for r in retrieved)
    return cite.split(":")[0] in retrieved          # retrieved a paragraph without subsections


def check(answer: str, rows: list[dict], asked, today, horizon, question: str = "") -> list[dict]:
    """Returns [{"name", "ok", "detail"}]. An answer with no rows ("neviem") is checked for dates only.
    Paragraphs and dates named in the QUESTION are grounded too: "§ 119a ods. 3 is not in my data"
    repeats the question, it invents nothing."""
    c_ids, c_amend, c_dates = cited(answer)
    k_ids, k_amend, k_dates, mentioned = known_facts(rows)
    k_dates |= {_d(asked), _d(today)} | ({_d(horizon)} if horizon else set()) | _dates_in(question)
    mentioned |= _paragraphs_in(question)

    stray_ids = sorted(c for c in c_ids if not _matches(c, k_ids) and c not in mentioned
                       and c.split(":")[0] not in mentioned)
    stray_amend = sorted(c_amend - k_amend)
    stray_dates = sorted(c_dates - k_dates)
    return [
        {"name": "Citácie", "ok": not stray_ids,
         "detail": f"{len(c_ids)} citovaných, všetky nájdené v grafe" if not stray_ids
         else "necitované z grafu: " + ", ".join(stray_ids)},
        {"name": "Novely", "ok": not stray_amend,
         "detail": f"{len(c_amend)} spomenutých, všetky v nájdených verziách alebo ich texte" if not stray_amend
         else "nie sú v podkladoch: " + ", ".join(stray_amend)},
        {"name": "Dátumy", "ok": not stray_dates,
         "detail": f"{len(c_dates)} dátumov, všetky sú hranice verzií alebo dátum otázky" if not stray_dates
         else "dátumy mimo grafu: " + ", ".join(_sk(d) for d in stray_dates)},
    ]


# --- strict citations (used for NOISE) -----------------------------------------------------------
# A reference counts as a citation only in TEMPORA's citation form: "§ 62 ods. 2, účinné od …" or
# "…, zrušené od …". A paragraph mentioned in order to reject it ("§ 91 is about breaks, not cooking")
# is not something the answer relies on. Found with the kebab negative control, 7 Dec 2026.
WINDOW = 45                                   # characters after "§ N ods. M" in which "účinné" must appear
FORM = re.compile(r"\b(účinné|zrušené)\b", re.IGNORECASE)   # not "účinnosť": that is law text, not a citation
MORE = re.compile(r"\s*(a|až|,)\s*(\d+[a-z]?)\b(?!\.\s*\d)")          # "ods. 3 a 4", "ods. 1 až 3"
SENTENCE_END = re.compile(r"[.!?]\s+[A-ZÁČĎÉÍĽĹŇÓÔŔŠŤÚÝŽ]")


def strict_cited(answer: str) -> set[str]:
    """Paragraph ids the answer cites in the citation form (quotes removed, like the checker)."""
    text = QUOTED.sub(" ", answer)
    ids = set()
    for m in CITE.finditer(text):
        after = text[m.end():m.end() + WINDOW]
        end = SENTENCE_END.search(after)          # do not borrow "účinné" from the next sentence
        if FORM.search(after[:end.start() + 1] if end else after):
            p, o = m.group(1), m.group(2)
            ids.add(f"§{p}:{o}" if o else f"§{p}")
            more = MORE.match(text, m.end()) if o else None
            if more:                                    # "§ 119a ods. 3 a 4" cites ods. 4 too
                lo, hi = int(re.sub(r"\D", "", o)), int(re.sub(r"\D", "", more.group(2)))
                rng = range(lo + 1, hi + 1) if more.group(1) == "až" else [hi]
                ids.update(f"§{p}:{k}" for k in rng)
    return ids
