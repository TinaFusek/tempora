"""Re-count NOISE in saved eval results with a stricter notion of "cited". Offline: no Claude, no Neo4j.

Why: the first noise metric counted every "§ 91" in an answer as a citation. In N3 (kebab) the answer said
"the provisions § 91, § 141 and § 143 are about breaks, not cooking", i.e. it MENTIONED them to reject
them, and noise came out 0/16 instead of 16/16. Mentioning is not relying on.

Strict rule: a reference counts as a citation only in TEMPORA's citation form, i.e. followed within a short
window by "účinné" or "zrušené":  "§ 62 ods. 2, účinné od 1. 1. 2026 (novela 261/2025)".

    python -X utf8 -m temporal_law.rescore_noise              # every eval/results_*.csv
    python -X utf8 -m temporal_law.rescore_noise --detail     # plus each question where the two differ
"""

import argparse
import csv
from pathlib import Path

from .checker import CITE, QUOTED, strict_cited
from .eval_run import is_cited

EVAL_DIR = Path(__file__).resolve().parent.parent / "eval"
def lenient_cited(answer: str) -> set[str]:
    text = QUOTED.sub(" ", answer)
    return {f"§{p}:{o}" if o else f"§{p}" for p, o in CITE.findall(text)}


def noise(retrieved: list[str], cited_ids: set[str]) -> int:
    return sum(1 for r in retrieved if not is_cited(r, cited_ids))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--detail", action="store_true")
    args = ap.parse_args()

    files = sorted(EVAL_DIR.glob("results_*.csv"))
    if not files:
        print(f"No results_*.csv in {EVAL_DIR}")
        return
    print(f"{'file':52} {'retrieved':>9} {'old noise':>11} {'strict noise':>14}")
    for f in files:
        rows = list(csv.DictReader(f.open(encoding="utf-8-sig")))
        total = old = new = 0
        diffs = []
        for r in rows:
            retrieved = (r.get("retrieved_ids") or "").split()
            text = r.get("answer_text") or ""
            if not retrieved:
                continue
            o, n = noise(retrieved, lenient_cited(text)), noise(retrieved, strict_cited(text))
            total, old, new = total + len(retrieved), old + o, new + n
            if o != n:
                diffs.append((r.get("id"), o, n, len(retrieved)))
        pct = lambda x: f"{x}/{total} {100 * x // total if total else 0:>3}%"
        print(f"{f.name:52} {total:>9} {pct(old):>11} {pct(new):>14}")
        if args.detail:
            for qid, o, n, k in diffs:
                print(f"    {qid}: {o}/{k} -> {n}/{k}")


if __name__ == "__main__":
    main()
