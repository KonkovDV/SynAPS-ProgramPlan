"""Assemble the GitHub Pages site and fail if a local link on it points nowhere.

The landing page and the demo build live in site/. The deck and the screenshots
are taken from where the repository keeps them, so the site has no copies of
its own that could drift from the README.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "site"
# Left in every build, so a rebuild replaces only a directory this script wrote.
MARKER = ".site-build"

# Repository files the site serves, keyed by their path on the site.
SHARED = {
    "SynAPS-ProgramPlan_ODK.pdf": "SynAPS-ProgramPlan_ODK.pdf",
    "SynAPS-ProgramPlan_ODK.pptx": "SynAPS-ProgramPlan_ODK.pptx",
    "Video.mp4": "Video.mp4",
    "img/report-overview.png": "docs/img/report-overview.png",
    "img/report-load.png": "docs/img/report-load.png",
    "img/workbench-edit.png": "docs/img/workbench-edit.png",
    "img/workbench-risk-journal.png": "docs/img/workbench-risk-journal.png",
    "img/stand-ts1.svg": "docs/img/stand-ts1-light.svg",
    "img/stand-ts1-narrow.svg": "docs/img/stand-ts1-narrow-light.svg",
}

_LINK_ATTRIBUTES = {"href", "src", "poster"}


class _LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in _LINK_ATTRIBUTES and value:
                self.links.append(value)


def local_targets(html: str) -> list[str]:
    """Paths of the links in a page that stay on the site."""
    collector = _LinkCollector()
    collector.feed(html)
    targets: list[str] = []
    for link in collector.links:
        parts = urlsplit(link)
        if parts.scheme or parts.netloc:
            continue
        path = unquote(parts.path)
        if path:
            targets.append(path)
    return targets


def _check_destination(out: Path) -> None:
    resolved = out.resolve()
    if resolved == ROOT or resolved in ROOT.parents:
        raise SystemExit(f"refusing to replace {resolved}: it holds the repository")
    if resolved == SOURCE or SOURCE in resolved.parents:
        raise SystemExit(f"refusing to write the site inside {SOURCE}")
    if resolved.exists():
        if not resolved.is_dir():
            raise SystemExit(f"refusing to replace {resolved}: it is not a directory")
        if any(resolved.iterdir()) and not (resolved / MARKER).is_file():
            raise SystemExit(f"refusing to replace {resolved}: it was not written by this script")


def build(out: Path) -> list[str]:
    """Write the site to out and return the local links that point nowhere."""
    _check_destination(out)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SOURCE, out)
    (out / MARKER).write_text("written by scripts/build_site.py\n", encoding="utf-8")
    for target, source in SHARED.items():
        destination = out / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / source, destination)
    missing: list[str] = []
    for page in sorted(out.rglob("*.html")):
        for target in local_targets(page.read_text(encoding="utf-8")):
            if target.startswith("/"):
                # A project site lives under /SynAPS-ProgramPlan/, so /x leaves it.
                missing.append(f"{page.relative_to(out).as_posix()}: {target} (root-relative)")
                continue
            resolved = page.parent / target
            if target.endswith("/"):
                resolved = resolved / "index.html"
            if not resolved.is_file():
                missing.append(f"{page.relative_to(out).as_posix()}: {target}")
    return missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Assemble the GitHub Pages site and check its local links.")
    parser.add_argument(
        "out", nargs="?", type=Path, default=ROOT / "_site", help="output directory (default: _site)"
    )
    args = parser.parse_args(argv)
    missing = build(args.out)
    if missing:
        sys.stderr.write("links to files the site does not ship:\n" + "\n".join(missing) + "\n")
        return 1
    print(f"site written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
