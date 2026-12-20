"""Reads data/versions.csv — the list of law versions you chose to work with."""

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class VersionMeta:
    effective_from: date        # the day this consolidated text starts to apply
    amendment: str              # amending act that produced it ("baseline" for the first snapshot)
    announced: date | None      # when that amending act was published (may be before effective_from)

    @property
    def stamp(self) -> str:
        """YYYYMMDD — the form Slov-Lex uses in file names and URLs."""
        return self.effective_from.strftime("%Y%m%d")


def load_versions(path: Path = DATA_DIR / "versions.csv") -> list[VersionMeta]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    rows = csv.DictReader(lines)
    versions = [
        VersionMeta(
            effective_from=date.fromisoformat(r["effective_from"].strip()),
            amendment=r["amendment"].strip(),
            announced=date.fromisoformat(r["announced"].strip()) if (r.get("announced") or "").strip() else None,
        )
        for r in rows
    ]
    if not versions:
        raise SystemExit(f"No versions in {path} — fill it in first (see the comments at the top).")
    return sorted(versions, key=lambda v: v.effective_from)
