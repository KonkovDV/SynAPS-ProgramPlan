"""Write requirements.lock and sbom.cdx.json: every package the product needs at run time.

Run with the interpreter of an environment installed the way the CI job ``test-py311``
installs it, so that the versions fit both Python 3.11 (Astra Linux SE 1.8) and 3.12::

    python3.11 -m venv .venv311
    .venv311/bin/python -m pip install --ignore-requires-python -c constraints-py311.txt -e ".[api,mpp]"
    .venv311/bin/python scripts/write_delivery.py

The set starts at SynAPS-ProgramPlan with the extras ``api`` and ``mpp`` and follows the
requirements recorded in the installed packages, the SynAPS kernel's included. Nothing is
downloaded. A package that only another platform needs, such as colorama on Windows, is
not installed here; ``scripts/fetch_wheelhouse.py`` resolves it for each target and
records its hash in requirements-hashed.txt.
"""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import json
import platform
import re
import runpy
import sys
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
_VERSIONS = runpy.run_path(str(ROOT / "src" / "synaps_programplan" / "versions.py"))
SYNAPS_COMMIT: str = _VERSIONS["SYNAPS_COMMIT"]
VERSION: str = _VERSIONS["VERSION"]
PRODUCT = "synaps-programplan"
EXTRAS = ("api", "mpp")
KERNEL = "synaps"
KERNEL_URL = "git+https://github.com/KonkovDV/SynAPS.git@"


def runtime_closure(root: str, extras: tuple[str, ...]) -> dict[str, tuple[metadata.Distribution, set[str]]]:
    """Installed distributions the root needs, by canonical name, with the names each one requires."""
    found: dict[str, tuple[metadata.Distribution, set[str]]] = {}
    done: dict[str, set[str]] = {}
    queue: list[tuple[str, set[str]]] = [(root, set(extras))]
    while queue:
        name, wanted = queue.pop()
        key = canonicalize_name(name)
        if key in done and wanted <= done[key]:
            continue
        done.setdefault(key, set()).update(wanted)
        dist = metadata.distribution(name)
        _, needs = found.setdefault(key, (dist, set()))
        for raw in dist.requires or []:
            requirement = Requirement(raw)
            if requirement.marker is not None and not any(
                requirement.marker.evaluate({"extra": extra}) for extra in ("", *sorted(done[key]))
            ):
                continue
            needs.add(canonicalize_name(requirement.name))
            queue.append((requirement.name, set(requirement.extras)))
    return found


def main(argv: list[str] | None = None) -> int:
    # No options: the parser only answers --help instead of rewriting the delivery files.
    argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="Writes requirements.lock and sbom.cdx.json in the repository root.",
    ).parse_args(argv)
    closure = runtime_closure(PRODUCT, EXTRAS)
    installed_kernel = closure.get(KERNEL)
    if installed_kernel is None:
        raise SystemExit("the SynAPS kernel is not installed in this environment")
    direct = installed_kernel[0].read_text("direct_url.json")
    commit = (json.loads(direct).get("vcs_info") or {}).get("commit_id") if direct else None
    if commit not in (None, SYNAPS_COMMIT):
        raise SystemExit(f"installed SynAPS is commit {commit}, versions.py pins {SYNAPS_COMMIT}")
    runtime = f"Python {platform.python_version()}, {platform.system()} {platform.machine()}"
    lines = [
        f"# Runtime packages of SynAPS-ProgramPlan {VERSION} with the extras api and mpp.",
        f"# Written by scripts/write_delivery.py on {runtime}; do not edit by hand.",
        f"# SynAPS commit {SYNAPS_COMMIT}. Platform-only packages (colorama on Windows) are",
        "# resolved by scripts/fetch_wheelhouse.py and listed in requirements-hashed.txt.",
        f"{KERNEL} @ {KERNEL_URL}{SYNAPS_COMMIT}",
    ]
    components = []
    dependencies = []
    product_ref = f"pkg:pypi/{PRODUCT}@{VERSION}"
    for key in sorted(closure):
        dist, needs = closure[key]
        ref = _purl(key, dist.version)
        dependencies.append({"ref": ref, "dependsOn": sorted(_purl(n, closure[n][0].version) for n in needs)})
        if key == canonicalize_name(PRODUCT):
            continue
        if key != KERNEL:
            lines.append(f"{key}=={dist.version}")
        component: dict[str, object] = {
            "type": "library",
            "bom-ref": ref,
            "name": dist.metadata["Name"],
            "version": dist.version,
            "purl": ref,
        }
        licenses = _licenses(dist)
        if licenses:
            component["licenses"] = licenses
        components.append(component)
    (ROOT / "requirements.lock").write_text("\n".join(lines) + "\n", encoding="utf-8")
    bom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "bom-ref": product_ref,
                "name": "SynAPS-ProgramPlan",
                "version": VERSION,
                "licenses": [{"expression": "MIT"}],
            },
            "properties": [
                {"name": "synaps-programplan:extras", "value": ",".join(EXTRAS)},
                {"name": "synaps-programplan:written-on", "value": runtime},
            ],
        },
        "components": components,
        "dependencies": dependencies,
    }
    text = json.dumps(bom, ensure_ascii=False, indent=1) + "\n"
    (ROOT / "sbom.cdx.json").write_text(text, encoding="utf-8")
    print(f"{len(components)} packages; requirements.lock and sbom.cdx.json written", file=sys.stderr)
    return 0


def _purl(key: str, version: str) -> str:
    if key == KERNEL:
        return f"pkg:github/KonkovDV/SynAPS@{SYNAPS_COMMIT}"
    return f"pkg:pypi/{key}@{version}"


def _licenses(dist: metadata.Distribution) -> list[dict[str, object]]:
    """The licence as the package declares it: an SPDX expression, the classifiers, or a short text."""
    meta = dist.metadata
    expression = (meta.get_all("License-Expression") or [""])[0]
    if expression:
        return [{"expression": expression.strip()}]
    names = [
        value.split(" :: ")[-1]
        for value in meta.get_all("Classifier") or []
        if value.startswith("License :: ") and value.count(" :: ") >= 2
    ]
    if names:
        return [{"license": {"name": name}} for name in dict.fromkeys(names)]
    text = (meta.get_all("License") or [""])[0].strip()
    if text and "\n" not in text and len(text) <= 80 and not re.fullmatch(r"(?i)unknown|none", text):
        return [{"license": {"name": text}}]
    return []


if __name__ == "__main__":
    raise SystemExit(main())
