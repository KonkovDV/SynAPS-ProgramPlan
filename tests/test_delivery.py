"""The delivery files agree with each other, with the command line and with the admin guide.

The container image, the systemd units and scripts/check_os_install.py install and start the
product the way docs/admin-guide.md tells an administrator to; benchmarks/os_install.json is
the record of that installation on Astra Linux SE 1.8 and RED OS.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path

import pytest
from scripts import check_os_install

from synaps_programplan.cli import build_parser
from synaps_programplan.versions import SYNAPS_COMMIT, VERSION
from synaps_programplan.workbench import exposure_refusal

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / "deploy" / "systemd"
RECORD = ROOT / "benchmarks" / "os_install.json"
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _unit(name: str) -> dict[str, list[str]]:
    """Keys of a systemd unit, every value of a repeated key kept, continuation lines joined."""
    text = (UNITS / name).read_text(encoding="utf-8").replace("\\\n", " ")
    keys: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line.startswith(("#", ";", "[")) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        keys.setdefault(key.strip(), []).append(value.strip())
    return keys


def _conf(name: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (UNITS / name).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key] = " ".join(shlex.split(value))
    return values


def _expand(command: str, env: dict[str, str]) -> list[str]:
    """systemd's ExecStart expansion: ${VAR} stays one word, $VAR splits on white space."""
    words: list[str] = []
    for word in shlex.split(command):
        if re.fullmatch(r"\$\{\w+\}", word):
            words.append(env[word[2:-1]])
        elif re.fullmatch(r"\$\w+", word):
            words += env.get(word[1:], "").split()
        else:
            words.append(word)
    return words


def test_the_workbench_unit_starts_a_serve_command_the_cli_accepts_on_loopback() -> None:
    unit = _unit("synaps-programplan-workbench.service")
    env = _conf("workbench.conf")
    command = _expand(unit["ExecStart"][0], env)
    assert command[0] == "/opt/synaps-programplan/bin/SynAPS-ProgramPlan"
    args = build_parser().parse_args(command[1:])
    assert args.command == "serve"
    assert str(args.journal).startswith("/var/lib/synaps-programplan/")
    assert exposure_refusal(args.host, authenticated=False, tls=False) is None
    assert args.seed == 7  # the seed of the demonstration: P80 in the workbench matches the report


@pytest.mark.parametrize("name", ["synaps-programplan-workbench.service", "synaps-programplan-api.service"])
def test_both_units_run_unprivileged_and_sandboxed(name: str) -> None:
    unit = _unit(name)
    assert unit["User"] == ["synaps-programplan"]
    for key, value in (
        ("NoNewPrivileges", "yes"),
        ("ProtectSystem", "strict"),
        ("ProtectHome", "yes"),
        ("PrivateTmp", "yes"),
        ("PrivateDevices", "yes"),
        ("CapabilityBoundingSet", ""),
        ("IPAddressDeny", "any"),
        ("IPAddressAllow", "localhost"),
    ):
        assert unit[key] == [value], key
    assert "--host 127.0.0.1" in unit["ExecStart"][0] or _conf("workbench.conf")["HOST"] == "127.0.0.1"


def test_the_api_unit_keeps_the_limit_the_child_process_sets_on_itself() -> None:
    # isolate.py lowers RLIMIT_AS in the child (setrlimit, the @resources group).
    unit = _unit("synaps-programplan-api.service")
    assert "~@privileged" in unit["SystemCallFilter"]
    assert not any("@resources" in item for item in unit["SystemCallFilter"])
    assert "--limit-concurrency" in unit["ExecStart"][0]
    assert any(item.startswith("SYNAPS_PROGRAMPLAN_MEMORY_MB=") for item in unit["Environment"])


def test_the_secrets_example_names_variables_and_holds_no_value() -> None:
    lines = (UNITS / "secrets.env.example").read_text(encoding="utf-8").splitlines()
    assigned = [line for line in lines if "=" in line and not line.startswith("# ")]
    assert assigned
    assert all(re.fullmatch(r"#SYNAPS_PROGRAMPLAN_[A-Z_]+=", line) for line in assigned), assigned


def test_every_system_image_is_pinned_and_the_dockerfile_uses_the_checked_astra_image() -> None:
    for system in check_os_install.SYSTEMS:
        assert _DIGEST.search(system.image), system.key
    base = re.search(r"^ARG BASE_IMAGE=(\S+)$", (ROOT / "Dockerfile").read_text(encoding="utf-8"), re.M)
    assert base is not None
    astra = next(s for s in check_os_install.SYSTEMS if s.key == "astra-se-1.8")
    assert base.group(1) == astra.image


def test_the_build_proxy_and_ca_reach_only_the_package_manager() -> None:
    apt = next(s for s in check_os_install.SYSTEMS if s.family == "apt")
    dnf = next(s for s in check_os_install.SYSTEMS if s.family == "dnf")
    assert "Proxy" not in check_os_install._install_command(apt, None, False)
    assert "proxy" not in check_os_install._install_command(dnf, None, False)
    with_both = check_os_install._install_command(apt, "http://proxy:3128", True)
    assert "-o Acquire::https::Proxy=http://proxy:3128" in with_both
    assert "-o Acquire::https::CaInfo=/build/ca.pem" in with_both
    with_both = check_os_install._install_command(dnf, "http://proxy:3128", True)
    assert "--setopt=proxy=http://proxy:3128" in with_both
    assert "--setopt=sslcacert=/build/ca.pem" in with_both


def test_the_image_the_check_and_the_guide_install_the_same_way() -> None:
    guide = (ROOT / "docs" / "admin-guide.md").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    script = (ROOT / "scripts" / "check_os_install.py").read_text(encoding="utf-8")
    for text in (guide, dockerfile):
        assert "sha256sum" in text and "SHA256SUMS" in text
        assert re.search(r"--require-hashes\s+-r\s+\S*requirements-pip\.txt", text)
        assert re.search(r"--no-index --find-links \S*wheelhouse", text)
        assert "requirements-hashed.txt" in text
    assert '"/src/requirements-pip.txt"' in script and '"/src/requirements-hashed.txt"' in script
    assert (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()[1:] == [
        "*",
        "!wheelhouse/",
        "!requirements-hashed.txt",
        "!requirements-pip.txt",
    ]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_record_is_of_this_release_and_of_these_hashes() -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    assert record["synaps_commit"] == SYNAPS_COMMIT
    assert record["product_version"] == VERSION
    assert record["requirements_hashed_sha256"] == _sha256(ROOT / "requirements-hashed.txt")
    assert record["requirements_pip_sha256"] == _sha256(ROOT / "requirements-pip.txt")
    assert {row["key"] for row in record["systems"]} == {s.key for s in check_os_install.SYSTEMS}


def test_every_system_installed_offline_and_rebuilt_the_demonstration() -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    evidence = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))["demo"]["plans"]
    for row in record["systems"]:
        assert row["ok"] and row["failures"] == [], row["key"]
        assert row["doctor_ready"] and row["demo_doctor_ready"], row["key"]
        assert all(step["exit"] == 0 for step in row["steps"]), row["key"]
        assert row["mpx_import_tasks"] == 112, row["key"]
        for key, plan in evidence.items():
            if plan["claim"] == "OPTIMAL":
                assert row["plans"][key]["plan_hash_matches"], (row["key"], key)


def _system_label(os_facts: dict[str, str | None]) -> str:
    """The name of the system as the admin guide's table spells it, from the system's own files."""
    if os_facts["astra_version"]:
        return f"Astra Linux SE {os_facts['astra_version']}"
    release = re.search(r"\((\d+(?:\.\d+)+)\)", os_facts["redos_release"] or "")
    assert release, os_facts
    return f"РЕД ОС {release.group(1)}"


def test_the_admin_guide_quotes_the_record() -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    guide = (ROOT / "docs" / "admin-guide.md").read_text(encoding="utf-8")
    assert _ru_date(record["measured_at"]) in guide
    for row in record["systems"]:
        label = _system_label(row["os"])
        line = next((ln for ln in guide.splitlines() if ln.startswith(f"| {label} |")), None)
        assert line is not None, label
        for value in (row["os"]["glibc"], row["system_python"], row["venv_pip"]):
            assert value in line, (label, value)


def _ru_date(iso: str) -> str:
    year, month, day = iso.split("-")
    return f"{day}.{month}.{year}"


def test_the_service_units_pass_systemd_analyze_on_astra_linux() -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    astra = next(row for row in record["systems"] if row["key"] == "astra-se-1.8")
    units = astra["systemd"]
    assert units["available"] and units["verify_exit"] == 0 and units["verify_messages"] == []
    exposure = units["exposure"]
    assert all(level is not None and float(level) <= 1.0 for level in exposure.values()), exposure
    guide = (ROOT / "docs" / "admin-guide.md").read_text(encoding="utf-8")
    workbench = exposure["synaps-programplan-workbench.service"]
    api = exposure["synaps-programplan-api.service"]
    assert f"systemd {units['version']}" in guide
    assert f"{workbench} у рабочего места и {api} у вычислительного сервиса" in guide
