"""Damaged and hostile import files: an input error that names the file, never a crash.

The first part pins the cases mutation fuzzing found (each one escaped ``main``
as a traceback, or was read without a word). The second part keeps a small
seeded fuzz run in the suite: random edits of a valid XER, MSPDI and Excel file
must end with code 0 (read) or 2 (input error).
"""

from __future__ import annotations

import io
import random
import struct
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from synaps_programplan.cli import main
from synaps_programplan.io import number
from synaps_programplan.io.excel import write_excel
from synaps_programplan.synthetic import SyntheticSpec, generate
from tests.test_mspdi import _XML
from tests.test_xer import sample_xer


def _import(tmp_path: Path, name: str, data: bytes, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    source = tmp_path / name
    source.write_bytes(data)
    out = tmp_path / "program.json"
    code = main(["import", str(source), "--out", str(out), "--provenance", "experiment"])
    return code, capsys.readouterr().err


def _xer(old: str, new: str) -> bytes:
    text = sample_xer()
    assert text.count(old) == 1, old
    return text.replace(old, new).encode("cp1251")


def _xml(old: str, new: str) -> bytes:
    assert _XML.count(old) == 1, old
    return _XML.replace(old, new).encode("utf-8")


def _workbook(tmp_path: Path) -> bytes:
    path = tmp_path / "seed.xlsx"
    write_excel(generate(SyntheticSpec(projects=2, seed=1)), path)
    return path.read_bytes()


@pytest.mark.parametrize("text", ["inf", "-inf", "nan", "1e309", "abc", ""])
def test_a_number_from_a_file_is_finite(text: str) -> None:
    with pytest.raises(ValueError, match="field"):
        number(text, "field")
    assert number(" 2,5 ", "field") == 2.5


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("\t2\t1\r\n%R\t2001\t8", "\t2\tinf\r\n%R\t2001\t8", "target_qty_per_hr"),  # was OverflowError
        ("\tTT_Task\tTK_NotStart\t120\t120\t", "\tTT_Task\tTK_NotStart\tabc\t120\t", "target_drtn_hr_cnt"),
        ("PR_FS\t16", "PR_FS\tnan", "lag_hr_cnt"),
        ("Standard\t8", "Standard\t-8", "day_hr_cnt"),
    ],
)
def test_a_bad_number_in_xer_is_an_input_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], old: str, new: str, said: str
) -> None:
    """``abc`` hours used to import as a milestone; ``inf`` units crashed the import."""
    code, err = _import(tmp_path, "program.xer", _xer(old, new), capsys)
    assert code == 2
    assert said in err


@pytest.mark.parametrize(
    ("data", "said"),
    [
        (_xml("<MinutesPerDay>480</MinutesPerDay>", "<MinutesPerDay>0</MinutesPerDay>"), "MinutesPerDay"),
        (_xml('encoding="UTF-8"', 'encoding="UTF-99"'), "unknown encoding"),
        (_xml("PT24H0M0S", "PT" + "9" * 400 + "H0M0S"), "too long"),
        (_xml("<LinkLag>0</LinkLag>", "<LinkLag>1e309</LinkLag>"), "LinkLag"),
        (_xml("<MaxUnits>1</MaxUnits>", "<MaxUnits>inf</MaxUnits>"), "MaxUnits"),
    ],
)
def test_a_bad_value_in_mspdi_is_an_input_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], data: bytes, said: str
) -> None:
    """MinutesPerDay 0 divided by zero; an unknown encoding raised LookupError."""
    code, err = _import(tmp_path, "okr.xml", data, capsys)
    assert code == 2
    assert said in err


def _patch_central(data: bytes, member: str, offset: int, value: int) -> bytes:
    """Overwrite one two-byte field of a member's entry in the zip central directory."""
    at = data.index(b"PK\x01\x02")
    while data[at + 46 : at + 46 + struct.unpack("<H", data[at + 28 : at + 30])[0]] != member.encode():
        at = data.index(b"PK\x01\x02", at + 4)
    at += offset
    return data[:at] + struct.pack("<H", value) + data[at + 2 :]


def _corrupt_member(data: bytes, member: str) -> bytes:
    """Overwrite the middle of one deflated member, keeping the zip directory intact."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo(member)
    header = info.header_offset
    name_len, extra_len = struct.unpack("<HH", data[header + 26 : header + 30])
    start = header + 30 + name_len + extra_len
    middle = start + info.compress_size // 3
    return data[:middle] + b"\xff" * 24 + data[middle + 24 :]


def test_a_damaged_workbook_is_an_input_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A broken deflate stream raised zlib.error, an unsupported zip NotImplementedError."""
    seed = _workbook(tmp_path)
    sheet = next(n for n in zipfile.ZipFile(io.BytesIO(seed)).namelist() if n.startswith("xl/worksheets/"))
    for data in (
        _corrupt_member(seed, sheet),
        _patch_central(seed, "xl/workbook.xml", 6, 0xFF),  # version needed to extract: 25.5
        _patch_central(seed, "xl/workbook.xml", 8, 0x41),  # flag bits: strong encryption
    ):
        code, err = _import(tmp_path, "program.xlsx", data, capsys)
        assert code == 2
        assert "program.xlsx" in err


@pytest.mark.parametrize(("value", "said"), [(2.7, "whole number"), (True, "not a number")])
def test_a_whole_number_column_does_not_round_quietly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: object, said: str
) -> None:
    """2.7 working days used to become 2 without a word."""
    book = load_workbook(io.BytesIO(_workbook(tmp_path)))
    tasks = book["Tasks"]
    column = next(c.column for c in tasks[1] if c.value == "duration_wd")
    tasks.cell(2, column).value = value
    buffer = io.BytesIO()
    book.save(buffer)
    code, err = _import(tmp_path, "program.xlsx", buffer.getvalue(), capsys)
    assert code == 2
    assert said in err


_VALUES = ["", "-1", "0", "0.5", "1e309", "nan", "inf", "99999999999999999999", "abc", "x" * 2000]
_VALUES += ["2026-02-30 08:00", "0000-00-00 00:00", "2026-13-01T00:00:00", "PT-5H0M0S", "%T", "%R"]


def _mutate(text: str, rng: random.Random, xer: bool) -> str:
    for _ in range(rng.randint(1, 3)):
        lines = text.splitlines(keepends=True)
        op = rng.randrange(5)
        if op == 0 and lines:
            del lines[rng.randrange(len(lines))]
        elif op == 1 and lines:
            lines.insert(rng.randrange(len(lines) + 1), rng.choice(lines))
        elif op == 2 and text:
            return text[: rng.randrange(len(text))]
        elif xer:
            rows = [i for i, line in enumerate(lines) if line.startswith(("%R", "%F", "ERMHDR"))]
            i = rng.choice(rows)
            cells = lines[i].rstrip("\r\n").split("\t")
            cells[rng.randrange(len(cells))] = rng.choice(_VALUES)
            lines[i] = "\t".join(cells) + "\r\n"
        else:
            opens = [i for i, ch in enumerate(text) if ch == ">" and text[i + 1 : i + 2] not in ("<", "")]
            if opens:
                start = rng.choice(opens) + 1
                end = text.find("<", start)
                if end > 0:
                    return text[:start] + rng.choice(_VALUES) + text[end:]
        text = "".join(lines)
    return text


@pytest.mark.parametrize(("name", "cases"), [("program.xer", 150), ("okr.xml", 150)])
def test_random_edits_of_a_text_file_never_crash_the_import(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, cases: int
) -> None:
    rng = random.Random(20261219)
    xer = name.endswith(".xer")
    seed = sample_xer() if xer else _XML
    codes = set()
    for _ in range(cases):
        text = _mutate(seed, rng, xer)
        code, _ = _import(tmp_path, name, text.encode("cp1251" if xer else "utf-8", errors="replace"), capsys)
        codes.add(code)
    assert codes <= {0, 2}
    assert codes == {0, 2}, "the run should both read and refuse files"


def test_random_edits_of_a_workbook_never_crash_the_import(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(20261219)
    seed = _workbook(tmp_path)
    codes = set()
    for _ in range(30):
        if rng.random() < 0.4:
            data = bytearray(seed)
            for _ in range(rng.randint(1, 12)):
                data[rng.randrange(len(data))] = rng.randrange(256)
            raw = bytes(data)
        else:
            book = load_workbook(io.BytesIO(seed))
            for _ in range(rng.randint(1, 4)):
                sheet = rng.choice(book.worksheets)
                row = rng.randint(1, sheet.max_row + 1)
                col = rng.randint(1, sheet.max_column)
                sheet.cell(row, col).value = rng.choice([*_VALUES, None, -1, 1.5, 10**30, True])
            buffer = io.BytesIO()
            book.save(buffer)
            raw = buffer.getvalue()
        code, _ = _import(tmp_path, "program.xlsx", raw, capsys)
        codes.add(code)
    assert codes <= {0, 2}
