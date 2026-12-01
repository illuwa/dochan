import importlib
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dochan.office_binary import xls
from scripts.xls_rust_pilot import decode_cell_records

from test_xls_reader import (
    _blank, _bof, _boundsheet, _labelsst, _mulblank, _mulrk, _number,
    _record, _row_record, _sst,
)


@pytest.fixture
def native():
    # Imported directly so the native decoder is exercised even when DOCHAN_DISABLE_ACCEL=1
    # selects the Python parser; the module only exists in DOCHAN_BUILD_ACCEL=1 builds.
    try:
        return importlib.import_module("dochan.office_binary._xls_sheet_rust_pilot")
    except ImportError:
        pytest.skip("Rust XLS extension is not built")


def test_decode_cell_records_matches_reference(native):
    data = (
        _row_record(5) + _blank(5, 12) + _labelsst(5, 14, 0)
        + _mulblank(5, 15, 28) + _mulrk(5, 40, [3, 7])
        + _number(6, 8, -1.5) + _record(0x000A) + _blank(10, 2)
    )
    assert native.decode_cell_records(data) == decode_cell_records(data)
    assert native.decode_cell_records(data[:-150]) == decode_cell_records(data[:-150])


def test_large_sheet_uses_native_path_and_preserves_document(native, monkeypatch):
    cells = b"".join(
        _row_record(row) + _labelsst(row, 0, 0) + _mulblank(row, 1, 15)
        + _mulrk(row, 1, [3, 7])
        for row in range(1450)
    )
    sheet = _bof() + cells + _record(0x000A)
    globals_start = _bof() + _sst(["record"])
    offset = len(globals_start) + len(_boundsheet(0, "Pilot")) + len(_record(0x000A))
    data = globals_start + _boundsheet(offset, "Pilot") + _record(0x000A) + sheet
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: None)
    expected = xls.parse_biff_workbook(data)

    class Observed:
        consumed = 0

        def SheetCellReader(self, *args):
            reader = native.SheetCellReader(*args)

            def read(offset):
                end = reader.apply(offset)
                self.consumed += end - offset
                return end

            return SimpleNamespace(apply=read)

    observed = Observed()
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: observed)
    actual = xls.parse_biff_workbook(data)
    assert observed.consumed > 64 * 1024
    assert actual == expected
    assert list(actual.errors) == list(expected.errors)


def test_native_prefix_preserves_python_fallback_and_limit_diagnostics(native, monkeypatch):
    data = (
        _row_record(0) + _labelsst(0, 0, 0) + _blank(0, 0)
        + _mulblank(0, 1, 3) + _number(0, 1, 17.5) + _record(0x000A)
    )
    monkeypatch.setattr(xls, "_RUST_PILOT_MIN_BYTES", 0)
    monkeypatch.setattr(xls, "MAX_BIFF_DENSE_CELLS", 3)

    def parse():
        sheet = xls._SheetInfo(name="Pilot", offset=1)
        xls._parse_sheet_records(data, sheet, ["text"], {0: '"ID:"@'}, [0], [], [], [])
        return sheet

    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: None)
    expected = parse()
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: native)
    actual = parse()
    assert actual == expected
    assert actual.cells[(0, 0)] == "ID:text"
    assert any("cell limit exceeded" in error for error in actual.errors)


def test_native_numbers_preserve_display_and_original_bits(native, monkeypatch):
    values = [0.0, -0.0, 1.5, -123456789012345.0, 999999999999999.0, 1e15]
    data = b"".join(_number(0, col, value) for col, value in enumerate(values))
    monkeypatch.setattr(xls, "_RUST_PILOT_MIN_BYTES", 0)

    def parse():
        sheet = xls._SheetInfo(name="Pilot", offset=1)
        xls._parse_sheet_records(data, sheet, [], {}, [], [], [], [])
        return sheet

    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: None)
    expected = parse()
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: native)
    actual = parse()
    for col in range(len(values)):
        lhs, rhs = actual.cells[(0, col)], expected.cells[(0, col)]
        assert type(lhs) is type(rhs) is xls._NumericString
        assert (lhs, lhs.number.hex(), lhs.number_format) == (rhs, rhs.number.hex(), rhs.number_format)
    assert actual.errors == expected.errors


def test_large_table_reuses_column_labels_without_changing_provenance(monkeypatch):
    sheet = xls._SheetInfo(name="Pilot", offset=1)
    sheet.cells = {(104, 24): "Y", (105, 25): "Z", (109, 26): "AA", (110, 255): "IV"}
    sheet.comments[(104, 24)] = "note"
    sheet.hyperlinks[(105, 25)] = "https://example.org"
    expected = xls._sheet_to_table(sheet, "Workbook#Pilot")
    calls = []
    cell_ref = xls._cell_ref

    def observed(row, col):
        calls.append((row, col))
        return cell_ref(row, col)

    monkeypatch.setattr(xls, "_cell_ref", observed)
    actual = xls._sheet_to_table(sheet, "Workbook#Pilot", batch_cell_refs=True)

    assert actual == expected
    assert calls == [(0, col) for col in range(256)]
    assert actual.rows[109][26].provenance.cell == "AA110"
    assert actual.rows[110][255].provenance.cell == "IV111"


def test_full_sheet_stops_calling_native_and_keeps_the_limit_diagnostic(native, monkeypatch):
    data = b"".join(_labelsst(0, col, 0) for col in range(12)) + _labelsst(0, 1, 1)
    monkeypatch.setattr(xls, "_RUST_PILOT_MIN_BYTES", 0)
    monkeypatch.setattr(xls, "MAX_BIFF_DENSE_CELLS", 2)

    def parse():
        sheet = xls._SheetInfo(name="Pilot", offset=1)
        xls._parse_sheet_records(data, sheet, ["value", "changed"], {}, [], [], [], [])
        return sheet

    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: None)
    expected = parse()
    calls = []

    def open_reader(*args):
        reader = native.SheetCellReader(*args)

        def read(offset):
            calls.append(offset)
            return reader.apply(offset)

        return SimpleNamespace(apply=read)

    observed = SimpleNamespace(SheetCellReader=open_reader)
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: observed)
    actual = parse()
    assert actual == expected
    assert actual.cells[(0, 1)] == "changed"
    assert len(actual.errors) == 1
    assert calls == [0]


def test_large_sheet_reuses_general_display_without_sharing_numeric_cells(native, monkeypatch):
    value = 1.234567890123456
    data = b"".join(_number(0, col, value) for col in range(12)) + _number(0, 12, float("inf"))
    monkeypatch.setattr(xls, "_RUST_PILOT_MIN_BYTES", 0)

    def parse():
        sheet = xls._SheetInfo(name="Pilot", offset=1)
        xls._parse_sheet_records(data, sheet, [], {}, [], [], [], [])
        return sheet

    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: None)
    expected = parse()
    converted = []
    display = xls._display_number_with_format

    def observe(number, *args, **kwargs):
        converted.append(number)
        return display(number, *args, **kwargs)

    monkeypatch.setattr(xls, "_display_number_with_format", observe)
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: native)
    actual = parse()
    assert actual == expected
    assert actual.cells[(0, 0)] is not actual.cells[(0, 1)]
    assert actual.cells[(0, 0)].number.hex() == value.hex()
    assert converted.count(value) == 1
    assert len(converted) == 2


def _backend_in_subprocess(**environment):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (f"import sys; sys.path.insert(0, {root!r}); "
            "from dochan.office_binary import xls; print(xls.XLS_SHEET_BACKEND)")
    env = {key: value for key, value in os.environ.items()
           if key not in ("DOCHAN_DISABLE_ACCEL", "DOCHAN_XLS_RUST_PILOT", "PYTHONPATH")}
    env.update(environment)
    # nosemgrep: dangerous-subprocess-use-audit
    return subprocess.run([sys.executable, "-I", "-c", code], env=env, cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_backend_is_native_by_default_and_every_switch_returns_to_python():
    try:
        importlib.import_module("dochan.office_binary._xls_sheet_rust_pilot")
        built = True
    except ImportError:
        built = False
    assert _backend_in_subprocess() == ("rust" if built else "python")
    assert _backend_in_subprocess(DOCHAN_DISABLE_ACCEL="1") == "python"
    assert _backend_in_subprocess(DOCHAN_XLS_RUST_PILOT="0") == "python"


def test_missing_extension_keeps_the_python_parser(monkeypatch):
    monkeypatch.setattr(xls, "_xls_sheet_rust_pilot", None)
    assert xls._load_xls_rust_pilot() is None
    data = _row_record(0) + _number(0, 0, 2.5) + _record(0x000A)
    monkeypatch.setattr(xls, "_RUST_PILOT_MIN_BYTES", 0)
    sheet = xls._SheetInfo(name="Pilot", offset=1)
    xls._parse_sheet_records(data, sheet, [], {}, [], [], [], [])
    assert str(sheet.cells[(0, 0)]) == "2.5"


def test_native_tables_are_built_once_per_workbook_and_capped():
    formats, fonts = {5: "0.00"}, []
    xf_formats, xf_fonts = [5] * 70000, [0] * 70000
    first = xls._rust_xf_tables(formats, xf_formats, xf_fonts, fonts)
    assert xls._rust_xf_tables(formats, xf_formats, xf_fonts, fonts) is first
    assert len(first[0]) == len(first[1]) == 0x10000
    assert first[0][0] == "0.00"
    other = xls._rust_xf_tables({}, [0], [0], [])
    assert other is not first and len(other[0]) == 1


def test_native_panic_becomes_an_ordinary_parse_error(monkeypatch):
    class PanicException(BaseException):
        pass

    class Broken:
        @staticmethod
        def SheetCellReader(*args):
            raise PanicException("boom")

    monkeypatch.setattr(xls, "_RUST_PILOT_MIN_BYTES", 0)
    monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: Broken)
    sheet = xls._SheetInfo(name="Pilot", offset=1)
    with pytest.raises(RuntimeError):
        xls._parse_sheet_records(_row_record(0) + _number(0, 0, 1.0), sheet, [], {}, [], [], [], [])
    with pytest.raises(KeyboardInterrupt):
        class Interrupted:
            @staticmethod
            def SheetCellReader(*args):
                raise KeyboardInterrupt()
        monkeypatch.setattr(xls, "_load_xls_rust_pilot", lambda: Interrupted)
        xls._parse_sheet_records(_row_record(0) + _number(0, 0, 1.0), sheet, [], {}, [], [], [], [])
