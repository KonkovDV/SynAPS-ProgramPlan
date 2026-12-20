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


def test_the_installer_is_a_pip_that_reads_every_wheel_tag_of_the_wheelhouse() -> None:
    # pip 20.3 is the first to read manylinux_2_24 and newer tags (PEP 600); venv on RED OS 7.3
    # brings 20.2.2, so the offline install replaces it from the wheelhouse first.
    text = Path("requirements-pip.txt").read_text(encoding="utf-8").replace("\\\n", " ")
    pins = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert len(pins) == 1
    match = re.fullmatch(r"pip==(\d+)\.(\d+)(?:\.\d+)? +--hash=sha256:[0-9a-f]{64}", pins[0].strip())
    assert match, pins[0]
    assert (int(match[1]), int(match[2])) >= (20, 3)


def test_the_version_has_one_source_and_the_package_says_it_is_typed() -> None:
    import tomllib

    from synaps_programplan.versions import VERSION

    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in project["project"] and project["project"]["dynamic"] == ["version"]
    assert project["tool"]["hatch"]["version"]["path"] == "src/synaps_programplan/versions.py"
    assert importlib.metadata.version("SynAPS-ProgramPlan") == VERSION
    citation = Path("CITATION.cff").read_text(encoding="utf-8")
    assert re.search(rf'^version: "{re.escape(VERSION)}"$', citation, re.M)
    assert "Typing :: Typed" in project["project"]["classifiers"]
    assert Path("src/synaps_programplan/py.typed").is_file()
