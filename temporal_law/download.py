"""Step 1 — download each version as PDF from the Slov-Lex static mirror and extract its text.

Run:  python -m temporal_law.download

Why PDF and not HTML: the static mirror serves every consolidated version as a PDF under a
predictable name (ZZ_{year}_{number}_{YYYYMMDD}.pdf), and each PDF states its own validity
window in the header ("Časová verzia predpisu účinná od: ... do: ..."). That header lets us
check that we really got the version we asked for.
"""

import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from pypdf import PdfReader

from . import LAW_NUMBER, LAW_YEAR
from .versions import DATA_DIR, load_versions

PDF_URL = "https://static.slov-lex.sk/pdf/SK/ZZ/{year}/{number}/ZZ_{year}_{number}_{stamp}.pdf"
RAW_DIR = DATA_DIR / "raw"

HEADER_RE = re.compile(r"účinná od:\s*(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})(?:\s*do:\s*(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})?)?")


def pdf_path(stamp: str) -> Path:
    return RAW_DIR / f"{LAW_NUMBER}_{LAW_YEAR}_{stamp}.pdf"


def txt_path(stamp: str) -> Path:
    return RAW_DIR / f"{LAW_NUMBER}_{LAW_YEAR}_{stamp}.txt"


def download(stamp: str) -> Path:
    target = pdf_path(stamp)
    if target.exists():
        print(f"  {target.name} already downloaded")
        return target
    url = PDF_URL.format(year=LAW_YEAR, number=LAW_NUMBER, stamp=stamp)
    print(f"  GET {url}")
    resp = requests.get(url, timeout=60, headers={"User-Agent": "Mozilla/5.0 (TEMPORA learning project)"})
    if resp.status_code != 200 or not resp.content.startswith(b"%PDF"):
        raise RuntimeError(
            f"Could not download version {stamp} (HTTP {resp.status_code}). "
            "Check that the date in versions.csv matches a version in the Slov-Lex history table."
        )
    target.write_bytes(resp.content)
    time.sleep(1)  # be polite to a public government server
    return target


def extract_text(pdf: Path) -> str:
    reader = PdfReader(pdf)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def check_header(text: str, expected_from: str) -> None:
    """Warn if the PDF's own header disagrees with the date we asked for."""
    m = HEADER_RE.search(text[:2000])
    if not m:
        print("  ! header with validity dates not found — check the file manually")
        return
    start = re.sub(r"\s+", "", m.group(1))     # "1. 1.2026" -> "1.1.2026"; \s also catches the non-breaking space
    found = datetime.strptime(start, "%d.%m.%Y").strftime("%Y%m%d")
    until = re.sub(r"\s+", "", m.group(2)) if m.group(2) else "open-ended"
    if found != expected_from:
        print(f"  ! PDF says effective from {start}, versions.csv says {expected_from}")
    else:
        print(f"  ok: effective {start} – {until}")


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for v in load_versions():
        print(f"Version {v.effective_from} ({v.amendment})")
        try:
            pdf = download(v.stamp)
        except RuntimeError as e:
            print(f"  ERROR: {e}", file=sys.stderr)
            continue
        text = extract_text(pdf)
        txt_path(v.stamp).write_text(text, encoding="utf-8")
        check_header(text, v.stamp)


if __name__ == "__main__":
    main()
