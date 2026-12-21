"""Operator decision journal (pilot requirement: accept / reject with reason).

Append-only JSON Lines. Every record carries the hash of the previous record
and its own hash over the canonical JSON, so a deleted, reordered or edited
line breaks the chain and ``verify_journal`` reports where.

A witness file next to the journal (``<journal>.head``) stores the record count
and the hash of the last record. Cutting the tail or replacing the file with a
fresh chain still verifies internally, but no longer matches the witness. With
a journal key the witness carries its own HMAC, so a cut tail with a rewritten
witness is caught too, and ``seal_journal`` needs the external anchor. An older
copy of both files put back together is not detectable here: pass the last
hash, copied somewhere the journal cannot rewrite, as ``anchor``.

A writer holds an exclusive lock on the journal (``flock``, POSIX only) from
reading the last record to writing the witness, so writers in several
processes do not fork the chain; readers hold a shared lock. A writer that
stopped between the record and the witness leaves the witness one record
behind: verification accepts that with a note, and the next append or
``seal_journal`` brings the witness up to the last record.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

GENESIS = "0" * 64
ACTIONS = ("accept", "reject", "check", "repair")
# Notes of a check without the journal key.
SIGNATURES_NOT_CHECKED = "signatures not checked: the journal is signed and no key was given"
AUTHENTICITY_NOT_CHECKED = (
    "authenticity not checked: no journal key was given, and a journal rewritten whole verifies too"
)
NOT_WITNESSED = "last record not yet witnessed: the writer stopped before it updated the head witness"


class JournalError(ValueError):
    """The journal does not verify, so nothing is written to it."""


if sys.platform == "win32":

    def _lock(handle: IO[bytes], *, exclusive: bool) -> None:
        """No advisory lock on Windows: keep one writing process per journal."""

else:
    import fcntl

    def _lock(handle: IO[bytes], *, exclusive: bool) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)


def _digest(record: dict[str, Any]) -> str:
    body = {key: value for key, value in record.items() if key not in {"hash", "sig"}}
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _journal_key(key: str | None) -> str | None:
    if key is not None:
        return key or None
    value = os.environ.get("SYNAPS_PROGRAMPLAN_JOURNAL_KEY", "").strip()
    return value or None


def journal_key() -> str | None:
    """The signing key from ``SYNAPS_PROGRAMPLAN_JOURNAL_KEY``, or None."""
    return _journal_key(None)


def _signed(records: list[dict[str, Any]], witness: dict[str, Any] | None) -> bool:
    return any("sig" in record for record in records) or (witness is not None and "sig" in witness)


def journal_is_signed(path: Path) -> bool:
    """True when a record or the head witness carries a signature: the journal was kept with a key."""
    if not path.exists() and not witness_path(path).exists():
        return False
    with _shared(path):
        records = _load(path)
        try:
            witness = _read_witness(path)
        except ValueError:
            witness = None
    return _signed(records, witness)


def _sign(record_hash: str, key: str) -> str:
    return hmac.new(key.encode("utf-8"), record_hash.encode("ascii"), hashlib.sha256).hexdigest()


def _sign_head(records: int, head: str, key: str) -> str:
    message = f"head:{records}:{head}"
    return hmac.new(key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def witness_path(path: Path) -> Path:
    return path.with_name(path.name + ".head")


@contextmanager
def _exclusive(path: Path) -> Iterator[IO[bytes]]:
    """The journal open for appending, held by this writer alone until the block ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        _lock(handle, exclusive=True)
        yield handle


@contextmanager
def _shared(path: Path) -> Iterator[None]:
    """No writer between this reader's look at the journal and at its witness."""
    if not path.exists():
        yield
        return
    with path.open("rb") as handle:
        _lock(handle, exclusive=False)
        yield


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object whose keys are all different: with a repeated key, ``grep`` and a reader
    see the first value while the parser keeps the last one."""
    record: dict[str, Any] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError(f"key {key!r} appears twice")
        record[key] = value
    return record


def _parse(data: bytes, name: str) -> list[dict[str, Any]]:
    """Records of a journal file. Only a newline ends a record: a reason may hold U+2028."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{name}: journal is not UTF-8 ({exc.reason})") from exc
    records: list[dict[str, Any]] = []
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line, object_pairs_hook=_unique_keys)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{name} line {number}: not a JSON record ({exc.msg})") from exc
        except ValueError as exc:
            raise ValueError(f"{name} line {number}: {exc}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"{name} line {number}: a journal record must be a JSON object")
        records.append(record)
    return records


def _load(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return _parse(path.read_bytes(), path.name)


def read_journal(path: Path) -> list[dict[str, Any]]:
    with _shared(path):
        return _load(path)


def _read_witness(path: Path) -> dict[str, Any] | None:
    witness = witness_path(path)
    if not witness.exists():
        return None
    try:
        loaded = json.loads(witness.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{witness.name}: head witness is not JSON") from exc
    if (
        not isinstance(loaded, dict)
        or not isinstance(loaded.get("records"), int)
        or not isinstance(loaded.get("hash"), str)
    ):
        raise ValueError(f"{witness.name}: head witness is not a record count and a hash")
    return loaded


def _write_witness(path: Path, records: int, head: str, key: str | None) -> None:
    """Replace the witness in one rename, from a temporary file no other writer shares."""
    witness = witness_path(path)
    payload: dict[str, Any] = {"records": records, "hash": head}
    if key is not None:
        payload["sig"] = _sign_head(records, head, key)
    descriptor, temporary = tempfile.mkstemp(prefix=witness.name + ".", suffix=".tmp", dir=witness.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, witness)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _head(records: list[dict[str, Any]], count: int) -> str:
    """Hash of record number ``count``; the genesis hash for none."""
    return str(records[count - 1].get("hash")) if count else GENESIS


@dataclass(frozen=True)
class JournalCheck:
    ok: bool
    records: int
    broken_at: int | None = None
    reason: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "records": self.records,
            "broken_at": self.broken_at,
            "reason": self.reason,
            "note": self.note,
        }


def _signature_rejected(record: dict[str, Any], key: str) -> bool:
    signature = record.get("sig")
    expected = _sign(str(record.get("hash", "")), key)
    return not isinstance(signature, str) or not hmac.compare_digest(signature, expected)


def _verify_chain(records: list[dict[str, Any]], key: str | None) -> JournalCheck:
    previous = GENESIS
    for index, record in enumerate(records, start=1):
        if record.get("seq") != index:
            return JournalCheck(False, len(records), index, "sequence number out of order")
        if record.get("prev") != previous:
            return JournalCheck(False, len(records), index, "previous-hash link is broken")
        if record.get("hash") != _digest(record):
            return JournalCheck(False, len(records), index, "record content does not match its hash")
        if key is not None and _signature_rejected(record, key):
            return JournalCheck(False, len(records), index, "record signature does not match the journal key")
        previous = record["hash"]
    return JournalCheck(True, len(records))


def _witness_agrees(records: list[dict[str, Any]], witness: dict[str, Any]) -> bool:
    """The witness names the last record, or the one before it (a writer stopped in between)."""
    count = len(records)
    stated = (witness["records"], witness["hash"])
    return stated == (count, _head(records, count)) or (
        count > 0 and stated == (count - 1, _head(records, count - 1))
    )


def _check_witness(
    records: list[dict[str, Any]], witness: dict[str, Any] | None, key: str | None
) -> JournalCheck:
    count = len(records)
    if witness is None:
        if records:
            return JournalCheck(False, count, None, "head witness is missing")
        return JournalCheck(True, count)
    if key is not None:
        signature = witness.get("sig")
        if not isinstance(signature, str):
            # Also what a witness from before witnesses were signed looks like.
            return JournalCheck(
                False,
                count,
                None,
                "head witness is unsigned: an older one is signed by sealing with the key and the anchor",
            )
        expected = _sign_head(witness["records"], witness["hash"], key)
        if not hmac.compare_digest(signature, expected):
            return JournalCheck(False, count, None, "head witness is not signed with the journal key")
    if not _witness_agrees(records, witness):
        return JournalCheck(
            False,
            count,
            None,
            "head witness does not match the journal (tail removed or file replaced)",
        )
    if witness["records"] != count:
        return JournalCheck(True, count, note=NOT_WITNESSED)
    return JournalCheck(True, count)


def append_decision(
    path: Path,
    *,
    action: str,
    user: str,
    role: str,
    scenario_id: str,
    plan_hash: str | None,
    input_hash: str | None,
    reason: str = "",
    details: dict[str, Any] | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """Append one record and move the witness to it. ``JournalError`` if the journal does not verify.

    A record is not added to a chain that fails the same checks as
    ``verify_journal``: a new witness would otherwise cover a cut tail.
    """
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {ACTIONS}")
    signing_key = _journal_key(key)
    with _exclusive(path) as handle:
        try:
            handle.seek(0)
            records = _parse(handle.read(), path.name)
            witness = _read_witness(path)
        except ValueError as exc:
            raise JournalError(str(exc)) from exc
        if signing_key is None and _signed(records, witness):
            # An unsigned record would break a signed chain for every later keyed check.
            raise JournalError("the journal is signed: append with SYNAPS_PROGRAMPLAN_JOURNAL_KEY set")
        check = _verify_chain(records, signing_key)
        if check.ok:
            check = _check_witness(records, witness, signing_key)
        if not check.ok:
            where = f" at record {check.broken_at}" if check.broken_at else ""
            raise JournalError(f"{check.reason}{where}")
        if witness is None:
            # A new journal: its empty head is witnessed first, so a writer stopped
            # before its first witness leaves a journal that still verifies.
            _write_witness(path, 0, GENESIS, signing_key)
        record: dict[str, Any] = {
            "seq": len(records) + 1,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "user": user,
            "role": role,
            "action": action,
            "scenario_id": scenario_id,
            "plan_hash": plan_hash,
            "input_hash": input_hash,
            "reason": reason,
            "details": details or {},
            "prev": _head(records, len(records)),
        }
        record["hash"] = _digest(record)
        if signing_key is not None:
            record["sig"] = _sign(record["hash"], signing_key)
        handle.write((json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        handle.flush()
        # The record reaches the disk before the witness names it: the witness
        # may lag one record behind, never run ahead of the journal.
        os.fsync(handle.fileno())
        _write_witness(path, record["seq"], record["hash"], signing_key)
    return record


def verify_journal(path: Path, *, anchor: str | None = None, key: str | None = None) -> JournalCheck:
    """Chain, then the head witness, then an optional hash stored outside the journal.

    A key (argument or ``SYNAPS_PROGRAMPLAN_JOURNAL_KEY``) also requires each
    record to carry an HMAC-SHA256 of its hash, and the witness an HMAC of the
    record count and the last hash. Without a key no signature is checked, so
    an old unsigned journal still verifies. A witness one record behind is a
    writer that stopped before updating it: accepted, with ``note`` saying so.
    """
    signing_key = _journal_key(key)
    with _shared(path):
        records = _load(path)
        check = _verify_chain(records, signing_key)
        if not check.ok:
            return check
        try:
            witness = _read_witness(path)
        except ValueError as exc:
            return JournalCheck(False, len(records), None, str(exc))
    check = _check_witness(records, witness, signing_key)
    if not check.ok:
        return check
    if anchor is not None and anchor != _head(records, len(records)):
        return JournalCheck(False, len(records), None, "external anchor does not match the last record")
    if signing_key is None:
        # Without a key the chain proves only that the file agrees with itself: whoever rewrites
        # it whole, or strips the signatures of a signed one, writes a chain that agrees too.
        unchecked = SIGNATURES_NOT_CHECKED if _signed(records, witness) else AUTHENTICITY_NOT_CHECKED
        return JournalCheck(True, check.records, note="; ".join(filter(None, [check.note, unchecked])))
    return check


def seal_journal(path: Path, *, key: str | None = None, anchor: str | None = None) -> JournalCheck:
    """Write the head witness where it is missing or one record behind.

    Refuses when a witness exists and disagrees otherwise: sealing must not
    hide a truncated or replaced journal. A signed journal is sealed only with
    its key, and a missing or unsigned witness of a signed journal only
    against ``anchor``, the last hash kept outside the journal: otherwise a cut
    tail with its witness removed would be sealed as the new head. That is
    also how a witness written before witnesses were signed gets a signature.
    """
    signing_key = _journal_key(key)
    with _exclusive(path) as handle:
        handle.seek(0)
        records = _parse(handle.read(), path.name)
        check = _verify_chain(records, signing_key)
        if not check.ok:
            return check
        count = len(records)
        if anchor is not None and anchor != _head(records, count):
            return JournalCheck(False, count, None, "external anchor does not match the last record")
        try:
            witness = _read_witness(path)
        except ValueError as exc:
            return JournalCheck(False, count, None, str(exc))
        signed = signing_key is not None or any("sig" in record for record in records)
        if signed and signing_key is None:
            return JournalCheck(
                False, count, None, "journal records are signed: seal it with the journal key"
            )
        if witness is not None and not _witness_agrees(records, witness):
            return JournalCheck(False, count, None, "refusing to seal over a witness that does not match")
        current = _check_witness(records, witness, signing_key)
        if current.ok and not current.note:
            return current
        if not current.ok and signed and anchor is None:
            return JournalCheck(
                False,
                count,
                None,
                "a signed journal without a valid head witness is sealed only against --anchor, "
                "the last hash kept outside the journal",
            )
        _write_witness(path, count, _head(records, count), signing_key)
    return JournalCheck(True, count, note="head witness written for the last record")
