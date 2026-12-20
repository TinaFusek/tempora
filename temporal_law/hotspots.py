"""Step 8 — hotspots: which paragraphs are the heart of the law, and does that change over time?

The Labour Code refers to itself all the time ("podľa § 62", "v § 81"). Every such reference is an
edge between paragraphs. PageRank on that graph scores a paragraph high when many paragraphs point
to it, and higher still when important paragraphs do.

The twist: references live on VERSIONS. An amendment that rewrites § 119a removes or adds edges.
So we compute PageRank on the law as it stood on a given day, and compare two days.

Run:  python -m temporal_law.hotspots load                   (extract references into the graph, once)
      python -m temporal_law.hotspots top 2026-02-01         (top 10 paragraphs on that day)
      python -m temporal_law.hotspots compare 2025-12-01 2026-12-02

Graph additions:
  (:Paragraph {label: "§ 62"})<-[:IN_PARAGRAPH]-(:Provision)
  (:Version)-[:REFERS_TO]->(:Paragraph)
"""

import argparse
import re

# "§ 62", "§ 62 ods. 1", "§ 62a" — also the second number in "§ 246 až 248" and lists "§ 182 a 185"
REF = re.compile(r"§§?\s*(\d+[a-z]{0,2})((?:\s*(?:,|a|až|alebo)\s*\d+[a-z]{0,2}\b)*)")
MORE = re.compile(r"\d+[a-z]{0,2}\b")
# A reference followed by "zákona č. …", "Zákonníka práce" (the 1965 one) or "… Zb." points to
# ANOTHER law, not to this one: "§ 5 zákona č. 461/2003 Z. z.".
EXTERNAL = re.compile(
    r"^\s*(ods\.\s*\d+\w*\s*)?(písm\.\s*\w+\)\s*)?((prvej|druhej|tretej|poslednej)\s+vety\s*)?"
    r"(zákona|Zákonníka|Obchodného|Občianskeho|Trestného|nariadenia|vyhlášky|Zb\.)")


def extract_refs(text: str, own: str | None = None) -> set[str]:
    """Paragraph labels this text refers to, within this law. `own` (e.g. "§ 62") is left out."""
    refs = set()
    for m in REF.finditer(text):
        if EXTERNAL.match(text[m.end():m.end() + 60]):
            continue
        nums = [m.group(1)] + MORE.findall(m.group(2) or "")
        refs.update(f"§ {n}" for n in nums)
    refs.discard(own)
    return refs


LOAD = """
UNWIND $rows AS r
MATCH (p:Provision {id: r.provision})
MERGE (g:Paragraph {label: p.paragraph})
MERGE (p)-[:IN_PARAGRAPH]->(g)
WITH r
MATCH (v:Version {uid: r.uid})
UNWIND r.refs AS label
MERGE (t:Paragraph {label: label})
MERGE (v)-[:REFERS_TO]->(t)
"""

VERSIONS = """
MATCH (p:Provision)-[:HAS_VERSION]->(v:Version)
RETURN p.id AS provision, p.paragraph AS paragraph, v.uid AS uid, v.text AS text
"""

# Cypher projection: only the references of versions in force on day $d
PROJECT = """
MATCH (src:Paragraph)<-[:IN_PARAGRAPH]-(:Provision)-[:HAS_VERSION]->(v:Version)-[:REFERS_TO]->(dst:Paragraph)
WHERE v.valid_from <= date($d) AND (v.valid_to IS NULL OR v.valid_to > date($d)) AND src <> dst
WITH gds.graph.project($name, src, dst) AS g
RETURN g.nodeCount AS nodes, g.relationshipCount AS edges
"""

PAGERANK = """
CALL gds.pageRank.stream($name)
YIELD nodeId, score
RETURN gds.util.asNode(nodeId).label AS paragraph, score
ORDER BY score DESC
"""


def _driver():
    from neo4j import GraphDatabase
    from .load_neo4j import AUTH, URI
    return GraphDatabase.driver(URI, auth=AUTH)


def load() -> None:
    with _driver() as d:
        records, _, _ = d.execute_query(VERSIONS)
        rows = [{"provision": r["provision"], "uid": r["uid"],
                 "refs": sorted(extract_refs(r["text"], own=r["paragraph"]))} for r in records]
        for i in range(0, len(rows), 500):
            d.execute_query(LOAD, rows=rows[i:i + 500])
    print(f"Versions scanned: {len(rows)}, references found: {sum(len(r['refs']) for r in rows)}")


def pagerank_on(day: str) -> tuple[dict, list[dict]]:
    name = f"refs_{day.replace('-', '')}"
    with _driver() as d:
        d.execute_query("CALL gds.graph.drop($name, false) YIELD graphName RETURN graphName", name=name)
        info, _, _ = d.execute_query(PROJECT, d=day, name=name)
        scores, _, _ = d.execute_query(PAGERANK, name=name)
        d.execute_query("CALL gds.graph.drop($name, false) YIELD graphName RETURN graphName", name=name)
    return info[0].data(), [s.data() for s in scores]


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("load")
    t = sub.add_parser("top"); t.add_argument("day"); t.add_argument("-n", type=int, default=10)
    c = sub.add_parser("compare"); c.add_argument("d1"); c.add_argument("d2"); c.add_argument("-n", type=int, default=10)
    args = ap.parse_args()

    if args.cmd == "load":
        load()
    elif args.cmd == "top":
        info, scores = pagerank_on(args.day)
        print(f"Law on {args.day}: {info['nodes']} paragraphs, {info['edges']} references\n")
        for i, s in enumerate(scores[:args.n], 1):
            print(f"{i:>2}. {s['paragraph']:<8} {s['score']:.3f}")
    else:
        _, a = pagerank_on(args.d1)
        _, b = pagerank_on(args.d2)
        rank_a = {s["paragraph"]: i for i, s in enumerate(a, 1)}
        score_a = {s["paragraph"]: s["score"] for s in a}
        print(f"{'':>3} {'paragraph':<9} {'rank ' + args.d1:>16} {'rank ' + args.d2:>16}  score change")
        for i, s in enumerate(b[:args.n], 1):
            p = s["paragraph"]
            before = rank_a.get(p, "—")
            delta = s["score"] - score_a.get(p, 0.0)
            print(f"{i:>3} {p:<9} {before!s:>16} {i:>16}  {delta:+.3f}")


if __name__ == "__main__":
    main()
