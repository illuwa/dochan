"""Regression coverage for the XLSX cell and shared number-format hot paths."""
import pytest

from dochan.ooxml.xlsx import XLSXReader
from dochan.spreadsheet_format import SpreadsheetNumberFormatter
from dochan.utils import safe_xml


def test_numeric_cell_resolves_its_style_once(monkeypatch):
    reader = XLSXReader()
    original = reader._cell_format
    styles_read = []

    def counted(cell, styles):
        styles_read.append(cell.get("s"))
        return original(cell, styles)

    monkeypatch.setattr(reader, "_cell_format", counted)
    cell = safe_xml.fromstring('<c s="0"><v>1.25</v></c>')
    assert reader._cell_value_text(cell, [], ["0.00"], {}) == "1.25"
    assert styles_read == ["0"]


@pytest.mark.parametrize(("value", "expected"), [
    ("-0", "0"),
    ("123456789012345", "123456789012345"),
    ("999999999999999.5", "1E+15"),
    ("0.00001", "0.00001"),
    ("1e-9", "0.000000001"),
    ("1e-10", "1E-10"),
    ("000120.5000", "120.5"),
    ("1e400", "1e400"),
    ("invalid", "invalid"),
])
def test_general_display_and_warning(value, expected):
    formatter = SpreadsheetNumberFormatter()
    formatter._errors = []
    assert formatter._format_cell_value(value, "gEnErAl") == expected
    assert formatter._errors == (
        ["WARN: spreadsheet formatted numeric value is out of range: 1e400"]
        if value == "1e400" else []
    )


@pytest.mark.parametrize(("fmt", "expected"), [
    ('0"units"', ['0"units"']),
    ('0";";(0);', ['0";"', "(0)", ""]),
    (r"0\;;0_;;0*;", [r"0\;", "0_;", "0*;"]),
])
def test_format_sections_preserve_quoted_and_escaped_separators(fmt, expected):
    assert SpreadsheetNumberFormatter()._format_sections(fmt) == expected


def test_every_format_of_one_document_is_classified_once(monkeypatch):
    """서식이 많은 파일에서도 셀마다 다시 분류하지 않는다(상한에 걸려 캐시가 멈추던 회귀)."""
    formatter = SpreadsheetNumberFormatter()
    classified = []
    original = formatter._decimal_places
    monkeypatch.setattr(formatter, "_decimal_places", lambda fmt: classified.append(fmt) or original(fmt))
    formats = [f'0.00"u{index}"' for index in range(4200)]
    for fmt in formats:
        formatter._format_metadata(fmt)
    first_pass = len(classified)
    for fmt in formats[-100:]:
        formatter._format_metadata(fmt)
    assert first_pass >= len(formats)
    assert len(classified) == first_pass
