"""Build the offline wheelhouse and requirements-hashed.txt.

Run from the repository root on a machine with network access and git::

    python scripts/fetch_wheelhouse.py
    python scripts/fetch_wheelhouse.py --target linux-cp311 --target win-cp312

For each target the script downloads binary wheels of the packages in
requirements.lock; pip adds what one platform alone needs, such as colorama on
Windows. The SynAPS kernel wheel is built from the commit pinned in versions.py:
from GitHub, or from ``SYNAPS_SOURCE`` when that points at a clean checkout of the
same commit. Hatchling builds it byte for byte the same each time on Linux, so its
hash can be checked by building it again. The product wheel changes with every
commit and stays out of the hashed file; SHA256SUMS covers every file in the
wheelhouse, the product wheel included, for the copy into the closed network.

With ``--check`` the committed requirements-hashed.txt is left as it is: every wheel
fetched or built for the chosen targets must already carry a hash listed there, so CI
sees a kernel wheel that no longer builds byte for byte, or a file PyPI changed.

The wheelhouse also holds one pinned pip, the installer: the venv that python3.11
makes on RED OS 7.3 brings pip 20.2.2, which reads no manylinux_2_24 or newer tag
(PEP 600) and finds no wheel of NumPy, OR-Tools or HiGHS. Its hash goes to
requirements-pip.txt, and the venv's pip is replaced from the wheelhouse first.

The wheelhouse is not committed. In the closed network::

    python -m pip install --no-index --find-links wheelhouse --require-hashes -r requirements-pip.txt
    python -m pip install --no-index --find-links wheelhouse -r requirements-hashed.txt
    python -m pip install --no-index --no-deps wheelhouse/synaps_programplan-<version>-py3-none-any.whl

On Python 3.11 add ``--ignore-requires-python`` to the first command: the kernel's
metadata asks for 3.12, its code runs on 3.11, and the hashes fix every version.
"""

from __future__ import annotations

import argparse
import email.parser
import hashlib
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
except ImportError:  # a bare Python: pip carries its own copy
    from pip._vendor.packaging.requirements import Requirement  # type: ignore[assignment]
    from pip._vendor.packaging.utils import canonicalize_name  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements.lock"
HASHED = ROOT / "requirements-hashed.txt"
INSTALLER_FILE = ROOT / "requirements-pip.txt"
# pip 20.3 is the first to read PEP 600 tags; this one is recent and needs Python 3.10 or newer.
INSTALLER = "pip==26.3.1"
_VERSIONS = runpy.run_path(str(ROOT / "src" / "synaps_programplan" / "versions.py"))
SYNAPS_COMMIT: str = _VERSIONS["SYNAPS_COMMIT"]
VERSION: str = _VERSIONS["VERSION"]
KERNEL_GIT = "https://github.com/KonkovDV/SynAPS.git"

# Linux: manylinux wheels up to glibc 2.28 (Astra Linux SE 1.8 has 2.36). Windows: x64.
_LINUX = (
    "manylinux_2_28_x86_64",
    "manylinux_2_27_x86_64",
    "manylinux_2_26_x86_64",
    "manylinux_2_24_x86_64",
    "manylinux_2_17_x86_64",
    "manylinux2014_x86_64",
    "manylinux_2_12_x86_64",
    "manylinux2010_x86_64",
    "manylinux_2_5_x86_64",
    "manylinux1_x86_64",
)
TARGETS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # name: (sys_platform, python_version, wheel platform tags)
    "linux-cp311": ("linux", "3.11", _LINUX),
    "linux-cp312": ("linux", "3.12", _LINUX),
    "win-cp311": ("win32", "3.11", ("win_amd64",)),
    "win-cp312": ("win32", "3.12", ("win_amd64",)),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", action="append", choices=sorted(TARGETS), help="default: all four")
    parser.add_argument("--wheelhouse", type=Path, default=ROOT / "wheelhouse")
    parser.add_argument(
        "--check",
        action="store_true",
        help="keep requirements-hashed.txt and fail if a wheel's hash is not listed in it",
    )
    args = parser.parse_args(argv)
    targets = args.target or list(TARGETS)
    wheelhouse: Path = args.wheelhouse
    wheelhouse.mkdir(parents=True, exist_ok=True)
    packages = _locked_packages()
    # name==version -> {file name -> sha256} and the targets that need it
    files: dict[str, dict[str, str]] = {}
    needed_by: dict[str, set[str]] = {}
    # The files of this run: SHA256SUMS vouches for these, never for what else lies in the directory.
    produced: dict[str, str] = {}
    with tempfile.TemporaryDirectory() as scratch_name:
        scratch = Path(scratch_name)
        kernel = _kernel_wheel(scratch / "kernel")
        product = _product_wheel(scratch / "product")
        installer = _installer_wheel(scratch / "installer")
        for target in targets:
            into = scratch / target
            download = _download_command(target, into)
            subprocess.check_call([*download, *packages])
            _complete(target, into, [kernel, product], download)
            for path in sorted(into.iterdir()):
                pin = _pin(path.name)
                files.setdefault(pin, {})[path.name] = produced[path.name] = _sha256(path)
                needed_by.setdefault(pin, set()).add(target)
                shutil.copy2(path, wheelhouse / path.name)
        files.setdefault(_pin(kernel.name), {})[kernel.name] = _sha256(kernel)
        needed_by.setdefault(_pin(kernel.name), set()).update(targets)
        for built in (kernel, product, installer):
            produced[built.name] = _sha256(built)
            shutil.copy2(built, wheelhouse / built.name)
        installer_hash = produced[installer.name]
    manifest = wheelhouse / "SHA256SUMS"
    if args.check:
        # The hashes first: a manifest written before them would vouch for a wheel they refuse.
        failed = _check_hashes(files, targets) or _check_installer(installer_hash)
        if failed:
            manifest.unlink(missing_ok=True)
            return failed
        _write_manifest(manifest, produced)
        return 0
    _write_manifest(manifest, produced)
    INSTALLER_FILE.write_text(
        "\n".join(
            [
                "# The installer of the offline install. Written by scripts/fetch_wheelhouse.py.",
                "# venv on RED OS 7.3 brings pip 20.2.2: it reads no manylinux_2_24 or newer tag (PEP 600).",
                "#   python -m pip install --no-index --find-links wheelhouse"
                " --require-hashes -r requirements-pip.txt",
                f"{INSTALLER} \\",
                f"    --hash=sha256:{installer_hash}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Hashed wheels for an offline install. Written by scripts/fetch_wheelhouse.py; do not edit.",
        f"# SynAPS-ProgramPlan {VERSION}. SynAPS commit {SYNAPS_COMMIT}.",
        f"# Targets: {', '.join(targets)}. {_glibc_note(files)}",
        "#   python -m pip install --no-index --find-links wheelhouse -r requirements-hashed.txt",
        "# On Python 3.11 add --ignore-requires-python: the kernel's metadata asks for 3.12.",
    ]
    for pin in sorted(files, key=lambda item: item.lower()):
        marker = _marker(needed_by[pin], targets)
        hashes = " \\\n    ".join(f"--hash=sha256:{digest}" for digest in sorted(set(files[pin].values())))
        lines.append(f"{pin}{marker} \\\n    {hashes}")
    HASHED.write_text("\n".join(lines) + "\n", encoding="utf-8")
    written = f"{HASHED.name}, {INSTALLER_FILE.name} and SHA256SUMS written"
    print(f"{len(files)} packages for {', '.join(targets)}; {written}")
    return 0


def committed_hashes(text: str) -> dict[str, set[str]]:
    """``name==version`` -> the sha256 digests requirements-hashed.txt lists for it."""
    found: dict[str, set[str]] = {}
    for entry in text.replace("\\\n", " ").splitlines():
        if not entry.strip() or entry.startswith("#"):
            continue
        pin = entry.split(";", 1)[0].split()[0]
        found.setdefault(pin, set()).update(re.findall(r"--hash=sha256:([0-9a-f]{64})", entry))
    return found


def _check_hashes(files: dict[str, dict[str, str]], targets: list[str]) -> int:
    listed = committed_hashes(HASHED.read_text(encoding="utf-8"))
    missing = [
        f"{pin}: {name} sha256:{digest}"
        for pin in sorted(files)
        for name, digest in sorted(files[pin].items())
        if digest not in listed.get(pin, set())
    ]
    if missing:
        sys.stderr.write(f"not in {HASHED.name}:\n" + "\n".join(missing) + "\n")
        return 1
    print(f"{len(files)} packages for {', '.join(targets)}: every hash is in {HASHED.name}")
    return 0


def _write_manifest(manifest: Path, produced: dict[str, str]) -> None:
    lines = [f"{digest}  {name}" for name, digest in sorted(produced.items())]
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{manifest.name} written for the {len(lines)} files of this run")


def _installer_wheel(into: Path) -> Path:
    """The pinned pip as a wheel for any platform: it replaces the pip that venv brings."""
    command = [sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:", "-d", str(into)]
    subprocess.check_call([*command, INSTALLER])
    built = sorted(into.glob("pip-*-py3-none-any.whl"))
    if len(built) != 1:
        raise SystemExit(f"expected one pip wheel, found {[path.name for path in built]}")
    return built[0]


def _check_installer(digest: str) -> int:
    if digest in committed_hashes(INSTALLER_FILE.read_text(encoding="utf-8")).get(INSTALLER, set()):
        return 0
    sys.stderr.write(f"{INSTALLER} sha256:{digest} is not in {INSTALLER_FILE.name}\n")
    return 1


def _download_command(target: str, into: Path) -> list[str]:
    platform_name, python, tags = TARGETS[target]
    command = [sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:", "-d", str(into)]
    command += ["--implementation", "cp", "--python-version", python]
    abis = (f"cp{python.replace('.', '')}", "abi3", "none")
    command += [arg for abi in abis for arg in ("--abi", abi)]
    command += [arg for tag in tags for arg in ("--platform", tag)]
    return command


def _environment(target: str) -> dict[str, str]:
    """Marker values of the target; pip download judges markers by the machine it runs on."""
    platform_name, python, _ = TARGETS[target]
    windows = platform_name == "win32"
    return {
        "sys_platform": platform_name,
        "platform_system": "Windows" if windows else "Linux",
        "os_name": "nt" if windows else "posix",
        "platform_machine": "AMD64" if windows else "x86_64",
        "python_version": python,
        "python_full_version": f"{python}.0",
        "implementation_name": "cpython",
        "implementation_version": f"{python}.0",
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "platform_version": "",
    }


def _complete(target: str, into: Path, local: list[Path], download: list[str]) -> None:
    """Fetch what the product needs on the target beyond the lock; refuse a locked version that does not fit.

    The walk starts at the product wheel with the extras api and mpp and follows the
    Requires-Dist of each wheel with the target's markers: colorama, which click needs
    on Windows only, comes in here.
    """
    environment = _environment(target)
    for _ in range(10):
        wheels: dict[str, Path] = {
            canonicalize_name(path.name.split("-")[0]): path for path in [*into.glob("*.whl"), *local]
        }
        missing: set[str] = set()
        seen: dict[str, set[str]] = {}
        root = canonicalize_name(local[-1].name.split("-")[0])
        queue: list[tuple[str, set[str]]] = [(root, {"api", "mpp"})]
        while queue:
            key, extras = queue.pop()
            if key in seen and extras <= seen[key]:
                continue
            seen.setdefault(key, set()).update(extras)
            for raw in _requires(wheels[key]):
                requirement = Requirement(raw)
                marker = requirement.marker
                if marker is not None and not any(
                    marker.evaluate({**environment, "extra": extra}) for extra in ("", *sorted(seen[key]))
                ):
                    continue
                name = canonicalize_name(requirement.name)
                if name not in wheels:
                    missing.add(f"{requirement.name}{requirement.specifier}")
                    continue
                version = wheels[name].name.split("-")[1]
                if not requirement.specifier.contains(version, prereleases=True):
                    needs = f"{wheels[key].name} needs {requirement}"
                    raise SystemExit(f"{target}: {needs}, the lock has {version}")
                queue.append((name, set(requirement.extras)))
        if not missing:
            return
        subprocess.check_call([*download, *sorted(missing)])
    raise SystemExit(f"{target}: the dependency walk did not settle")


def _requires(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1]
        message = email.parser.BytesHeaderParser().parsebytes(archive.read(names[0]))
    return message.get_all("Requires-Dist") or []


def _product_wheel(into: Path) -> Path:
    subprocess.check_call([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(into), str(ROOT)])
    built = sorted(into.glob("synaps_programplan-*.whl"))
    if len(built) != 1:
        raise SystemExit(f"expected one SynAPS-ProgramPlan wheel, found {[path.name for path in built]}")
    return built[0]


def _locked_packages() -> list[str]:
    packages = []
    kernel_line = f"synaps @ git+{KERNEL_GIT}@{SYNAPS_COMMIT}"
    seen_kernel = False
    for raw in LOCK.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("synaps @"):
            if line != kernel_line:
                raise SystemExit(f"requirements.lock names {line!r}, versions.py pins {SYNAPS_COMMIT}")
            seen_kernel = True
            continue
        packages.append(line)
    if not seen_kernel:
        raise SystemExit("requirements.lock has no line for the SynAPS kernel; run scripts/write_delivery.py")
    return packages


def _kernel_wheel(into: Path) -> Path:
    """Build the kernel wheel at the pinned commit; refuse a checkout of anything else."""
    source = os.environ.get("SYNAPS_SOURCE")
    if source:
        head = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
        if head != SYNAPS_COMMIT:
            raise SystemExit(f"SYNAPS_SOURCE is at {head}, versions.py pins {SYNAPS_COMMIT}")
        if subprocess.check_output(["git", "-C", source, "status", "--porcelain"], text=True).strip():
            raise SystemExit("SYNAPS_SOURCE has uncommitted changes; the wheel would not match the commit")
        spec = source
    else:
        spec = f"synaps @ git+{KERNEL_GIT}@{SYNAPS_COMMIT}"
    subprocess.check_call([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(into), spec])
    built = sorted(into.glob("synaps-*.whl"))
    if len(built) != 1:
        raise SystemExit(f"expected one SynAPS wheel, found {[path.name for path in built]}")
    return built[0]


def _pin(filename: str) -> str:
    """``name==version`` of a wheel file name."""
    if not filename.endswith(".whl"):
        raise SystemExit(f"{filename} is not a wheel; the wheelhouse holds binary wheels only")
    name, version = filename.split("-")[:2]
    return f"{re.sub(r'[-_.]+', '-', name).lower()}=={version}"


def _marker(needed: set[str], targets: list[str]) -> str:
    if needed >= set(targets):
        return ""
    platforms = {TARGETS[t][0] for t in targets}
    pythons = {TARGETS[t][1] for t in targets}
    for platform_name in sorted(platforms):
        group = {t for t in targets if TARGETS[t][0] == platform_name}
        if needed == group:
            return f' ; sys_platform == "{platform_name}"'
    for python in sorted(pythons):
        group = {t for t in targets if TARGETS[t][1] == python}
        if needed == group:
            return f' ; python_version == "{python}"'
    parts = [
        f'(sys_platform == "{TARGETS[t][0]}" and python_version == "{TARGETS[t][1]}")' for t in sorted(needed)
    ]
    return " ; " + " or ".join(parts)


def _glibc_note(files: dict[str, dict[str, str]]) -> str:
    """The glibc the Linux wheels need: a wheel tagged with several manylinux levels needs the lowest."""
    needs = []
    for names in files.values():
        for name in names:
            levels = [(int(a), int(b)) for a, b in re.findall(r"manylinux_(\d+)_(\d+)_", name)]
            levels += [(2, 17)] if "manylinux2014" in name else []
            if levels:
                needs.append(min(levels))
    if not needs:
        return ""
    major, minor = max(needs)
    return f"Linux wheels need glibc {major}.{minor} or newer."


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
