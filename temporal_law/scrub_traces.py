"""One-off clean-up: traces stored BEFORE crisis questions were hidden may still hold their text.
Runs the same help-line detection over every stored question and hides the text of those that match.
The path (which provisions were visited) stays, the words go.

    python -m temporal_law.scrub_traces            # show what would be hidden
    python -m temporal_law.scrub_traces --apply    # hide it
"""
import argparse

from neo4j import GraphDatabase

from .chat_app import HIDDEN
from .load_neo4j import AUTH, URI
from .support import level


def looks_personal(question: str | None, stopped: str | None) -> bool:
    # level() returns None for an ordinary question, not "none" (a bug here flagged all 44 traces)
    return stopped == "wellbeing" or level(question or "") is not None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="really hide the text (default: dry run)")
    args = ap.parse_args()
    with GraphDatabase.driver(URI, auth=AUTH) as d:
        rows = d.execute_query("MATCH (t:Trace) WHERE t.question <> $h "
                               "RETURN t.id AS id, t.question AS q, t.stopped AS stopped", h=HIDDEN).records
        hits = [r for r in rows if looks_personal(r["q"], r["stopped"])]
        print(f"{len(rows)} traces with visible text, {len(hits)} look personal:")
        for r in hits:
            print(f"  {r['id'][:8]}  {(r['q'] or '')[:60]}")
        if args.apply and hits:
            d.execute_query("UNWIND $ids AS i MATCH (t:Trace {id: i}) "
                            "SET t.question = $h, t.answer = $h, t.wellbeing = coalesce(t.wellbeing, 'hidden')",
                            ids=[r["id"] for r in hits], h=HIDDEN)
            print("hidden.")
        elif hits:
            print("dry run - nothing changed. Add --apply to hide them.")


if __name__ == "__main__":
    main()
