"""Run one solve in a child process and stop it when it exceeds a memory cap.

The cap is the working set of the child, in megabytes. It is off unless a
caller passes ``memory_mb``. The compute service turns it on with
``SYNAPS_PROGRAMPLAN_MEMORY_MB``.

The plan comes back through a pipe that the parent reads while it watches the
child. A plan larger than the pipe buffer blocks the child until the parent
reads it, so waiting for the child to exit first would wait for the timeout.
"""

from __future__ import annotations

import ctypes
import multiprocessing
import os
import sys
import time
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path

from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import PlanResult


def process_rss_mb(pid: int) -> float | None:
    """Working set of a process, or None when it cannot be read."""
    if pid <= 0:
        return None
    if os.name == "nt":
        return _windows_rss_mb(pid)
    status = f"/proc/{pid}/status"
    try:
        text = Path(status).read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return None


def plan_isolated(
    program: OKRProgram,
    config: SolveConfig,
    *,
    memory_mb: int,
    timeout_s: int | None = None,
) -> PlanResult:
    """Solve in a spawned process. Raise if it runs out of memory or time."""
    if memory_mb < 1:
        raise ValueError("memory_mb must be at least 1")
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(
        target=_solve_worker,
        args=(program.model_dump_json(), asdict(config), writer),
    )
    process.start()
    # Only the child holds the write end now: when it dies, the read end sees
    # end of file instead of waiting for a writer that is still open here.
    writer.close()
    deadline = time.monotonic() + (timeout_s if timeout_s is not None else config.time_limit_s + 30)
    reason = ""
    raw: bytes | None = None
    try:
        while True:
            alive = process.is_alive()
            if reader.poll(0.05):
                try:
                    raw = reader.recv_bytes()
                except EOFError:
                    raw = None
                break
            if not alive:
                break
            if time.monotonic() > deadline:
                reason = "timeout"
                process.terminate()
                break
            rss = process_rss_mb(process.pid or 0)
            if rss is not None and rss > memory_mb:
                reason = "memory"
                process.terminate()
                break
    finally:
        reader.close()
    process.join(10)
    if process.is_alive():
        process.kill()
        process.join()
    if reason == "memory":
        raise MemoryError(f"solver process exceeded {memory_mb} MiB")
    if reason == "timeout":
        raise TimeoutError("solver process exceeded its time limit")
    if raw is None:
        if process.exitcode not in (0, None):
            raise RuntimeError(f"solver process exited with code {process.exitcode}")
        raise RuntimeError("solver process ended without a plan")
    return PlanResult.model_validate_json(raw)


def _solve_worker(program_json: str, config: dict[str, object], writer: Connection[bytes, bytes]) -> None:
    program = OKRProgram.model_validate_json(program_json)
    result = plan(program, SolveConfig(**config))  # type: ignore[arg-type]
    writer.send_bytes(result.model_dump_json().encode("utf-8"))
    writer.close()


def _windows_rss_mb(pid: int) -> float | None:
    if sys.platform != "win32":
        return None

    class _Counters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    query = 0x0400 | 0x0010
    handle = ctypes.windll.kernel32.OpenProcess(query, False, pid)
    if not handle:
        return None
    counters = _Counters()
    counters.cb = ctypes.sizeof(counters)
    try:
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    if not ok:
        return None
    return float(counters.WorkingSetSize) / (1024 * 1024)
