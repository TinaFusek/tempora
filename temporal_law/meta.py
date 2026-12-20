"""Step 9 — meta questions: TEMPORA looks at its own traces.

Every answer in the chat is stored as (:Trace)-[:VISITED]->(:Version) with the checker's verdict.
These queries ask about the agent's behaviour, not about the law.

Run:  python -m temporal_law.meta
"""

from zoneinfo import ZoneInfo

from neo4j import GraphDatabase

from .load_neo4j import AUTH, URI

QUESTIONS = [
    ("Koľko otázok TEMPORA dostala a koľko prešlo kontrolou?",
     """MATCH (t:Trace)
        RETURN count(t) AS otazky, sum(CASE WHEN t.passed THEN 1 ELSE 0 END) AS presli_kontrolou,
               sum(CASE WHEN t.stopped = 'horizon' THEN 1 ELSE 0 END) AS zastavene_na_hranici,
               sum(CASE WHEN t.stopped = 'empty' THEN 1 ELSE 0 END) AS nic_nenaslo"""),
    ("Aké typy otázok prichádzajú?",
     """MATCH (t:Trace) RETURN t.kind AS typ, count(*) AS pocet ORDER BY pocet DESC"""),
    ("Ktoré paragrafy TEMPORA navštevuje najčastejšie?",
     """MATCH (t:Trace)-[:VISITED]->(:Version)<-[:HAS_VERSION]-(p:Provision)
        RETURN p.paragraph AS paragraf, count(DISTINCT t) AS v_kolkych_otazkach, count(*) AS navstevy
        ORDER BY v_kolkych_otazkach DESC, navstevy DESC LIMIT 10"""),
    ("Ktoré paragrafy vyhľadávanie ťahá ako šum? (navštívené, ale v odpovedi necitované)",
     """MATCH (t:Trace)-[:VISITED]->(v:Version)<-[:HAS_VERSION]-(p:Provision)
        WHERE NOT (t)-[:CITED]->(v)
        RETURN p.paragraph AS paragraf, count(*) AS krat_necitovane ORDER BY krat_necitovane DESC LIMIT 10"""),
    ("Aký podiel navštívených ustanovení odpoveď naozaj cituje?",
     """MATCH (t:Trace)-[r:VISITED]->(v:Version)
        RETURN count(r) AS navstivene, sum(CASE WHEN (t)-[:CITED]->(v) THEN 1 ELSE 0 END) AS citovane"""),
    ("Navštevuje TEMPORA aj hotspoty zákona? (paragrafy s najviac odkazmi)",
     """MATCH (g:Paragraph)<-[ref:REFERS_TO]-()
        WITH g, count(ref) AS odkazy ORDER BY odkazy DESC LIMIT 10
        OPTIONAL MATCH (t:Trace)-[:VISITED]->(:Version)<-[:HAS_VERSION]-(:Provision)-[:IN_PARAGRAPH]->(g)
        RETURN g.label AS hotspot, odkazy, count(DISTINCT t) AS navstivene_v_otazkach
        ORDER BY odkazy DESC"""),
    ("Ktoré odpovede neprešli kontrolou a prečo?",
     """MATCH (t:Trace) WHERE NOT t.passed AND t.stopped = ''
        RETURN t.created_at AS kedy, t.question AS otazka, t.failed_checks AS co_zlyhalo
        ORDER BY kedy DESC LIMIT 10"""),
]


LOCAL = ZoneInfo("Europe/Bratislava")


def _fmt(v) -> str:
    if hasattr(v, "to_native") and hasattr(v, "tzinfo"):     # a Neo4j DateTime, stored in UTC
        return v.to_native().astimezone(LOCAL).strftime("%Y-%m-%d %H:%M")
    if hasattr(v, "iso_format"):
        return v.iso_format()[:16].replace("T", " ")
    if isinstance(v, list):
        return ", ".join(map(str, v))
    return str(v)


def main() -> None:
    with GraphDatabase.driver(URI, auth=AUTH) as d:
        for question, cypher in QUESTIONS:
            records, _, keys = d.execute_query(cypher)   # EagerResult = (records, summary, keys)
            print(f"\n■ {question}")
            if not records:
                print("  (zatiaľ žiadne údaje)")
                continue
            print("  " + " | ".join(keys))
            for r in records:
                print("  " + " | ".join(_fmt(r[k]) for k in keys))


if __name__ == "__main__":
    main()
