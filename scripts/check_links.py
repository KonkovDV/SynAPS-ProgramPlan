"""Check every relative link and anchor in the Markdown files of the repository.

A link fails when its file does not exist or when its #anchor is neither a heading of
the target Markdown file (GitHub slug rules, Cyrillic kept) nor an explicit id in it.
Links inside code blocks and inline code are not links. External links (http, https,
mailto) are not fetched: the check runs offline. The site is checked by
scripts/build_site.py (files) and scripts/check_site.py (anchors, in a browser).

    python scripts/check_links.py
"""

from __future__ import annotations

import re
import sys
from functools import cache
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    ".venv",
    "out",
    "_site",
    "wheelhouse",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
}
EXTERNAL = ("http://", "https://", "mailto:", "tel:", "data:", "//")

FENCE = re.compile(r"^\s*(```|~~~)")
MD_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
MD_REF = re.compile(r"^\s*\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+\"[^\"]*\")?\s*$")
HTML_ATTR = re.compile(r"""\b(?:href|src|srcset)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
HTML_ID = re.compile(r"""<a\b[^>]*\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
INLINE_CODE = re.compile(r"`([^`]*)`")


def markdown_files() -> list[Path]:
    found = []
    for path in sorted(ROOT.rglob("*.md")):
        if path.is_file() and not any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            found.append(path)
    return found


def github_slug(heading: str) -> str:
    """The anchor GitHub gives a heading: its rendered text, lower case, punctuation dropped."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # a link keeps its text
    text = INLINE_CODE.sub(r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)  # inline HTML, such as <a id="…"></a>
    text = text.replace("*", "").lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


@cache
def anchors(path: Path) -> frozenset[str]:
    text = path.read_text(encoding="utf-8")
    found: set[str] = set(HTML_ID.findall(text))
    seen: dict[str, int] = {}
    in_code = False
    for line in text.splitlines():
        if FENCE.match(line):
            in_code = not in_code
            continue
        match = None if in_code else HEADING.match(line)
        if match:
            slug = github_slug(match.group(2))
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            found.add(slug if count == 0 else f"{slug}-{count}")
    return frozenset(found)


def links(path: Path) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    in_code = False
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        bare = INLINE_CODE.sub("", line)
        found += [(lineno, m.group(1)) for m in MD_LINK.finditer(bare)]
        found += [(lineno, m.group(1)) for m in MD_REF.finditer(bare)]
        for m in HTML_ATTR.finditer(bare):
            # srcset lists "url width" pairs; every url is a link.
            found += [(lineno, part.split()[0]) for part in m.group(1).split(",") if part.strip()]
    return found


def check(path: Path) -> list[str]:
    errors: list[str] = []
    rel = path.relative_to(ROOT).as_posix()
    for lineno, target in links(path):
        if target.startswith(EXTERNAL):
            continue
        address, _, anchor = target.partition("#")
        address = unquote(address.split("?", 1)[0])
        dest = (path.parent / address).resolve() if address else path
        where = f"{rel}:{lineno}: {target}"
        if address and not dest.exists():
            errors.append(f"{where} -> no such file")
            continue
        if anchor and dest.is_file() and dest.suffix == ".md" and unquote(anchor) not in anchors(dest):
            errors.append(f"{where} -> no anchor #{anchor} in {dest.relative_to(ROOT).as_posix()}")
    return errors


def main() -> int:
    files = markdown_files()
    errors = [error for path in files for error in check(path)]
    for error in errors:
        sys.stderr.write(f"{error}\n")
    if errors:
        sys.stderr.write(f"{len(errors)} broken links\n")
        return 1
    total = sum(len(links(path)) for path in files)
    sys.stdout.write(f"{total} links in {len(files)} Markdown files: all lead somewhere\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
