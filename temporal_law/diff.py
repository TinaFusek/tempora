"""Step 3 — compare two versions provision by provision.

Run:  python -m temporal_law.diff            (summary for every neighbouring pair of versions)
      python -m temporal_law.diff --show     (also prints the changed texts)

Texts are compared after normalisation. Without it, a different PDF line break, a typographic
quote or a footnote marker would show up as a "change" that no amendment ever made.
"""

import argparse
import difflib
import re
from collections import Counter

from .parse import Provision, load_parsed
from .versions import load_versions

UNCHANGED, CHANGED, NEW, REPEALED = "UNCHANGED", "CHANGED", "NEW", "REPEALED"

_QUOTES = str.maketrans({"„": '"', "“": '"', "”": '"', "‚": "'", "‘": "'", "’": "'",
                         "–": "-", "—": "-", " ": " "})
# Footnote markers glued to a word: "zákona5)" or "predpisov12a)". Letters like "a)" in
# lists are preceded by a space, so they are not touched.
_FOOTNOTE = re.compile(r"(?<=[^\s\d(§])\d+[a-z]?\)")


def normalize(text: str) -> str:
    text = text.translate(_QUOTES)
    text = _FOOTNOTE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def word_diff(old: str, new: str, context: int = 6) -> list[str]:
    """Only the parts that differ, word by word, with a few words of context around each.

    Printing the first 300 characters of both texts hides a change that sits later in a long
    paragraph; this shows exactly what was removed [-like this-] and added {+like this+}.
    """
    a, b = normalize(old).split(), normalize(new).split()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        before = " ".join(a[max(0, i1 - context):i1])
        after = " ".join(a[i2:i2 + context])
        removed = f"[-{' '.join(a[i1:i2])}-]" if i2 > i1 else ""
        added = f"{{+{' '.join(b[j1:j2])}+}}" if j2 > j1 else ""
        out.append(f"…{before} {removed} {added} {after}…".replace("  ", " "))
    return out


def in_force(provisions: list[Provision]) -> dict[str, Provision]:
    return {p.id: p for p in provisions if not p.repealed}


def compare(old: list[Provision], new: list[Provision]) -> dict[str, str]:
    a, b = in_force(old), in_force(new)
    result = {}
    for pid in a.keys() | b.keys():
        if pid not in b:
            result[pid] = REPEALED
        elif pid not in a:
            result[pid] = NEW
        elif normalize(a[pid].text) != normalize(b[pid].text):
            result[pid] = CHANGED
        else:
            result[pid] = UNCHANGED
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true", help="print texts of changed provisions")
    args = ap.parse_args()

    versions = load_versions()
    for prev, cur in zip(versions, versions[1:]):
        old, new = load_parsed(prev.stamp), load_parsed(cur.stamp)
        res = compare(old, new)
        counts = Counter(res.values())
        share = counts[UNCHANGED] / max(len(res), 1)
        print(f"{prev.effective_from} -> {cur.effective_from} ({cur.amendment}): "
              f"{dict(counts)}  unchanged {share:.0%}")
        if share < 0.9:
            print("  ! fewer than 90 % unchanged — suspicious, check the parser before trusting this")
        if args.show:
            a, b = in_force(old), in_force(new)
            for pid, status in sorted(res.items()):
                if status == UNCHANGED:
                    continue
                print(f"\n  [{status}] {pid}")
                if status == CHANGED:
                    for line in word_diff(a[pid].text, b[pid].text):
                        print(f"    {line}")
                elif pid in a:
                    print(f"    - {a[pid].text[:300]}")
                else:
                    print(f"    + {b[pid].text[:300]}")


if __name__ == "__main__":
    main()
