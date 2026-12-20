"""Step 4a — turn a series of snapshots into provision version chains.

This is the heart of the temporal model, kept free of any database code so it can be tested.

Input:  N snapshots of the whole law (one per date).
Output: for each provision, a short chain of versions, each with [valid_from, valid_to).
        A provision that never changed has ONE version, not N copies.

Interval convention: valid_from is inclusive, valid_to is exclusive (the day the next version
starts). So "in force on day d" means  valid_from <= d < valid_to  (or valid_to is None).
"""

from dataclasses import dataclass
from datetime import date

from .diff import in_force, normalize
from .parse import Provision
from .versions import VersionMeta


@dataclass
class ProvisionVersion:
    provision_id: str
    paragraph: str
    subsection: str | None
    title: str | None
    text: str
    valid_from: date
    valid_to: date | None      # None = still in force as of the LAST snapshot we have
    created_by: str            # amendment that introduced this wording
    ended_by: str | None       # amendment that replaced or repealed it
    baseline: bool             # True = already existed in the first snapshot; its real start
                               # date is earlier than valid_from, which we simply don't know

    @property
    def uid(self) -> str:
        return f"{self.provision_id}@{self.valid_from.isoformat()}"


def build_timeline(snapshots: list[tuple[VersionMeta, list[Provision]]]) -> list[ProvisionVersion]:
    snapshots = sorted(snapshots, key=lambda s: s[0].effective_from)
    open_versions: dict[str, ProvisionVersion] = {}
    done: list[ProvisionVersion] = []

    for i, (meta, provisions) in enumerate(snapshots):
        present = in_force(provisions)

        # 1. Provisions that disappeared (or became "zrušený") -> close their open version.
        for pid in list(open_versions):
            if pid not in present:
                v = open_versions.pop(pid)
                v.valid_to, v.ended_by = meta.effective_from, meta.amendment
                done.append(v)

        # 2. New or changed provisions -> close the old version (if any), open a new one.
        for pid, p in present.items():
            current = open_versions.get(pid)
            if current and normalize(current.text) == normalize(p.text):
                continue  # unchanged: the existing version simply keeps going
            if current:
                current.valid_to, current.ended_by = meta.effective_from, meta.amendment
                done.append(current)
            open_versions[pid] = ProvisionVersion(
                provision_id=pid, paragraph=p.paragraph, subsection=p.subsection,
                title=p.title, text=p.text, valid_from=meta.effective_from, valid_to=None,
                created_by=meta.amendment, ended_by=None, baseline=(i == 0),
            )

    return done + list(open_versions.values())
