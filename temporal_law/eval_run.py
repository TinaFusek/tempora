"""Step 10 — run the whole gold standard at once and score it.

Run:  python -m temporal_law.eval_run                 (all questions in eval/questions.csv)
      python -m temporal_law.eval_run --label before  (the label goes into the results file name)

Three scores per question, each answering a different question:
  RETRIEVAL  did the graph return the provision the gold answer rests on?  (recall of the "R")
  ANSWER     does the answer contain the key fact?        (a cheap proxy; you still read the answers)
  CHECKER    did the path checker pass it?                (faithfulness: nothing invented)
Plus NOISE: how many retrieved provisions the answer never cited.

Every run is saved to eval/results_<label>_<time>.csv, so "before" and "after" can be compared.
"""

import argparse
import csv
import sys
import json
import re
from datetime import datetime
from pathlib import Path

import time

import anthropic
from neo4j import GraphDatabase

from .load_neo4j import AUTH, URI

from .chat_app import answer, api_key
from .checker import check, cited, strict_cited

EVAL_DIR = Path(__file__).resolve().parent.parent / "eval"


def hit(expected: str, retrieved: set[str]) -> bool | None:
    """'§1:2' must be retrieved exactly; '§62' is hit by any subsection of § 62. Empty = no expectation.
    'A|B' = either is enough (when the law answers the question in more than one place)."""
    if not expected:
        return None
    if "|" in expected:
        return any(hit(e.strip(), retrieved) for e in expected.split("|"))
    if ":" in expected:
        return expected in retrieved
    return any(r == expected or r.startswith(expected + ":") for r in retrieved)


def is_cited(retrieved_id: str, cited_ids: set[str]) -> bool:
    """'§62:1' counts as cited by '§62:1' or by a bare '§62'; a whole '§82' by '§82' or '§82:…'."""
    para = retrieved_id.split(":")[0]
    return any(c == retrieved_id or c == para or c.split(":")[0] == retrieved_id for c in cited_ids)


def contains(text: str, must: str) -> bool:
    """'1. 4. 2002|1. apríla 2002' passes if any alternative appears (case-insensitive).
    An alternative starting with ^ must open the answer as a whole word: '^Nie' matches "Nie, ..."
    but not "Nie je mi známe" or "Nepoznám": a yes/no answer is judged by its first word."""
    norm = re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip().lower()
    for alt in (a.strip().lower() for a in must.split("|") if a.strip()):
        if alt.startswith("^"):
            if re.match(re.escape(alt[1:]) + r"\b(?!\s+je\s+mi\s+známe)", norm):
                return True
        elif alt in norm:
            return True
    return False


NO_CREDIT = "credit balance is too low"


def stop_for_credit(where: str) -> None:
    """13 Dec 2026: the API credit ran out mid-run; the planner quietly fell back to keywords and the rest
    of the run produced numbers that looked real but were not. A run like that must stop, not continue."""
    print(f"\n\nSTOPPED: the Anthropic API credit ran out ({where}). The results of this run are not valid, "
          "so nothing was saved. Top up the credit and run it again.")
    sys.exit(2)


def wait_for_neo4j(timeout: int = 90) -> bool:
    """Check the database BEFORE spending any model calls. A container that was just started answers
    with "incomplete handshake" for a while, so keep trying for up to `timeout` seconds."""
    deadline = time.time() + timeout
    while True:
        try:
            with GraphDatabase.driver(URI, auth=AUTH) as d:
                d.verify_connectivity()
            return True
        except Exception as e:
            if time.time() > deadline:
                print(f"Neo4j is not reachable at {URI}: {type(e).__name__}.\n"
                      "If it says Unauthorized/AuthError: NEO4J_PASSWORD is missing or wrong in secrets.json.\n"
                      "Start Docker Desktop, run `docker compose up -d`, wait until http://localhost:7474 loads, "
                      "then run the eval again. No model calls were made.")
                return False
            print("waiting for Neo4j …", flush=True)
            time.sleep(5)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--only", default="", help="comma-separated question ids, e.g. P1,N3")
    args = ap.parse_args()
    if not wait_for_neo4j():
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key())
    questions = list(csv.DictReader((EVAL_DIR / "questions.csv").open(encoding="utf-8-sig")))
    if args.only:
        wanted = {x.strip() for x in args.only.split(",")}
        questions = [q for q in questions if q["id"] in wanted]
    results = []

    for q in questions:
        print(f"{q['id']} … ", end="", flush=True)
        try:
            text, trace = answer(q["question"], client)
        except Exception as e:
            if NO_CREDIT in str(e):
                stop_for_credit(q["id"])
            print(f"ERROR {e}")
            results.append({"id": q["id"], "error": str(e)})
            continue
        if NO_CREDIT in str((trace.get("plan") or {}).get("fallback_reason", "")):
            stop_for_credit(q["id"] + ", planner")
        rows = trace.get("rows") or []
        retrieved = {r["id"] for r in rows}
        checks = check(text, rows, trace["asked"], trace["today"], trace["first"], question=q["question"])
        cited_ids = strict_cited(text)   # citation FORM only: a mention to reject is not reliance
        noise = sum(1 for r in retrieved if not is_cited(r, cited_ids))
        res = {
            "id": q["id"],
            "retrieval": hit(q["expected"], retrieved),
            "answer": contains(text, q["must_contain"]),
            "checker": all(c["ok"] for c in checks),
            "retrieved": len(retrieved),
            "retrieved_ids": " ".join(r["id"] for r in rows),
            "stop_reason": trace.get("stop_reason"),
            "top_score": trace.get("top_score"), "zone": ("stop" if trace.get("stopped") == "irrelevant" else "grey" if trace.get("weak_match") else "clear" if "top_score" in trace else ""),
            "plan": json.dumps(trace.get("plan"), ensure_ascii=False),
            "noise": noise,
            "failed_checks": ";".join(c["name"] for c in checks if not c["ok"]),
            "question": q["question"],
            "answer_text": text.replace("\n", " "),
        }
        results.append(res)
        mark = lambda v: "—" if v is None else ("✓" if v else "✗")
        cut = "" if res["stop_reason"] in (None, "end_turn") else f"  ⚠ stop: {res['stop_reason']}"
        cut += f"  [{res['zone']} {res['top_score']}]" if res["zone"] else ""
        plan = trace.get("plan") or {}
        cut += f"  [planner: {plan.get('planner', '?')}]"
        if plan.get("scope") not in (None, "labour_code"):
            cut += f"  [scope: {plan['scope']}]"
        if plan.get("fallback_reason"):
            cut += f"\n      ↳ {plan['fallback_reason']}"
        print(f"retrieval {mark(res['retrieval'])}  answer {mark(res['answer'])}  "
              f"checker {mark(res['checker'])}  noise {noise}/{len(retrieved)}{cut}")

    scored = [r for r in results if "error" not in r]
    def share(key):
        vals = [r[key] for r in scored if r[key] is not None]
        return f"{sum(vals)}/{len(vals)}"
    total_ret = sum(r["retrieved"] for r in scored) or 1
    print(f"\nRETRIEVAL {share('retrieval')}   ANSWER {share('answer')}   CHECKER {share('checker')}   "
          f"NOISE {sum(r['noise'] for r in scored)}/{total_ret} retrieved provisions never cited (strict: citation form only)")

    out = EVAL_DIR / f"results_{args.label}_{datetime.now():%Y%m%d_%H%M}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in results for k in r}))
        w.writeheader()
        w.writerows(results)
    print(f"Saved: {out.name}")


if __name__ == "__main__":
    main()
