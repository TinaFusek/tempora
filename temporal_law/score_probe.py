"""Measure BEFORE choosing a relevance threshold: what do the search scores look like for good questions
and for trap questions? No answer is generated; only the planner is called (one small call per question).

Why not just pick a number: a Lucene score depends on the words in the query, so "3.2" for the kebab and
"3.2" for the notice period do not mean the same thing. So we record several candidate signals and look
whether ANY of them separates the traps from the real questions:

  top1, top10        raw scores of the best and the 10th hit
  ratio              top1 / top10: does one provision stand out, or is it a flat field of weak matches?
  specific_hits      for each NON-generic search word, how many provisions contain it at all
  specific_matched   how many of the non-generic words match anything (kebab* should match nothing)

Only questions that go through full-text search are measured. Questions routed by paragraph number,
by "what changed" or "what is coming", or stopped at the knowledge horizon never reach this search,
so a threshold would not touch them anyway.

    python -X utf8 -m temporal_law.score_probe
"""

import argparse
import csv
import statistics
import re
from datetime import date, datetime
from pathlib import Path

import anthropic

from .chat_app import (GENERIC, SEARCH_ANY, api_key, expand_search, focus_search, make_plan, provisions_with,
                       run, search_terms as terms_of, soften_stems)
from .eval_run import EVAL_DIR, wait_for_neo4j


def probe(question: str, client, boost: str = "first") -> dict:
    today = date.today().isoformat()
    plan = make_plan(client, question, today)
    route = ("changes" if plan["kind"] == "changes" else "upcoming" if plan["kind"] == "upcoming"
             else "paragraph" if plan.get("paragraphs") else "fulltext")
    row = {"route": route, "search": plan.get("search", ""), "planner": plan.get("planner", "?"),
           "fallback_reason": plan.get("fallback_reason", "")}
    if route != "fulltext":
        return row
    plan["search"] = soften_stems(expand_search(plan["search"], question))
    row["search"] = plan["search"]
    terms, focus = focus_search(re.sub(r"\s+AND\s+", " OR ", plan["search"]),
                                provisions_with if boost == "rarest" else None)
    row["focus"] = focus or ""
    hits = run(SEARCH_ANY, q=f"title:({terms})^1.5 OR text:({terms})")
    scores = [h["score"] for h in hits]
    top1 = scores[0] if scores else 0.0
    top10 = scores[9] if len(scores) >= 10 else (scores[-1] if scores else 0.0)
    specific = [t for t in terms_of(plan["search"]) if t.lower() not in GENERIC]
    counts = {t: provisions_with(t) for t in specific}
    row.update(top1=round(top1, 2), top10=round(top10, 2),
               ratio=round(top1 / top10, 2) if top10 else 0.0, n_hits=len(hits),
               specific_hits="; ".join(f"{t}={n}" for t, n in counts.items()),
               specific_matched=f"{sum(1 for n in counts.values() if n)}/{len(counts)}")
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma-separated question ids, e.g. P11,N6")
    ap.add_argument("--repeat", type=int, default=1, help="ask each question N times: scores vary with "
                                                          "the words the planner picks")
    ap.add_argument("--boost", choices=["first", "rarest"], default="first",
                    help="which word gets the x3 weight: the planner's first real word (app) or the rarest "
                         "in the law (tested 13 Dec 2026 and rejected)")
    args = ap.parse_args()
    if not wait_for_neo4j():
        return
    client = anthropic.Anthropic(api_key=api_key())
    questions = list(csv.DictReader((EVAL_DIR / "questions.csv").open(encoding="utf-8-sig")))
    if args.only:
        wanted = {x.strip() for x in args.only.split(",")}
        questions = [q for q in questions if q["id"] in wanted]
    questions = [q for q in questions for _ in range(args.repeat)]
    out = []
    print(f"{'id':4} {'type':5} {'route':10} {'top1':>6} {'top10':>6} {'ratio':>6} {'spec':>5}  specific words")
    for q in questions:
        r = {"id": q["id"], "type": q.get("type", ""), **probe(q["question"], client, args.boost)}
        out.append(r)
        if r["route"] == "fulltext":
            print(f"{r['id']:4} {r['type'][:5]:5} {r['route']:10} {r['top1']:>6} {r['top10']:>6} "
                  f"{r['ratio']:>6} {r['specific_matched']:>5}  {r['specific_hits']}  -> x3 {r['focus'] or '-'}")
        else:
            print(f"{r['id']:4} {r['type'][:5]:5} {r['route']:10}   (does not use full-text search)")
    fell = [r for r in out if r.get("planner") == "keywords"]
    if fell:
        print(f"\n!!! {len(fell)}/{len(out)} questions used the KEYWORD FALLBACK, not the planner."
              f"\n!!! These scores do not describe the app. First reason: {fell[0]['fallback_reason'][:300]}")
    if args.repeat > 1:
        print("\nSpread per question (top1):")
        for qid in dict.fromkeys(r["id"] for r in out):
            vals = [r["top1"] for r in out if r["id"] == qid and "top1" in r]
            if vals:
                print(f"  {qid:4} min {min(vals)}  median {statistics.median(vals)}  max {max(vals)}  (n={len(vals)})")
    path = EVAL_DIR / f"probe_{datetime.now():%Y%m%d_%H%M}.csv"
    keys = sorted({k for r in out for k in r}, key=lambda k: list(out[0]).index(k) if k in out[0] else 99)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(out)
    print(f"\nSaved: {path.name}")


if __name__ == "__main__":
    main()
