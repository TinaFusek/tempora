"""Step 4b — write the timeline into Neo4j.

Run:  docker compose up -d
      python -m temporal_law.load_neo4j

Graph model:
  (:Law {id})-[:HAS_PROVISION]->(:Provision {id, paragraph, subsection})
  (:Provision)-[:HAS_VERSION]->(:Version {uid, text, title, valid_from, valid_to, baseline})
  (:Amendment {id, announced, effective_dates})-[:CREATED]->(:Version)
  (:Amendment)-[:ENDED]->(:Version)

An Amendment is known from `announced` (published in the Collection), but it starts to apply
on the `valid_from` of the versions it CREATED. One amendment can take effect in stages on
several dates (e.g. 210/2003 appears in several rows of the Slov-Lex history), so the
effective date belongs to the Version, and the Amendment only lists all of them. Between those two days the law
"is" one thing and "will be" another — the graph has to be able to say both.

Everything uses MERGE, so re-running the loader is safe.
"""

import json
import os
from pathlib import Path

from neo4j import GraphDatabase

from . import LAW_ID
from .parse import load_parsed
from .timeline import build_timeline
from .versions import load_versions

URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
SECRETS_FILE = Path(__file__).resolve().parent.parent / "secrets.json"


def secret(name: str) -> str | None:
    """secrets.json in the project root first (any letter case), environment variable second."""
    if SECRETS_FILE.exists():
        data = json.loads(SECRETS_FILE.read_text(encoding="utf-8-sig"))
        value = next((v for k, v in data.items() if k.lower() == name.lower()), None)
        if value:
            return value
    return os.getenv(name)


# no password in the code: put "NEO4J_PASSWORD" into secrets.json (start.ps1 passes it to Docker too)
AUTH = (secret("NEO4J_USER") or "neo4j", secret("NEO4J_PASSWORD") or "")

SCHEMA = [
    "CREATE CONSTRAINT law_id IF NOT EXISTS FOR (n:Law) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT provision_id IF NOT EXISTS FOR (n:Provision) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT version_uid IF NOT EXISTS FOR (n:Version) REQUIRE n.uid IS UNIQUE",
    "CREATE CONSTRAINT amendment_id IF NOT EXISTS FOR (n:Amendment) REQUIRE n.id IS UNIQUE",
    "CREATE INDEX version_from IF NOT EXISTS FOR (n:Version) ON (n.valid_from)",
]

LOAD_AMENDMENTS = """
UNWIND $rows AS r
MERGE (a:Amendment {id: r.id})
SET a.announced = coalesce(a.announced, CASE WHEN r.announced IS NULL THEN null ELSE date(r.announced) END),
    a.effective_dates = CASE WHEN date(r.effective_from) IN coalesce(a.effective_dates, [])
                             THEN a.effective_dates
                             ELSE coalesce(a.effective_dates, []) + date(r.effective_from) END
"""

LOAD_VERSIONS = """
UNWIND $rows AS r
MERGE (law:Law {id: $law})
MERGE (p:Provision {id: r.provision_id})
  SET p.paragraph = r.paragraph, p.subsection = r.subsection
MERGE (law)-[:HAS_PROVISION]->(p)
MERGE (v:Version {uid: r.uid})
  SET v.text = r.text, v.title = r.title, v.baseline = r.baseline,
      v.valid_from = date(r.valid_from),
      v.valid_to = CASE WHEN r.valid_to IS NULL THEN null ELSE date(r.valid_to) END
MERGE (p)-[:HAS_VERSION]->(v)
WITH v, r
UNWIND split(r.created_by, ';') AS cid
MATCH (c:Amendment {id: trim(cid)})
MERGE (c)-[:CREATED]->(v)
WITH DISTINCT v, r
UNWIND CASE WHEN r.ended_by IS NULL THEN [] ELSE split(r.ended_by, ';') END AS eid
MATCH (e:Amendment {id: trim(eid)})
MERGE (e)-[:ENDED]->(v)
"""


def main() -> None:
    versions = load_versions()
    snapshots = [(v, load_parsed(v.stamp)) for v in versions]
    timeline = build_timeline(snapshots)

    # A row like "210/2003;461/2003" means two amendments took effect on the same day.
    amendments = [{"id": a.strip(), "effective_from": v.effective_from.isoformat(),
                   "announced": v.announced.isoformat() if v.announced else None}
                  for v in versions for a in v.amendment.split(";")]
    rows = [{
        "uid": t.uid, "provision_id": t.provision_id, "paragraph": t.paragraph,
        "subsection": t.subsection, "title": t.title, "text": t.text,
        "valid_from": t.valid_from.isoformat(),
        "valid_to": t.valid_to.isoformat() if t.valid_to else None,
        "created_by": t.created_by, "ended_by": t.ended_by, "baseline": t.baseline,
    } for t in timeline]

    with GraphDatabase.driver(URI, auth=AUTH) as driver:
        driver.verify_connectivity()
        for stmt in SCHEMA:
            driver.execute_query(stmt)
        driver.execute_query(LOAD_AMENDMENTS, rows=amendments)
        for i in range(0, len(rows), 500):
            driver.execute_query(LOAD_VERSIONS, rows=rows[i:i + 500], law=LAW_ID)

    provisions = len({t.provision_id for t in timeline})
    print(f"Loaded {provisions} provisions, {len(timeline)} versions, {len({a['id'] for a in amendments})} amendments.")
    print(f"That is {len(timeline) / max(provisions, 1):.2f} versions per provision "
          f"instead of {len(versions)} full copies.")


if __name__ == "__main__":
    main()
