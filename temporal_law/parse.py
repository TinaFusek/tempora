"""Step 2 — cut the plain text of one version into provisions (§ + subsection).

Run:  python -m temporal_law.parse        (parses every downloaded .txt, writes data/parsed/*.json)

The key design decision is the provision ID. It is built from the paragraph and subsection
NUMBERS ("§63:2"), never from position in the text. Amendments insert paragraphs like § 63a;
a position-based ID would shift every provision after the insertion and the diff in step 3
would report hundreds of fake changes.
"""

import json
import re
import unicodedata
from dataclasses import asdict, dataclass

from . import LAW_NUMBER, LAW_YEAR
from .versions import DATA_DIR, load_versions

PARSED_DIR = DATA_DIR / "parsed"

# "§ 63" or "§ 63a" alone on a line starts a paragraph. Requiring the whole line avoids
# matching cross-references like "podľa § 63 ods. 2" that happen to wrap onto a new line.
PARA_RE = re.compile(r"^§\s*(\d+[a-z]{0,2})\s*$")
# "Čl. 1" — the Labour Code opens with articles of basic principles before § 1.
ARTICLE_RE = re.compile(r"^Čl\.\s*(\d+[a-z]?)\s*$")
# "(1) text..." starts a subsection.
SUBSEC_RE = re.compile(r"^\((\d+[a-z]?)\)\s*(.*)$")
# Structural headings ("PRVÁ ČASŤ", "Druhá hlava", "Tretí diel") — not part of any provision.
STRUCTURE_RE = re.compile(r"^\S+\s+(časť|hlava|diel|oddiel)$", re.IGNORECASE)
# Annexes are skipped in this version of the project.
# No \b here: the PDF text reads "Prílohač. 1", and \b never matches between two letters.
STOP_RE = re.compile(r"^(Príloha|PRÍLOHA)(\s|č|Č|$)")
# Repeated page furniture from the PDF.
NOISE_RES = [re.compile(p) for p in (
    r"^ZBIERKA ZÁKONOV$",
    r"^SLOVENSKEJ REPUBLIKY$",
    r"^Ročník \d{4}$",
    r"^Vyhlásené:",
    r"^Časová verzia predpisu",
    r"^Obsah tohto dokumentu",
    r"^Strana \d+",
    r"^\d+/\d{4} Z\. z\.$",
    r"^\d{1,4}$",               # bare page numbers
)]
# The PDF page footer ("311/2001 Z. z. Zbierka zákonov Slovenskej republiky Strana 81") is often
# extracted in the MIDDLE of a sentence, not on its own line. Page breaks fall in different places
# in different versions, so if we leave it in, the diff reports changes no amendment ever made.
FOOTER_RE = re.compile(r"\d+/\d{4}\s*Z\.\s*z\.\s*Zbierka zákonov Slovenskej republiky\s*Strana\s*\d+")
# Annexes start with "Príloha č. 1", sometimes glued to the end of the last paragraph.
ANNEX_RE = re.compile(r"\s*(Príloha\s*č\.)")
# A provision whose whole text says it was repealed is treated as not in force.
REPEALED_RE = re.compile(r"^(zrušen|vypusten)", re.IGNORECASE)


@dataclass
class Provision:
    id: str                  # "§63:2", "§63" (no subsections) or "čl.1"
    paragraph: str           # "§ 63" / "Čl. 1"
    subsection: str | None   # "2" or None
    title: str | None        # paragraph heading, e.g. "Výpovedná doba" (best effort)
    text: str

    @property
    def repealed(self) -> bool:
        return bool(REPEALED_RE.match(self.text.strip()))


def clean_lines(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text)
    text = FOOTER_RE.sub(" ", text)
    text = ANNEX_RE.sub(r"\n\1", text)   # put the annex heading on its own line so STOP_RE sees it
    # Re-join words hyphenated across a line break: "zamestná-\nvateľ" -> "zamestnávateľ"
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or any(r.match(line) for r in NOISE_RES):
            continue
        lines.append(line)
    return lines


def _looks_like_title(line: str) -> bool:
    """Heuristic: a short line without final punctuation right after '§ N' is its heading."""
    return len(line) < 80 and not line.endswith((".", ":", ";", ",")) and not SUBSEC_RE.match(line)


def parse_text(text: str) -> tuple[list[Provision], list[str]]:
    """Returns (provisions, warnings)."""
    provisions: list[Provision] = []
    warnings: list[str] = []

    para_key = para_label = title = None
    sub: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if para_key is None or not buf:
            return
        pid = f"{para_key}:{sub}" if sub else para_key
        provisions.append(Provision(pid, para_label, sub, title, " ".join(buf)))

    for line in clean_lines(text):
        if STOP_RE.match(line):
            break
        if STRUCTURE_RE.match(line):
            continue

        m_para = PARA_RE.match(line) or ARTICLE_RE.match(line)
        if m_para:
            flush()
            num = m_para.group(1)
            if line.startswith("§"):
                para_key, para_label = f"§{num}", f"§ {num}"
            else:
                para_key, para_label = f"čl.{num}", f"Čl. {num}"
            title, sub, buf = None, None, []
            continue

        if para_key is None:
            continue  # title page, preamble — before the first article/paragraph

        m_sub = SUBSEC_RE.match(line)
        if m_sub:
            flush()
            sub, buf = m_sub.group(1), [m_sub.group(2)] if m_sub.group(2) else []
            continue

        if sub is None and not buf and title is None and _looks_like_title(line):
            title = line
            continue

        buf.append(line)

    flush()

    # Sanity checks — duplicates almost always mean a parsing problem, not a real law feature.
    seen: dict[str, int] = {}
    for p in provisions:
        seen[p.id] = seen.get(p.id, 0) + 1
    for pid, n in seen.items():
        if n > 1:
            warnings.append(f"duplicate id {pid} ({n}x)")
    return provisions, warnings


def main() -> None:
    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    for v in load_versions():
        src = DATA_DIR / "raw" / f"{LAW_NUMBER}_{LAW_YEAR}_{v.stamp}.txt"
        if not src.exists():
            print(f"{v.stamp}: no text yet — run temporal_law.download first")
            continue
        provisions, warnings = parse_text(src.read_text(encoding="utf-8"))
        paragraphs = {p.paragraph for p in provisions}
        print(f"{v.stamp}: {len(paragraphs)} paragraphs/articles, {len(provisions)} provisions,"
              f" {sum(p.repealed for p in provisions)} marked repealed")
        for w in warnings[:10]:
            print(f"  ! {w}")
        out = PARSED_DIR / f"{v.stamp}.json"
        out.write_text(json.dumps([asdict(p) for p in provisions], ensure_ascii=False, indent=1),
                       encoding="utf-8")


def load_parsed(stamp: str) -> list[Provision]:
    data = json.loads((PARSED_DIR / f"{stamp}.json").read_text(encoding="utf-8"))
    return [Provision(**d) for d in data]


if __name__ == "__main__":
    main()
