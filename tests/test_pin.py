from __future__ import annotations

import importlib.metadata
import json
import re
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from synaps_programplan.versions import SYNAPS_COMMIT

KERNEL_LINE = f"synaps @ git+https://github.com/KonkovDV/SynAPS.git@{SYNAPS_COMMIT}"
_HASHED_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9._-]+)==(?P<version>[^\s;]+)(?:\s*;\s*(?P<marker>[^-]+?))?"
    r"\s+(?P<hashes>(?:--hash=sha256:[0-9a-f]{64}\s*)+)$"
)


def test_synaps_pin_is_a_commit_and_matches_the_published_files() -> None:
    assert len(SYNAPS_COMMIT) == 40
    assert "PLACEHOLDER" not in SYNAPS_COMMIT
    for name in (
        "pyproject.toml",
        "README.md",
        "CLAIMS_REGISTRY.md",
        "src/synaps_programplan/versions.py",
        "requirements.lock",
        "requirements-hashed.txt",
        "sbom.cdx.json",
    ):
        assert SYNAPS_COMMIT in Path(name).read_text(encoding="utf-8"), name


def _lock() -> dict[str, str]:
    lines = Path("requirements.lock").read_text(encoding="utf-8").splitlines()
    assert KERNEL_LINE in lines
    pins = {}
    for line in lines:
        if line and not line.startswith("#") and "==" in line:
            name, version = line.split("==")
            pins[canonicalize_name(name)] = version
    return pins


def _hashed() -> dict[str, tuple[str, list[str]]]:
    text = Path("requirements-hashed.txt").read_text(encoding="utf-8").replace("\\\n", " ")
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        match = _HASHED_LINE.match(line)
        assert match, line
        hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", match["hashes"])
        found[canonicalize_name(match["name"])] = (match["version"], hashes)
    return found


def test_the_hashed_file_pins_every_locked_package_and_the_kernel() -> None:
    header = Path("requirements-hashed.txt").read_text(encoding="utf-8").splitlines()[:3]
    assert any(f"SynAPS commit {SYNAPS_COMMIT}" in line for line in header)
    hashed = _hashed()
    for name, version in _lock().items():
        assert name in hashed, name
        assert hashed[name][0] == version, name
        assert hashed[name][1], name
    assert hashed["synaps"][1]


def test_the_lock_holds_what_the_product_and_the_kernel_require() -> None:
    # A package the kernel needs and the lock leaves out (highspy once) breaks the offline install.
    locked = set(_lock()) | {"synaps"}
    for distribution, extras in (("SynAPS-ProgramPlan", ("api", "mpp")), ("synaps", ())):
        for raw in importlib.metadata.requires(distribution) or []:
            requirement = Requirement(raw)
            marker = requirement.marker
            if marker is not None and not any(marker.evaluate({"extra": e}) for e in ("", *extras)):
                continue
            assert canonicalize_name(requirement.name) in locked, (distribution, requirement.name)


def test_the_sbom_lists_the_locked_versions_and_the_kernel_commit() -> None:
    bom = json.loads(Path("sbom.cdx.json").read_text(encoding="utf-8"))
    listed = {canonicalize_name(c["name"]): c for c in bom["components"]}
    for name, version in _lock().items():
        assert listed[name]["version"] == version, name
    assert listed["synaps"]["purl"] == f"pkg:github/KonkovDV/SynAPS@{SYNAPS_COMMIT}"
