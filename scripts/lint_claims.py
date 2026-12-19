"""Fail if a banned claim appears outside the registry that defines it.

Text files are read as they are; a deck is read from the text of its slides and
speaker notes. A no-break space counts as a space, so "TRL&nbsp;6" is caught too.
"""

from __future__ import annotations

import html
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"CLAIMS_REGISTRY.md", "BANNED_CLAIMS.txt", "lint_claims.py"}
SUFFIXES = {".py", ".md", ".html", ".toml", ".pptx"}
SKIP_DIRS = {".git", ".venv", "out", "_site", ".mypy_cache", ".ruff_cache"}
_PARAGRAPH = re.compile(r"<a:p[ >].*?</a:p>", re.DOTALL)
_RUN = re.compile(r"<a:t(?:\s[^>]*)?>([^<]*)</a:t>")
_DECK_PART = re.compile(r"ppt/(?:slides/slide|notesSlides/notesSlide)\d+\.xml")


def deck_text(path: Path) -> str:
    """Text of every slide and speaker note, one paragraph per line."""
    lines: list[str] = []
    with zipfile.ZipFile(path) as deck:
        for name in sorted(n for n in deck.namelist() if _DECK_PART.fullmatch(n)):
            xml = deck.read(name).decode("utf-8")
            lines += [html.unescape("".join(_RUN.findall(p))) for p in _PARAGRAPH.findall(xml)]
    return "\n".join(lines)


def text_of(path: Path) -> str:
    text = deck_text(path) if path.suffix == ".pptx" else path.read_text(encoding="utf-8", errors="ignore")
    return text.replace("&nbsp;", " ").replace("\u00a0", " ")


def main() -> int:
    banned = [
        line.strip()
        for line in (ROOT / "BANNED_CLAIMS.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    hits: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in SUFFIXES or path.name in SKIP:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        text = text_of(path)
        for phrase in banned:
            if phrase in text:
                hits.append(f"{path.relative_to(ROOT)}: {phrase}")
    if hits:
        sys.stderr.write("banned claims found:\n" + "\n".join(hits) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
