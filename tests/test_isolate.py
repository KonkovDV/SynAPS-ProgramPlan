"""The child process of the compute service: memory cap, time limit, input and result pipes."""

from __future__ import annotations

import hashlib
import os
import sys
import time

import pytest

from synaps_programplan.isolate import ComputeTimeout, limit_address_space, limit_time, run_isolated

ON_LINUX = sys.platform.startswith("linux")


# Jobs run in a spawned child, which imports them from this module by name.


def _address_space(_payload: bytes) -> bytes:
    if not ON_LINUX:
        return b"none"
    import resource

    return str(resource.getrlimit(resource.RLIMIT_AS)[0]).encode("ascii")


def _grow(_payload: bytes) -> bytes:
    held = []
    for _ in range(64):  # 2 GiB in steps of 32 MiB, written so the pages are resident
        held.append(bytearray(b"\x01" * (32 * 1024 * 1024)))
        time.sleep(0.01)
    return b"%d" % len(held)


def _burst(_payload: bytes) -> bytes:
    try:
        held = bytearray(4 * 1024 * 1024 * 1024)
    except MemoryError:
        return b"refused inside the child"
    return b"%d" % len(held)


def _sleep_past_own_limit(_payload: bytes) -> bytes:
    limit_time(0.5)
    time.sleep(30)
    return b"late"


def _echo_digest(payload: bytes) -> bytes:
    return hashlib.sha256(payload).hexdigest().encode("ascii") + payload[::-1]


def _value_error(_payload: bytes) -> bytes:
    raise ValueError("плохие данные")


def _key_error(_payload: bytes) -> bytes:
    raise KeyError("missing")


def _exit_three(_payload: bytes) -> bytes:
    os._exit(3)


def test_the_child_limits_its_own_address_space() -> None:
    raw = run_isolated(_address_space, b"", memory_mb=256, timeout_s=60)
    if not ON_LINUX:
        assert raw == b"none"
        assert limit_address_space(256) is None
        return
    cap = int(raw)
    # Mapped at start (interpreter, solver libraries) plus the cap and the slack: finite, a few hundred MiB.
    assert 256 * 1024 * 1024 < cap < 2 * 1024 * 1024 * 1024


def test_memory_past_the_cap_stops_the_child() -> None:
    started = time.monotonic()
    with pytest.raises(MemoryError, match="300 MiB"):
        run_isolated(_grow, b"", memory_mb=300, timeout_s=60)
    assert time.monotonic() - started < 30


def test_one_allocation_past_the_cap_fails_inside_the_child() -> None:
    if not ON_LINUX:
        # No address-space limit there: the parent's reading of the working set is the only line.
        assert limit_address_space(256) is None
        return
    # The allocation fails in the child before a single page is written: no reading of the
    # working set comes into it.
    assert run_isolated(_burst, b"", memory_mb=256, timeout_s=60) == b"refused inside the child"


def test_a_job_can_shorten_its_time_limit() -> None:
    started = time.monotonic()
    with pytest.raises(ComputeTimeout) as caught:
        run_isolated(_sleep_past_own_limit, b"", memory_mb=1024, timeout_s=60)
    assert caught.value.limit_s == 0.5
    assert isinstance(caught.value, TimeoutError)
    assert time.monotonic() - started < 20


def test_a_job_does_not_lengthen_the_time_limit_of_its_caller() -> None:
    with pytest.raises(ComputeTimeout) as caught:
        run_isolated(_sleep_past_own_limit, b"", memory_mb=1024, timeout_s=0.2)
    assert caught.value.limit_s == 0.2


def test_input_and_result_larger_than_a_pipe_buffer_go_through() -> None:
    payload = os.urandom(8 * 1024 * 1024)
    raw = run_isolated(_echo_digest, payload, memory_mb=1024, timeout_s=60)
    assert raw[:64] == hashlib.sha256(payload).hexdigest().encode("ascii")
    assert raw[64:] == payload[::-1]


def test_failures_of_the_job_come_back_as_exceptions() -> None:
    with pytest.raises(ValueError, match="плохие данные"):
        run_isolated(_value_error, b"", memory_mb=1024, timeout_s=60)
    with pytest.raises(RuntimeError, match="missing"):
        run_isolated(_key_error, b"", memory_mb=1024, timeout_s=60)
    with pytest.raises(RuntimeError, match="code 3"):
        run_isolated(_exit_three, b"", memory_mb=1024, timeout_s=60)


def test_limit_time_outside_a_child_does_nothing() -> None:
    limit_time(0.0)  # this process is not a child of run_isolated: nothing to stop
