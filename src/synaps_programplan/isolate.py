"""Run one compute job in a child process under a memory cap and a time limit.

The cap is the working set of the child, in megabytes. It is off unless a
caller passes ``memory_mb``. The compute service turns it on with
``SYNAPS_PROGRAMPLAN_MEMORY_MB`` for every request that computes.

Two lines hold the cap. On Linux the child first limits its own address space
(``RLIMIT_AS``) to what it has mapped plus what is left of the cap, so an
allocation past the cap fails at once inside the child instead of growing
between two readings. The parent also reads the working set of the child
every 50 ms and stops it above the cap; on Windows, which has no ``resource``
module, that reading is the only line.

The time limit is ``timeout_s`` from the start of the child. A job that finds a
shorter limit in its input (a solve request names its solver limit) tells the
parent with ``limit_time``, and the parent stops the child at the shorter one.

The input goes to the child through a pipe of its own, written by a thread of
the parent, and the result comes back through another pipe that the parent
reads while it watches the child. Both may be far larger than a pipe buffer,
and neither may hold the parent past the time limit: a child that dies before
it has read its input breaks that pipe, and a result waits in its pipe until
the parent reads it, so the parent never waits for the child to exit first.
The arguments of the child itself stay small, because ``spawn`` writes them
before ``start`` returns, with no time limit, and keeps the read end open
while it writes.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import multiprocessing
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path

from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import PlanResult
from synaps_programplan.signing import made_here, sealed_json

POLL_S = 0.05
# Address space the child may map beyond the cap: modules a job imports late,
# stacks of solver threads, allocator arenas that hold nothing yet.
ADDRESS_SPACE_SLACK_MB = 64
# Exit code of a child whose job ran out of address space.
OUT_OF_MEMORY_EXIT = 86
_RESULT = b"R"
_FAILURE = b"E"
_TIME_LIMIT = b"T"
# The write end of the pipe to the parent, in a child of ``run_isolated`` only.
_to_parent: Connection[bytes, bytes] | None = None


class ComputeFailed(RuntimeError):
    """The job raised an exception in the child; its text is for the service log, not a client."""


class ComputeTimeout(TimeoutError):
    """The child passed its time limit, ``limit_s`` seconds after it started."""

    def __init__(self, limit_s: float) -> None:
        super().__init__(f"compute process exceeded its time limit of {limit_s:g} s")
        self.limit_s = limit_s


def process_rss_mb(pid: int) -> float | None:
    """Working set of a process, or None when it cannot be read."""
    if pid <= 0:
        return None
    if os.name == "nt":
        return _windows_rss_mb(pid)
    sizes = _proc_status_kib(pid)
    return sizes[1] / 1024 if sizes is not None else None


def plan_isolated(
    program: OKRProgram,
    config: SolveConfig,
    *,
    memory_mb: int,
    timeout_s: int | None = None,
) -> PlanResult:
    """Solve in a spawned process. Raise if it runs out of memory or time."""
    # One line of settings (``json.dumps`` writes no raw line break), then the program.
    payload = json.dumps(asdict(config)).encode("ascii") + b"\n" + program.model_dump_json().encode("utf-8")
    raw = run_isolated(
        _solve,
        payload,
        memory_mb=memory_mb,
        timeout_s=timeout_s if timeout_s is not None else config.time_limit_s + 30,
    )
    # Our own child process made it: trusted like a plan made here.
    return made_here(PlanResult.model_validate_json(raw))


def run_isolated(
    job: Callable[[bytes], bytes],
    payload: bytes,
    *,
    memory_mb: int,
    timeout_s: float,
) -> bytes:
    """Return ``job(payload)`` computed in a spawned process.

    ``job`` must pickle by reference (a module-level function, or a
    ``functools.partial`` of one), so the child can import it. Raises
    ``MemoryError`` when the child passes ``memory_mb``, ``ComputeTimeout``
    after ``timeout_s`` or the shorter limit the job set with ``limit_time``,
    ``ValueError`` when the job raised one, ``ComputeFailed`` when it raised
    anything else and ``RuntimeError`` when the child ended without a result.
    """
    if memory_mb < 1:
        raise ValueError("memory_mb must be at least 1")
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    inbox, outbox = context.Pipe(duplex=False)
    process = context.Process(target=_child, args=(job, inbox, writer, memory_mb))
    process.start()
    # Only the child holds these ends now: when it dies, the read end here sees
    # end of file and a write here fails, instead of waiting for it.
    writer.close()
    inbox.close()
    started = time.monotonic()
    sender = threading.Thread(target=_deliver, args=(outbox, payload), daemon=True)
    sender.start()
    limit_s = float(timeout_s)
    reason = ""
    tag: bytes | None = None
    raw: bytes | None = None
    try:
        while True:
            alive = process.is_alive()
            if reader.poll(POLL_S):
                try:
                    tag = reader.recv_bytes()
                    raw = reader.recv_bytes()
                except EOFError:
                    tag = raw = None
                    break
                if tag != _TIME_LIMIT:
                    break
                limit_s = min(limit_s, _seconds(raw))
                tag = raw = None
                continue
            if not alive:
                break
            if time.monotonic() - started > limit_s:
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
    sender.join(10)  # the child is gone, so its input pipe is read or broken
    if reason == "memory":
        raise MemoryError(f"compute process exceeded {memory_mb} MiB")
    if reason == "timeout":
        raise ComputeTimeout(limit_s)
    if tag == _RESULT and raw is not None:
        return raw
    if tag == _FAILURE and raw is not None:
        failure = json.loads(raw)
        if failure.get("value_error"):
            raise ValueError(str(failure.get("message", "")))
        raise ComputeFailed(str(failure.get("message", "")))
    if process.exitcode == OUT_OF_MEMORY_EXIT:
        raise MemoryError(f"compute process exceeded {memory_mb} MiB")
    if process.exitcode not in (0, None):
        raise RuntimeError(f"compute process exited with code {process.exitcode}")
    raise RuntimeError("compute process ended without a result")


def limit_time(seconds: float) -> None:
    """In a child of ``run_isolated``: be stopped ``seconds`` after the child started.

    Only a limit shorter than the caller's ``timeout_s`` takes effect. Outside
    such a child this does nothing.
    """
    if _to_parent is not None:
        _to_parent.send_bytes(_TIME_LIMIT)
        _to_parent.send_bytes(repr(float(seconds)).encode("ascii"))


def _deliver(outbox: Connection[bytes, bytes], payload: bytes) -> None:
    """Write the input of the child; a child that is gone already is reported by the caller."""
    try:
        outbox.send_bytes(payload)
    except OSError:
        pass
    finally:
        outbox.close()


def _seconds(raw: bytes) -> float:
    try:
        value = float(raw)
    except ValueError:
        return float("inf")
    return value if value >= 0 else float("inf")


def _child(
    job: Callable[[bytes], bytes],
    inbox: Connection[bytes, bytes],
    writer: Connection[bytes, bytes],
    memory_mb: int,
) -> None:
    global _to_parent
    _to_parent = writer
    try:
        with contextlib.suppress(OSError, ValueError):  # the parent still reads the working set
            limit_address_space(memory_mb)
        payload = inbox.recv_bytes()
        inbox.close()
        result = job(payload)
        # Two messages: a tag and the payload, so the payload is never copied to prefix it.
        writer.send_bytes(_RESULT)
        writer.send_bytes(result)
    except MemoryError:
        # Allocations fail now; leave without the traceback, which allocates too.
        os._exit(OUT_OF_MEMORY_EXIT)
    except Exception as exc:
        failure = {"value_error": isinstance(exc, ValueError), "message": str(exc) or type(exc).__name__}
        try:
            writer.send_bytes(_FAILURE)
            writer.send_bytes(json.dumps(failure).encode("ascii"))
        except MemoryError:
            os._exit(OUT_OF_MEMORY_EXIT)
    finally:
        writer.close()


def limit_address_space(memory_mb: int) -> int | None:
    """Linux only: cap the address space of this process; return the cap in bytes.

    The process may grow by what the working set has left of ``memory_mb``.
    What is mapped already stays mapped, and ``ADDRESS_SPACE_SLACK_MB`` covers
    mappings that hold no memory yet. A lower limit set by the system is kept.
    The hard limit goes down too: nothing in the process can lift the cap.
    Elsewhere, or when ``/proc`` cannot be read, nothing is set (None).
    """
    if not sys.platform.startswith("linux"):
        return None
    import resource

    sizes = _proc_status_kib(os.getpid())
    if sizes is None:
        return None
    mapped, resident = (value * 1024 for value in sizes)
    left = max(0, memory_mb * 1024 * 1024 - resident)
    cap = mapped + left + ADDRESS_SPACE_SLACK_MB * 1024 * 1024
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    for bound in (soft, hard):
        if bound != resource.RLIM_INFINITY:
            cap = min(cap, bound)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    return cap


def _proc_status_kib(pid: int) -> tuple[int, int] | None:
    """Mapped size and working set of a Linux process in KiB, from ``/proc/<pid>/status``."""
    try:
        text = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except OSError:
        return None
    found: dict[str, int] = {}
    for line in text.split("\n"):
        key, _, value = line.partition(":")
        if key in ("VmSize", "VmRSS"):
            found[key] = int(value.split()[0])
    if "VmRSS" not in found:
        return None
    return found.get("VmSize", found["VmRSS"]), found["VmRSS"]


def _solve(payload: bytes) -> bytes:
    settings, _, program_json = payload.partition(b"\n")
    program = OKRProgram.model_validate_json(program_json)
    result = plan(program, SolveConfig(**json.loads(settings)))
    return sealed_json(result).encode("utf-8")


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
