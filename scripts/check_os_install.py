"""Install the offline wheelhouse on Astra Linux and RED OS, without network, and record the result.

Run from the repository root on a machine with Docker, after the wheelhouse is built::

    python scripts/fetch_wheelhouse.py --target linux-cp311 --target linux-cp312
    python scripts/check_os_install.py --out benchmarks/os_install.json
    python scripts/check_os_install.py --system redos-7.3

For each system the script:

1. builds an image from the vendor's base image, pinned by digest, with the system
   Python and OpenJDK 17 from the vendor's repository. This is the only step with
   network: in the closed network the same packages come from the OS mirror;
2. runs the installation of docs/admin-guide.md in that image with ``--network none``:
   ``sha256sum -c SHA256SUMS``, a venv made by the system Python, its pip replaced by
   the pinned one of requirements-pip.txt, ``pip install --no-index`` against
   requirements-hashed.txt, the product wheel, ``pip check``, ``doctor``;
3. builds the demonstration with the command recorded in evidence.json, checks it
   with ``doctor --demo`` and compares it with evidence.json the way
   ``build_evidence.py --check --demo-dir`` does: OPTIMAL plans, conflicts and the
   infeasible date must match; a FEASIBLE plan found within the 8 s limit, and the
   risk figures computed from plan A, may differ on another machine and are notes;
4. reads the exported MS Project XML of the demonstration through MPXJ, writes it as
   MPX and imports that file, so Java, JPype and MPXJ are exercised on the system;
5. checks the units of deploy/systemd with the system's own systemd: ``systemd-analyze
   verify`` and, where the version has it, ``systemd-analyze security --offline``.

A container shares the kernel of the host: what it checks is the user space of
the system (glibc, the Python and Java packages of its repository), not the kernel
or the mandatory access control of Astra Linux SE.

Behind a proxy with its own CA, pass ``--proxy`` and ``--ca-file`` (a whole bundle: it
replaces the system one for that step). Both are used only by the package manager while
the image is built and stay out of the image.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
VENV = "/opt/synaps-programplan"


@dataclass(frozen=True)
class System:
    key: str
    title: str
    image: str  # vendor base image, pinned by digest
    family: str  # "apt" or "dnf"
    packages: tuple[str, ...]  # from the system repository
    python: str  # the interpreter that makes the venv


SYSTEMS: tuple[System, ...] = (
    System(
        "astra-se-1.8",
        "Astra Linux SE 1.8",
        "registry.astralinux.ru/library/astra/ubi18"
        "@sha256:786169c9a41bfd3de0f5096f7c9e392abc0514284f780f15f6d2192658fa917a",
        "apt",
        ("python3", "python3-venv", "openjdk-17-jre-headless", "systemd"),
        "python3",
    ),
    System(
        "redos-8",
        "RED OS 8",
        "registry.red-soft.ru/ubi8/ubi@sha256:971b22365e041cb977021bcf4dd8cde749c7b125b6e24dad8a6066f7203e7974",
        "dnf",
        ("python3", "java-17-openjdk-headless", "systemd"),
        "python3",
    ),
    System(
        "redos-8-py3.12",
        "RED OS 8, python3.12",
        "registry.red-soft.ru/ubi8/ubi@sha256:971b22365e041cb977021bcf4dd8cde749c7b125b6e24dad8a6066f7203e7974",
        "dnf",
        ("python3.12", "java-17-openjdk-headless", "systemd"),
        "python3.12",
    ),
    System(
        "redos-7.3",
        "RED OS 7.3",
        "registry.red-soft.ru/ubi7/ubi@sha256:0f3dab0b27ec4b4f8b23fbe083792eb9672c2359cb6df4179fe9eb3b63dd18e3",
        "dnf",
        ("python3.11", "java-17-openjdk-headless", "systemd"),
        "python3.11",
    ),
)


def _install_command(system: System, proxy: bool, ca: bool) -> str:
    """Package manager call for the image build; proxy and CA live only in its options.

    The proxy address comes from the build arguments ``http_proxy`` and ``https_proxy``:
    Docker keeps those out of the image history, so a proxy password never lands in a layer.
    """
    packages = " ".join(system.packages)
    if system.family == "apt":
        opts = ""
        if proxy:
            opts += ' -o Acquire::http::Proxy="$http_proxy" -o Acquire::https::Proxy="$https_proxy"'
        if ca:
            opts += " -o Acquire::https::CaInfo=/build/ca.pem"
        return (
            f"apt-get{opts} update"
            f" && DEBIAN_FRONTEND=noninteractive apt-get{opts} install -y --no-install-recommends {packages}"
            " && rm -rf /var/lib/apt/lists/*"
        )
    opts = ""
    if proxy:
        opts += ' --setopt=proxy="$https_proxy"'
    if ca:
        opts += " --setopt=sslcacert=/build/ca.pem"
    return f"dnf{opts} -y install {packages} && dnf clean all"


def build_image(system: System, proxy: str | None, ca_file: Path | None) -> str:
    tag = f"synaps-programplan-os-check:{system.key}"
    with tempfile.TemporaryDirectory() as context_dir:
        context = Path(context_dir)
        mount = ""
        if ca_file is not None:
            shutil.copyfile(ca_file, context / "ca.pem")
            mount = "--mount=type=bind,source=ca.pem,target=/build/ca.pem "
        (context / "Dockerfile").write_text(
            f"FROM {system.image}\nRUN {mount}{_install_command(system, bool(proxy), ca_file is not None)}\n",
            encoding="utf-8",
        )
        _run([*_build_command(tag, proxy), str(context)])
    return tag


def _build_command(tag: str, proxy: str | None) -> list[str]:
    command = ["docker", "build", "--quiet", "--tag", tag]
    if proxy:
        # Predefined build arguments: absent from ``docker history`` and from the image.
        command += ["--build-arg", f"http_proxy={proxy}", "--build-arg", f"https_proxy={proxy}"]
        # A proxy on this machine is reachable from a build only through the host network.
        if (urlsplit(proxy).hostname or "") in {"127.0.0.1", "localhost", "::1"}:
            command += ["--network", "host"]
    return command


def _run(command: list[str]) -> str:
    proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"{' '.join(command[:4])} …: exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def run_offline(system: System, tag: str, wheelhouse: Path, out: Path) -> dict[str, Any]:
    """The admin-guide installation inside the image, with no network at all."""
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--volume",
        f"{wheelhouse.resolve()}:/wheelhouse:ro",
        "--volume",
        f"{ROOT}:/src:ro",
        "--volume",
        f"{out.resolve()}:/out",
        "--env",
        f"OS_CHECK_PYTHON={system.python}",
        tag,
        system.python,
        "/src/scripts/check_os_install.py",
        "--inside",
    ]
    proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    result_file = out / "result.json"
    if not result_file.is_file():
        raise SystemExit(f"{system.key}: no result (exit {proc.returncode})\n{proc.stdout}\n{proc.stderr}")
    result: dict[str, Any] = json.loads(result_file.read_text(encoding="utf-8"))
    return result


# ---------- inside the container ----------


def _step(
    record: dict[str, Any], name: str, command: list[str], **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    started = time.monotonic()
    proc = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs
    )
    record["steps"].append(
        {
            "name": name,
            "command": " ".join(shlex.quote(part) for part in command),
            "exit": proc.returncode,
            "seconds": round(time.monotonic() - started, 1),
        }
    )
    if proc.returncode != 0:
        record["failures"].append(f"{name}: exit {proc.returncode}: {(proc.stderr or proc.stdout)[-2000:]}")
    return proc


def _os_release() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value.strip().strip('"')
    return values


def _first_line(path: str) -> str | None:
    file = Path(path)
    return file.read_text(encoding="utf-8").splitlines()[0].strip() if file.is_file() else None


def compare_demo(demo_dir: Path) -> dict[str, Any]:
    """The demonstration in ``demo_dir`` against evidence.json, as ``build_evidence.py --check`` sees it.

    Needs the product installed in this interpreter. OPTIMAL plans, the conflicts and the
    infeasible date must match (``failures``); a FEASIBLE plan of the 8 s limit and the risk
    figures may differ on another machine (``notes``).
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_evidence

    evidence = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))
    measured = build_evidence.demo_record(demo_dir)
    failures, notes = build_evidence.split_demo_differences(evidence["demo"], measured)
    recorded = evidence["demo"]["plans"]
    plans = {
        key: {
            "claim": row["claim"],
            "recorded_claim": recorded.get(key, {}).get("claim"),
            "plan_hash_matches": row["plan_hash"] == recorded.get(key, {}).get("plan_hash"),
        }
        for key, row in measured["plans"].items()
    }
    return {"failures": failures, "notes": notes, "plans": plans}


_MPX = """
import sys
import jpype
import mpxj  # puts the MPXJ jars on the class path before the JVM starts
jpype.startJVM()
from org.mpxj.mpx import MPXWriter
from org.mpxj.reader import UniversalProjectReader
MPXWriter().write(UniversalProjectReader().read(sys.argv[1]), sys.argv[2])
print(jpype.java.lang.System.getProperty("java.version"))
"""


UNITS = ("synaps-programplan-workbench.service", "synaps-programplan-api.service")


def _systemd_units() -> dict[str, Any]:
    """The units of deploy/systemd as the system's systemd reads them (no systemd needs to run)."""
    analyze = shutil.which("systemd-analyze")
    if analyze is None:
        return {"available": False}
    version = subprocess.run(["systemctl", "--version"], capture_output=True, text=True).stdout.split()
    nologin = "/usr/sbin/nologin" if Path("/usr/sbin/nologin").exists() else "/sbin/nologin"
    subprocess.run(
        [
            "useradd",
            "--system",
            "--no-create-home",
            "--home-dir",
            "/nonexistent",
            "--shell",
            nologin,
            "synaps-programplan",
        ],
        capture_output=True,
    )
    Path("/etc/synaps-programplan").mkdir(parents=True, exist_ok=True)
    shutil.copyfile("/src/deploy/systemd/workbench.conf", "/etc/synaps-programplan/workbench.conf")
    paths = []
    for unit in UNITS:
        target = Path("/etc/systemd/system") / unit
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f"/src/deploy/systemd/{unit}", target)
        paths.append(str(target))
    verify = subprocess.run([analyze, "verify", *paths], capture_output=True, text=True)
    ours = [line for line in verify.stderr.splitlines() if "synaps-programplan" in line]
    result: dict[str, Any] = {
        "available": True,
        "version": version[1] if len(version) > 1 else None,
        "verify_exit": verify.returncode,
        "verify_messages": ours,
        "exposure": {},
    }
    for unit, path in zip(UNITS, paths, strict=True):
        security = subprocess.run(
            [analyze, "security", "--offline=yes", path], capture_output=True, text=True
        )
        level = None
        for line in (security.stdout + security.stderr).splitlines():
            if "Overall exposure level" in line:
                level = line.split(":", 1)[1].split()[0]
        result["exposure"][unit] = level if security.returncode == 0 else None
    return result


def _start_gates() -> dict[str, dict[str, int]]:
    """Exit codes of each unit's ExecStartPre under this system's /bin/sh, without and with secrets."""
    gates: dict[str, dict[str, int]] = {}
    for unit in UNITS:
        text = Path(f"/src/deploy/systemd/{unit}").read_text(encoding="utf-8").replace("\\\n", " ")
        line = next(item for item in text.splitlines() if item.startswith("ExecStartPre="))
        script = shlex.split(line.partition("=")[2])[2].replace("$$", "$")
        gates[unit] = {
            label: subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True).returncode
            for label, env in (
                ("without_secrets", {}),
                (
                    "with_secrets",
                    {
                        "SYNAPS_PROGRAMPLAN_TOKENS": "check=planner:os-check",
                        "SYNAPS_PROGRAMPLAN_JOURNAL_KEY": "k",
                    },
                ),
            )
        }
    return gates


def inside() -> int:
    out = Path("/out")
    record: dict[str, Any] = {"steps": [], "failures": [], "notes": []}
    release = _os_release()
    record["os"] = {
        "pretty_name": release.get("PRETTY_NAME"),
        "version_id": release.get("VERSION_ID"),
        "astra_version": _first_line("/etc/astra_version"),
        "redos_release": _first_line("/etc/redos-release"),
        "glibc": platform.libc_ver()[1],
    }
    record["system_python"] = platform.python_version()
    python = os.environ.get("OS_CHECK_PYTHON", "python3")
    pip = [f"{VENV}/bin/python", "-m", "pip"]
    cli = f"{VENV}/bin/SynAPS-ProgramPlan"
    ignore = ["--ignore-requires-python"] if sys.version_info < (3, 12) else []
    wheel = sorted(Path("/wheelhouse").glob("synaps_programplan-*-py3-none-any.whl"))
    steps = [
        ("sha256sums", ["sha256sum", "--check", "--quiet", "SHA256SUMS"], {"cwd": "/wheelhouse"}),
        ("venv", [python, "-m", "venv", VENV], {}),
        ("venv_pip_version", [*pip, "--version"], {}),
        (
            "pip_install_installer",
            [
                *pip,
                "install",
                "--no-index",
                "--find-links",
                "/wheelhouse",
                "--require-hashes",
                "-r",
                "/src/requirements-pip.txt",
            ],
            {},
        ),
        (
            "pip_install",
            [
                *pip,
                "install",
                "--no-index",
                "--find-links",
                "/wheelhouse",
                *ignore,
                "-r",
                "/src/requirements-hashed.txt",
            ],
            {},
        ),
        ("pip_install_product", [*pip, "install", "--no-index", "--no-deps", *map(str, wheel[-1:])], {}),
        ("pip_check", [*pip, "check"], {}),
    ]
    for name, command, kwargs in steps:
        proc = _step(record, name, command, **kwargs)
        if proc.returncode != 0:
            return _finish(out, record)
        if name == "venv_pip_version":
            record["venv_pip"] = proc.stdout.split()[1]
    record["pip"] = _step(record, "pip_version", [*pip, "--version"]).stdout.split()[1]
    record["systemd"] = _systemd_units()
    record["start_gates"] = _start_gates()
    doctor = _step(record, "doctor", [cli, "doctor"])
    record["doctor_ready"] = doctor.returncode == 0 and bool(json.loads(doctor.stdout or "{}").get("ready"))
    evidence = json.loads(Path("/src/evidence.json").read_text(encoding="utf-8"))
    demo_dir = "/tmp/demo"
    demo = shlex.split(evidence["demo"]["command"])
    demo = [cli, *demo[1 : demo.index("--out-dir")], "--out-dir", demo_dir]
    if _step(record, "demo", demo).returncode != 0:
        return _finish(out, record)
    record["demo_doctor_ready"] = (
        _step(record, "doctor_demo", [cli, "doctor", "--demo", demo_dir]).returncode == 0
    )
    compare = subprocess.run(
        [f"{VENV}/bin/python", "/src/scripts/check_os_install.py", "--compare", demo_dir],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        compared = json.loads(compare.stdout)
    except ValueError:
        record["failures"].append(f"compare_evidence: exit {compare.returncode}: {compare.stderr[-2000:]}")
    else:
        record["plans"] = compared["plans"]
        record["failures"] += compared["failures"]
        record["notes"] += compared["notes"]
    mpx = _step(
        record, "mpxj_write_mpx", [f"{VENV}/bin/python", "-c", _MPX, f"{demo_dir}/plan.xml", "/tmp/plan.mpx"]
    )
    if mpx.returncode == 0:
        record["java"] = mpx.stdout.strip().splitlines()[-1]
        imported = _step(
            record,
            "import_mpx",
            [cli, "import", "/tmp/plan.mpx", "--codes", "demo", "--out", "/tmp/mpx_program.json"],
        )
        if imported.returncode == 0:
            tasks = len(json.loads(Path("/tmp/mpx_program.json").read_text(encoding="utf-8"))["tasks"])
            expected = len(json.loads(Path(f"{demo_dir}/program.json").read_text(encoding="utf-8"))["tasks"])
            record["mpx_import_tasks"] = tasks
            if tasks != expected:
                record["failures"].append(f"import_mpx: {tasks} tasks, the demonstration has {expected}")
    return _finish(out, record)


def _finish(out: Path, record: dict[str, Any]) -> int:
    record["ok"] = (
        not record["failures"] and bool(record.get("doctor_ready")) and bool(record.get("demo_doctor_ready"))
    )
    (out / "result.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0 if record["ok"] else 1


# ---------- host ----------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--compare",
        type=Path,
        metavar="DEMO_DIR",
        help="only compare a demonstration directory with evidence.json (the product must be installed)",
    )
    parser.add_argument("--system", action="append", choices=[s.key for s in SYSTEMS], help="default: all")
    parser.add_argument("--wheelhouse", type=Path, default=ROOT / "wheelhouse")
    parser.add_argument("--proxy", help="HTTP(S) proxy for the package manager while the image is built")
    parser.add_argument(
        "--ca-file",
        type=Path,
        help="CA bundle the package manager trusts while the image is built, instead of the system one",
    )
    parser.add_argument(
        "--out", type=Path, help="write the record here (for example benchmarks/os_install.json)"
    )
    args = parser.parse_args(argv)
    if args.inside:
        return inside()
    if args.compare is not None:
        compared = compare_demo(args.compare)
        sys.stdout.write(json.dumps(compared, ensure_ascii=False, indent=2) + "\n")
        return 1 if compared["failures"] else 0

    sys.path.insert(0, str(ROOT / "src"))
    from synaps_programplan.versions import SYNAPS_COMMIT, VERSION

    sums = args.wheelhouse / "SHA256SUMS"
    if not sums.is_file():
        sys.stderr.write(f"no {sums}: run python scripts/fetch_wheelhouse.py first\n")
        return 2
    chosen = [s for s in SYSTEMS if not args.system or s.key in args.system]
    rows: list[dict[str, Any]] = []
    for system in chosen:
        sys.stderr.write(f"{system.key}: image with {', '.join(system.packages)}\n")
        tag = build_image(system, args.proxy, args.ca_file)
        with tempfile.TemporaryDirectory() as private:
            # The container may write as another user (rootless Docker, user namespaces), so the
            # result directory is open to all; its parent is 0700, so no other user reaches it.
            out_dir = Path(private) / "out"
            out_dir.mkdir()
            out_dir.chmod(0o777)
            result = run_offline(system, tag, args.wheelhouse, out_dir)
        row = {
            "key": system.key,
            "title": system.title,
            "image": system.image,
            "packages": list(system.packages),
        }
        rows.append({**row, **result})
        state = "ok" if result["ok"] else "FAILED: " + "; ".join(result["failures"])[:400]
        sys.stderr.write(f"{system.key}: {state}\n")
    record = {
        "measured_at": date.today().isoformat(),
        "product_version": VERSION,
        "synaps_commit": SYNAPS_COMMIT,
        "network": (
            "none: the product is installed and run without network; the system packages come "
            "from the vendor repository while the image is built"
        ),
        "wheelhouse_sha256sums": _sha256(sums),
        "requirements_hashed_sha256": _sha256(ROOT / "requirements-hashed.txt"),
        "requirements_pip_sha256": _sha256(ROOT / "requirements-pip.txt"),
        "host": {
            "platform": platform.platform(),
            "docker": _run(["docker", "version", "--format", "{{.Server.Version}}"]).strip(),
        },
        "systems": rows,
    }
    text = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
