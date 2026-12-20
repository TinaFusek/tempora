"""Step 5 — the three temporal questions, as Cypher.

Run examples:
  python -m temporal_law.query as-of "§ 63" 2024-03-01
  python -m temporal_law.query changes 2023-01-01 2025-01-01
  python -m temporal_law.query upcoming --today 2026-11-13

Every query takes the date as a PARAMETER. That is the whole idea: the same question
asked on different days gets different, correct answers.
"""

import argparse
from datetime import date

from neo4j import GraphDatabase

from .load_neo4j import AUTH, URI

# 1. What was in force on day $d?  valid_from inclusive, valid_to exclusive.
AS_OF = """
MATCH (p:Provision {paragraph: $paragraph})-[:HAS_VERSION]->(v:Version)
WHERE v.valid_from <= date($d) AND (v.valid_to IS NULL OR v.valid_to > date($d))
OPTIONAL MATCH (a:Amendment)-[:CREATED]->(v)
WITH p, v, collect(a.id) AS amendments
RETURN p.id AS id, v.text AS text, v.valid_from AS valid_from, v.valid_to AS valid_to,
       v.baseline AS baseline, amendments
ORDER BY p.subsection
"""

# 2. What changed between $d1 (exclusive) and $d2 (inclusive)?
#    NEW / CHANGED come from versions that STARTED in the window;
#    REPEALED from versions that ENDED in the window with no successor.
CHANGES = """
MATCH (a:Amendment)-[:CREATED]->(v:Version)<-[:HAS_VERSION]-(p:Provision)
WHERE NOT v.baseline AND v.valid_from > date($d1) AND v.valid_from <= date($d2)
WITH p, v, collect(a.id) AS amendments
OPTIONAL MATCH (p)-[:HAS_VERSION]->(prev:Version) WHERE prev.valid_to = v.valid_from
RETURN p.id AS id, CASE WHEN prev IS NULL THEN 'NEW' ELSE 'CHANGED' END AS status,
       v.valid_from AS changed_on, amendments, prev.text AS before, v.text AS after
UNION
MATCH (a:Amendment)-[:ENDED]->(v:Version)<-[:HAS_VERSION]-(p:Provision)
WHERE v.valid_to > date($d1) AND v.valid_to <= date($d2)
  AND NOT EXISTS { (p)-[:HAS_VERSION]->(n:Version) WHERE n.valid_from = v.valid_to }
WITH p, v, collect(a.id) AS amendments
RETURN p.id AS id, 'REPEALED' AS status, v.valid_to AS changed_on, amendments,
       v.text AS before, null AS after
"""

# 3. What do we already know is coming? Versions starting after $today whose amendment is
#    already published. This is the case a plain RAG cannot express at all: the text exists
#    and is official, but it is NOT the law yet.
UPCOMING = """
MATCH (a:Amendment)-[:CREATED]->(v:Version)<-[:HAS_VERSION]-(p:Provision)
WHERE v.valid_from > date($today) AND (a.announced IS NULL OR a.announced <= date($today))
WITH p, v, collect(a.id) AS amendments, max(a.announced) AS announced
RETURN p.id AS id, v.valid_from AS starts, amendments, announced, v.text AS text
ORDER BY starts, id
"""


def run(query: str, **params):
    with GraphDatabase.driver(URI, auth=AUTH) as driver:
        records, _, _ = driver.execute_query(query, **params)
        return [r.data() for r in records]


def _short(text: str | None, n: int = 200) -> str:
    return "" if text is None else (text if len(text) <= n else text[:n] + "…")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("as-of"); a.add_argument("paragraph"); a.add_argument("date")
    c = sub.add_parser("changes"); c.add_argument("d1"); c.add_argument("d2")
    u = sub.add_parser("upcoming"); u.add_argument("--today", default=date.today().isoformat())
    args = ap.parse_args()

    if args.cmd == "as-of":
        rows = run(AS_OF, paragraph=args.paragraph, d=args.date)
        if not rows:
            print(f"{args.paragraph} was not in force on {args.date} (or is outside the downloaded range).")
        for r in rows:
            since = f"at least since {r['valid_from']}" if r["baseline"] else f"since {r['valid_from']} ({', '.join(r['amendments'])})"
            print(f"[{r['id']}] in force {since}, until {r['valid_to'] or 'latest snapshot'}\n  {_short(r['text'], 400)}\n")
    elif args.cmd == "changes":
        for r in run(CHANGES, d1=args.d1, d2=args.d2):
            print(f"[{r['status']}] {r['id']} on {r['changed_on']} by {', '.join(r['amendments'])}")
            if r["before"]:
                print(f"   - {_short(r['before'])}")
            if r["after"]:
                print(f"   + {_short(r['after'])}")
    else:
        rows = run(UPCOMING, today=args.today)
        if not rows:
            print("Nothing upcoming in the downloaded versions.")
        for r in rows:
            print(f"{r['id']} from {r['starts']} ({', '.join(r['amendments'])}, published {r['announced'] or '?'})\n  {_short(r['text'])}\n")


if __name__ == "__main__":
    main()
