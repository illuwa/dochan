import importlib
import os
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
    if os.environ.get("DOCHAN_XLS_RUST_PILOT") != "1":
        pytest.skip("optional Rust XLS pilot is disabled")
    return importlib.import_module("dochan.office_binary._xls_sheet_rust_pilot")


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
    original = xls._load_xls_rust_pilot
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
    assert original() is native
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
