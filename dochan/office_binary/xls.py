"""Native XLS BIFF reader."""
from functools import lru_cache
from math import isfinite
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from dochan import cfb
from ..cfb import append_recovery_warnings

from .structure import is_encrypted_container
from .summary_info import prepend_summary
from .xls_hyperlink import parse_hlink
from .xls_notes import MAX_DRAWING_OBJECTS, MAX_SHEET_NOTE_CHARS, object_header, read_txo_text
from .xls_chart import parse_chart_substreams
from .xls_drawing import XlsDrawingReader, drawing_text_elements
from .xls_ftab import FUNCTION_NAMES, FIXED_ARGUMENT_COUNTS
from .xls_formula import BoundedErrors, FormulaContext, FormulaDataError, FormulaName, ExtraReader, warn as formula_warn
from ..conversion import Provenance
from ..spreadsheet_format import BUILTIN_NUM_FORMATS, SpreadsheetNumberFormatter
from ..model.document import Document, Paragraph, Section, TextRun
from ..model.table import Cell, Table
from ..utils.bounded_io import (
    BoundedIOError,
    ByteBudget,
    MAX_OLE_DOCUMENT_SIZE,
    MAX_OLE_STREAM_SIZE,
    ResourceLimitError,
    read_ole_stream,
    validate_file_size,
)

# BIFF 의 DIMENSION/ROW 레코드는 생성기가 주장하는 값이라 신뢰할 수 없다.
# 그대로 믿으면 1KB 파일로 수천만 셀을 만들게 된다. 다만 실제 셀이 뒷받침하는 격자는
# 정당한 데이터이므로(실측: 27만 셀이 빽빽이 찬 시트가 존재한다) 두 기준을 나눠 쓴다.
# 상한은 파싱 속도가 아니라 출력 직렬화 비용이 결정한다. 실측상 셀 45만 개면
# to_json 하나에 26초가 걸린다(셀마다 dict 를 만들기 때문). 30만을 절대 상한으로 둔다.
MAX_SHEET_CELLS = 300_000
SPARSE_GRID_FACTOR = 4           # 격자가 내용 있는 셀 수의 이 배를 넘으면 대부분이 빈 칸이다
MAX_SPARSE_GRID_CELLS = 30_000   # 내용이 넓게 흩어진 격자는 더 공격적으로 자른다
MAX_WORKBOOK_CELLS = 600_000     # 워크북 전체 총량. 시트를 여럿 두는 우회를 막는다
# One SST string can fill many LABELSST cells, so a small stream could render
# billions of characters. Total cell text is bounded by the stream size (same
# rule as the XLSX reader; public workbooks peak near 2.3 million characters).
MIN_CELL_TEXT_CHARS = 8 * 1024 * 1024
CELL_TEXT_CHARS_PER_INPUT_BYTE = 4
MAX_SHEET_COLS = 256          # BIFF8 의 열 상한
MAX_RANGE_FILL_CELLS = 100_000  # MERGEDCELLS/HLINK 가 선언한 범위로 채울 수 있는 총 셀 수
MAX_EMPTY_GRID_CELLS = 1_000     # 내용 없는 격자를 표로 만들 최대 크기
MAX_RICH_RUNS = 100_000          # Workbook-wide materialized formatting runs.
MAX_RICH_BYTES = 16 * 1024 * 1024
MAX_NUMBER_FORMAT_CACHE = 4096


@dataclass
class _SheetInfo:
    name: str
    offset: int
    visibility: int = 0
    cells: Dict[Tuple[int, int], str] = field(default_factory=dict)
    cell_fonts: Dict[Tuple[int, int], Tuple[bool, bool, bool, bool]] = field(default_factory=dict)
    cell_rich: Dict[Tuple[int, int], list] = field(default_factory=dict)
    formula_values: Dict[Tuple[int, int], object] = field(default_factory=dict)
    hyperlinks: Dict[Tuple[int, int], str] = field(default_factory=dict)
    comments: Dict[Tuple[int, int], str] = field(default_factory=dict)
    drawing_objects: List[Tuple[int, int, str, int]] = field(default_factory=list)
    header: str = ""
    footer: str = ""
    merged_ranges: List[Tuple[int, int, int, int]] = field(default_factory=list)
    merged_cell_work: int = 0
    row_indices: Set[int] = field(default_factory=set)
    col_indices: Set[int] = field(default_factory=set)
    dimension: Optional[Tuple[int, int, int, int]] = None
    errors: List[str] = field(default_factory=BoundedErrors)


@dataclass
class _DefinedName:
    name: str
    tokens: bytes = b""
    scope: int = 0
    extra: bytes = b""
    hidden: bool = False


MAX_BIFF_ROWS = 65536
MAX_BIFF_COLUMNS = 256
MAX_BIFF_RANGE_CELLS = 200000
MAX_BIFF_DENSE_CELLS = 200000


def _valid_biff_range(first_row: int, last_row: int, first_col: int, last_col: int) -> bool:
    return (
        0 <= first_row <= last_row < MAX_BIFF_ROWS
        and 0 <= first_col <= last_col < MAX_BIFF_COLUMNS
    )


def _biff_range_area(first_row: int, last_row: int, first_col: int, last_col: int) -> int:
    return (last_row - first_row + 1) * (last_col - first_col + 1)


def _append_sheet_error_once(sheet: _SheetInfo, message: str) -> None:
    if message not in sheet.errors:
        sheet.errors.append(message)


def _reserve_sheet_cells(
    sheet: _SheetInfo,
    coordinates: Iterable[Tuple[int, int]],
    context: str,
) -> bool:
    new_cell_count = 0
    for row, col in coordinates:
        if not _valid_biff_range(row, row, col, col):
            _append_sheet_error_once(
                sheet,
                f"ERR: XLS {context} cell out of bounds: row={row}, col={col}",
            )
            return False
        if (row, col) in sheet.cells:
            continue
        new_cell_count += 1
        if len(sheet.cells) + new_cell_count > MAX_BIFF_DENSE_CELLS:
            _append_sheet_error_once(
                sheet,
                "ERR: XLS cell limit exceeded: "
                f"{len(sheet.cells) + new_cell_count} > {MAX_BIFF_DENSE_CELLS}",
            )
            return False
    return True


def _set_sheet_cell(
    sheet: _SheetInfo,
    row: int,
    col: int,
    value: str,
    context: str,
    *,
    overwrite: bool = True,
) -> bool:
    coordinate = (row, col)
    if not _reserve_sheet_cells(sheet, (coordinate,), context):
        return False
    if overwrite or coordinate not in sheet.cells:
        sheet.cells[coordinate] = value
    return True


def _cell_ref(row: int, col: int) -> str:
    letters = ""
    value = col + 1
    while value:
        value, rem = divmod(value - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return f"{letters}{row + 1}"


def _format_number(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return str(value)


_BIFF_ERROR_NAMES = {
    0x00: "#NULL!",
    0x07: "#DIV/0!",
    0x0F: "#VALUE!",
    0x17: "#REF!",
    0x1D: "#NAME?",
    0x24: "#NUM!",
    0x2A: "#N/A",
}


def _format_biff_error(value: int) -> str:
    return _BIFF_ERROR_NAMES.get(value, f"#ERR{value}")


class _NumericString(str):
    """원시 수치와 서식을 차트까지 보존하되 기존 셀 문자열 계약은 유지한다."""

    def __new__(cls, text, number=None, number_format=""):
        instance = super().__new__(cls, text)
        instance.number = number
        instance.number_format = number_format
        return instance


def _format_number_with_format(value: float, format_string: str = "", date_1904: bool = False,
                               formatter=None) -> str:
    return _NumericString(_display_number_with_format(value, format_string, date_1904, formatter),
                          value, format_string)


def _display_number_with_format(value: float, format_string: str = "", date_1904: bool = False,
                                formatter=None) -> str:
    raw = _format_number(value)
    formatter = formatter if formatter is not None else _number_formatter(date_1904)
    cache = getattr(formatter, "_format_metadata_cache", None)
    if cache is not None and len(cache) >= MAX_NUMBER_FORMAT_CACHE:
        cache.clear()
    # BIFF sheets commonly repeat the same numeric value and display format
    # thousands of times. Cache only the plain formatter used by this reader;
    # custom subclasses may rely on per-call side effects.
    if type(formatter) is not SpreadsheetNumberFormatter or not isinstance(format_string, str):
        return formatter._format_cell_value(raw, format_string)
    errors = getattr(formatter, "_errors", None)
    display_cache = getattr(formatter, "_display_value_cache", None)
    if display_cache is None or getattr(formatter, "_display_value_cache_errors", None) is not errors:
        display_cache = {}
        formatter._display_value_cache = display_cache
        formatter._display_value_cache_errors = errors
    key = (raw, format_string, getattr(formatter, "_date_1904", date_1904),
           getattr(formatter, "_format_warning_source", None))
    if key in display_cache:
        return display_cache[key]
    before = len(errors) if errors is not None else 0
    rendered = formatter._format_cell_value(raw, format_string)
    if errors is None or len(errors) == before:
        if len(display_cache) >= MAX_NUMBER_FORMAT_CACHE:
            display_cache.clear()
        display_cache[key] = rendered
    return rendered


def _display_text_with_format(value: str, format_string: str, formatter=None) -> str:
    if not format_string:
        return value
    formatter = formatter if formatter is not None else _number_formatter(False)
    shown = formatter._format_text_cell_value(value, format_string)
    return value if shown == value else shown


@lru_cache(maxsize=2)
def _number_formatter(date_1904: bool) -> SpreadsheetNumberFormatter:
    formatter = SpreadsheetNumberFormatter()
    formatter._date_1904 = date_1904
    return formatter


def _decode_rk(raw: int) -> float:
    value = raw >> 2
    if raw & 0x02:
        if value & 0x20000000:
            value -= 0x40000000
        decoded = float(value)
    else:
        # RkNumber keeps the HIGH 30 IEEE-754 bits; low 34 bits are zero.
        packed = b"\x00\x00\x00\x00" + (raw & 0xFFFFFFFC).to_bytes(4, "little")
        decoded = struct.unpack("<d", packed)[0]
    if raw & 0x01:
        decoded /= 100
    return decoded


def _read_short_string(data: bytes, offset: int = 0) -> Tuple[str, int]:
    if offset + 3 > len(data):
        return "", len(data)
    char_count = struct.unpack_from("<H", data, offset)[0]
    flags = data[offset + 2]
    offset += 3
    rich_text_runs = 0
    extension_size = 0
    if flags & 0x08:
        if offset + 2 > len(data):
            return "", len(data)
        rich_text_runs = struct.unpack_from("<H", data, offset)[0]
        offset += 2
    if flags & 0x04:
        if offset + 4 > len(data):
            return "", len(data)
        extension_size = struct.unpack_from("<I", data, offset)[0]
        offset += 4
    is_utf16 = flags & 0x01
    byte_count = char_count * (2 if is_utf16 else 1)
    raw = data[offset:offset + byte_count]
    offset += byte_count
    if is_utf16:
        text = raw.decode("utf-16-le", errors="replace")
    else:
        text = raw.decode("cp1252", errors="replace")
    offset += rich_text_runs * 4 + extension_size
    return text, min(offset, len(data))


def _read_biff8_label_text(data: bytes, offset: int = 0) -> str:
    if offset + 3 > len(data):
        return ""
    char_count = struct.unpack_from("<H", data, offset)[0]
    flags = data[offset + 2]
    byte_count = char_count * (2 if flags & 0x01 else 1)
    if offset + 3 + byte_count > len(data):
        raw = data[offset + 2:offset + 2 + char_count]
        return raw.decode("cp1252", errors="replace")
    text, _ = _read_short_string(data, offset)
    return text


def _read_biff_label_text(data: bytes, offset: int = 0) -> str:
    if offset >= len(data):
        return ""
    char_count = data[offset]
    raw = data[offset + 1:offset + 1 + char_count]
    return raw.decode("cp1252", errors="replace")


def _read_formula_string_result_text(record_type: int, data: bytes) -> str:
    if record_type == 0x0007 and data and data[0] == len(data) - 1:
        return _read_biff_label_text(data)
    return _read_biff8_label_text(data)


def _decode_legacy_name(raw: bytes, codepage: str) -> str:
    try:
        return raw.decode(codepage, errors='replace')
    except LookupError:
        return raw.decode('cp1252', errors='replace')


def _read_boundsheet_name(data: bytes, biff_version: int = 0x0600,
                          codepage: str = 'cp1252') -> str:
    if len(data) < (7 if biff_version == 0x0500 else 8):
        return "Sheet"
    name_len = data[6]
    if biff_version == 0x0500:
        return _decode_legacy_name(data[7:7 + name_len], codepage)
    flags = data[7]
    raw = data[8:]
    if flags & 0x01:
        return raw[:name_len * 2].decode("utf-16-le", errors="replace")
    return raw[:name_len].decode("cp1252", errors="replace")


def _read_boundsheet_visibility(data: bytes) -> int:
    if len(data) < 6:
        return 0
    return struct.unpack_from("<H", data, 4)[0] & 0x0003


def _iter_records(data: bytes, offset: int = 0):
    while offset + 4 <= len(data):
        record_type, size = struct.unpack_from("<HH", data, offset)
        payload_start = offset + 4
        payload_end = payload_start + size
        if payload_end > len(data):
            payload_end = len(data)
            next_offset = _recover_next_record_offset(data, payload_start + 1)
            if next_offset is not None and next_offset <= payload_end:
                yield offset, record_type, bytes(data[payload_start:next_offset])
                offset = next_offset
                continue
            yield offset, record_type, bytes(data[payload_start:payload_end])
            break
        yield offset, record_type, bytes(data[payload_start:payload_end])
        offset = payload_end


def _recover_next_record_offset(data: bytes, start: int) -> Optional[int]:
    if start >= len(data) - 3:
        return None

    for candidate in range(start, len(data) - 3):
        if candidate + 4 > len(data):
            return None
        next_record_type, next_size = struct.unpack_from("<HH", data, candidate)
        if next_record_type == 0:
            continue
        if candidate + 4 + next_size <= len(data):
            return candidate
    return None


def parse_biff_workbook(data: bytes, workbook_stream: str = "Workbook",
                        embedded_chart_offset=None, chart_budget=None) -> Document:
    doc = Document(source_format="xls", errors=BoundedErrors())
    normalized_stream = workbook_stream or "Workbook"
    sheets: List[_SheetInfo] = []
    shared_strings: List[str] = []
    formats: Dict[int, str] = {}
    xf_formats: List[int] = []
    fonts: List[Tuple[bool, bool, bool, bool]] = []
    xf_fonts: List[int] = []
    external_sheets: List[Tuple[int, int]] = []
    formula_context = FormulaContext()
    defined_name_records: List[_DefinedName] = []
    date_1904 = False

    records = list(_iter_records(data))
    # Workbook BOF, not the stream name, distinguishes BIFF5/7 from BIFF8.
    if records and records[0][1] == 0x0809 and len(records[0][2]) >= 2:
        formula_context.biff_version = struct.unpack_from('<H', records[0][2])[0]
    for _, record_type, record_data in records:
        if record_type == 0x0042 and len(record_data) >= 2:  # CODEPAGE
            codepage = struct.unpack_from('<H', record_data)[0]
            formula_context.codepage = ('mac_roman' if codepage in (10000, 32768)
                                        else 'cp1252' if codepage == 32769
                                        else 'utf-16-le' if codepage == 1200
                                        else 'cp%d' % codepage)
            break
    index = 0
    in_workbook_globals = True
    while index < len(records):
        offset, record_type, record_data = records[index]
        if record_type == 0x000A:
            in_workbook_globals = False
        if record_type == 0x0085 and len(record_data) >= 8:  # BOUNDSHEET
            sheet_offset = struct.unpack_from("<I", record_data, 0)[0]
            sheets.append(
                _SheetInfo(
                    name=_read_boundsheet_name(record_data, formula_context.biff_version,
                                               formula_context.codepage),
                    offset=sheet_offset,
                    visibility=_read_boundsheet_visibility(record_data),
                )
            )
        elif record_type == 0x00FC and len(record_data) >= 8:  # SST
            sst_segments = [record_data]
            while index + 1 < len(records) and records[index + 1][1] == 0x003C:  # CONTINUE
                index += 1
                sst_segments.append(records[index][2])
            shared_strings = _parse_sst_segments(sst_segments)
        elif (record_type == 0x0016 and formula_context.biff_version == 0x0500
              and in_workbook_globals and len(record_data) >= 2):  # EXTERNCOUNT
            formula_context.legacy_extern_count = min(
                struct.unpack_from('<H', record_data)[0], 65535)
        elif record_type == 0x0017 and len(record_data) >= 2:  # EXTERNSHEET
            if formula_context.biff_version == 0x0500:
                if in_workbook_globals:
                    formula_context.add_legacy_externsheet(record_data, doc.errors)
            else:
                external_sheets.extend(_parse_externsheet(record_data))
        elif record_type == 0x01AE:  # SupBook
            formula_context.add_supbook(record_data, doc.errors)
        elif record_type == 0x0023:  # EXTERNNAME belongs to the preceding SupBook.
            formula_context.add_externname(record_data, doc.errors)
        elif record_type == 0x01B9 and formula_context.biff_version == 0x0600:  # Lel
            formula_context.add_deleted_label(record_data, doc.errors)
        elif record_type == 0x0018:  # NAME indices include malformed entries.
            defined_name = _read_name_record(record_data, formula_context.biff_version,
                                             formula_context.codepage)
            defined_name_records.append(defined_name)
            if not defined_name.name:
                formula_warn(doc.errors, 'invalid NAME record')
        elif record_type == 0x0022 and len(record_data) >= 2:  # DATEMODE
            date_1904 = bool(struct.unpack_from("<H", record_data, 0)[0])
        elif record_type == 0x041E and len(record_data) >= 3:  # FORMAT
            format_index = struct.unpack_from("<H", record_data, 0)[0]
            if 0 < formula_context.biff_version < 0x0600:
                formats[format_index] = _decode_legacy_name(
                    record_data[3:3 + record_data[2]], formula_context.codepage)
            elif len(record_data) >= 5:
                formats[format_index] = _read_biff8_label_text(record_data, 2)
        elif record_type == 0x0031 and len(record_data) >= 11:  # FONT
            grbit = struct.unpack_from("<H", record_data, 2)[0]
            bls = struct.unpack_from("<H", record_data, 6)[0]
            uls = record_data[10]
            fonts.append((
                bls >= 600,              # 굵기 400=일반, 700=굵게
                bool(grbit & 0x0002),    # 이탤릭
                uls != 0,                # 밑줄
                bool(grbit & 0x0008),    # 취소선
            ))
        elif record_type == 0x00E0 and len(record_data) >= 4:  # XF
            xf_formats.append(struct.unpack_from("<H", record_data, 2)[0])
            xf_fonts.append(struct.unpack_from("<H", record_data, 0)[0])
        index += 1

    del records  # Sheet parsing uses views; do not retain a second payload copy.

    if not sheets:
        sheets.append(_SheetInfo(name="Sheet1", offset=0))

    sheets = [sheet for sheet in sheets if 0 <= sheet.offset < len(data)]
    if not sheets:
        sheets.append(_SheetInfo(name="Sheet1", offset=0))

    unique_sheets = []
    seen_offsets = set()
    for sheet in sheets:
        if sheet.offset not in seen_offsets:
            seen_offsets.add(sheet.offset)
            unique_sheets.append(sheet)

    sorted_sheets = sorted(unique_sheets, key=lambda sheet: sheet.offset)
    sheet_names = [sheet.name for sheet in unique_sheets]
    internal_supbooks = {i for i, book in enumerate(formula_context.books) if book.kind == 'internal'}
    if not formula_context.books:
        # Older BIFF and legacy synthetic records have no SupBook table.
        external_sheets = [(first, last) for _, first, last in external_sheets]
    defined_names = [defined_name.name for defined_name in defined_name_records]
    formula_context.xtis = external_sheets
    formula_context.sheets = sheet_names
    formula_context.names = defined_name_records
    defined_name_elements = _defined_name_elements(
        defined_name_records,
        external_sheets,
        sheet_names,
        defined_names,
        path=normalized_stream,
        errors=doc.errors, internal_supbooks=internal_supbooks, formula_context=formula_context,
    )
    sheet_streams = []
    rich_cache = {}
    rich_budget = [MAX_RICH_RUNS, MAX_RICH_BYTES]
    for index, sheet in enumerate(sorted_sheets):
        start = sheet.offset
        end = len(data)
        for next_sheet in sorted_sheets[index + 1 :]:
            if next_sheet.offset > start:
                end = next_sheet.offset
                break
        sheet_streams.append(memoryview(data)[start:end])
        _parse_sheet_records(
            sheet_streams[-1],
            sheet,
            shared_strings,
            formats,
            xf_formats,
            external_sheets,
            sheet_names,
            defined_names,
            date_1904,
            fonts=fonts,
            xf_fonts=xf_fonts,
            rich_cache=rich_cache,
            rich_budget=rich_budget,
            internal_supbooks=internal_supbooks, formula_context=formula_context,
        )

    # 워크북 전체가 실체화할 수 있는 셀 총량. 시트별 상한만으로는 시트를 여럿 두는
    # 우회를 막을 수 없다(실측: 10.7KB 스트림으로 1,920만 셀을 만들 수 있었다).
    workbook_budget = [MAX_WORKBOOK_CELLS]
    text_limit = max(MIN_CELL_TEXT_CHARS, CELL_TEXT_CHARS_PER_INPUT_BYTE * len(data))
    text_budget = [text_limit, text_limit, False]  # remaining, limit, reported
    chart_budget = chart_budget if chart_budget is not None else [200000]
    try:
        drawing_reader = (XlsDrawingReader(data, errors=doc.errors)
                          if embedded_chart_offset is None else None)
    except Exception as exc:
        doc.errors.append('WARN: XLS drawing initialization failed: %s' % exc)
        drawing_reader = None

    for sheet_index, sheet in enumerate(sorted_sheets):
        if embedded_chart_offset is not None and sheet.offset != embedded_chart_offset:
            continue
        sheet_path = f"{normalized_stream}#{sheet.name}"
        section = Section(
            provenance=Provenance(
                source_format="xls",
                sheet=sheet.name,
                path=sheet_path,
                visibility=sheet.visibility,
                hidden=sheet.visibility in {1, 2},
            )
        )
        if embedded_chart_offset is None:
            if sheet_index == 0:
                section.elements.extend(defined_name_elements)
            for paragraph in _sheet_header_footer_elements(sheet, path=sheet_path):
                section.elements.append(paragraph)
            batch_cell_refs = (
                sheet.offset > 0 and len(sheet_streams[sheet_index]) >= _RUST_PILOT_MIN_BYTES
                and _load_xls_rust_pilot() is not None
            )
            table = _sheet_to_table(sheet, path=sheet_path, errors=doc.errors, budget=workbook_budget,
                                    text_budget=text_budget, batch_cell_refs=batch_cell_refs)
            if table.rows:
                section.elements.append(table)
        try:
            section.elements.extend(parse_chart_substreams(
                sheet_streams[sheet_index], sheets=[s.cells for s in unique_sheets],
                formula_values=[s.formula_values for s in unique_sheets],
                external_sheets=external_sheets, internal_supbooks=internal_supbooks,
                current_sheet=unique_sheets.index(sheet),
                path=sheet_path, sheet_name=sheet.name, errors=doc.errors, budget=chart_budget,
                category_start=1 if embedded_chart_offset is not None else 0,
                number_formats=formats, date_1904=date_1904))
        except Exception as exc:
            doc.errors.append('WARN: XLS chart parsing failed: %s' % exc)
        if drawing_reader is not None:
            try:
                section.elements.extend(drawing_reader.read_sheet(
                    sheet_streams[sheet_index], sheet.name,
                    text_objects=sheet.drawing_objects, path=sheet_path))
            except Exception as exc:
                doc.errors.append('WARN: XLS drawing parsing failed: %s' % exc)
                section.elements.extend(drawing_text_elements(
                    sheet.drawing_objects, sheet.name, sheet_path))
        else:
            section.elements.extend(drawing_text_elements(
                sheet.drawing_objects, sheet.name, sheet_path))
        doc.sections.append(section)
        doc.errors.extend(sheet.errors)
    if drawing_reader is not None:
        doc.assets.extend(drawing_reader.assets)
    # The collector is append-only parser state. Expose the ordinary mutable
    # List[str] promised by Document, without stale dedup state after clear/pop.
    doc.errors = list(doc.errors)
    return doc


def _parse_externsheet(record_data: bytes) -> List[Tuple[int, int]]:
    count = struct.unpack_from("<H", record_data, 0)[0]
    refs: List[Tuple[int, int]] = []
    offset = 2
    for _ in range(count):
        if offset + 6 > len(record_data):
            break
        supbook, first_sheet, last_sheet = struct.unpack_from("<HHH", record_data, offset)
        refs.append((supbook, first_sheet, last_sheet))
        offset += 6
    return refs


def _read_name_record(record_data: bytes, biff_version: int = 0x0600,
                      codepage: str = 'cp1252') -> _DefinedName:
    if len(record_data) < 15:
        return _DefinedName("")
    name_options = struct.unpack_from("<H", record_data, 0)[0]
    scope = struct.unpack_from("<H", record_data, 8)[0]
    name_length = record_data[3]
    formula_length = struct.unpack_from("<H", record_data, 4)[0]
    # 바이트 10–13 은 메뉴·설명·도움말·상태 문자열 길이다 — 이름과 수식 뒤에 오므로 읽지 않는다
    offset = 14
    if offset >= len(record_data):
        return _DefinedName("")
    flags = 0
    if biff_version != 0x0500:
        flags = record_data[offset]
        offset += 1
    byte_count = name_length * (2 if flags & 0x01 else 1)
    if offset + byte_count > len(record_data):
        return _DefinedName("")
    raw = record_data[offset:offset + byte_count]
    encoding = ('utf-16-le' if flags & 0x01 else
                codepage if biff_version == 0x0500 else 'cp1252')
    name = (_decode_legacy_name(raw, encoding) if biff_version == 0x0500
            else raw.decode(encoding, errors="replace"))
    if struct.unpack_from('<H', record_data)[0] & 0x20:  # Lbl.fBuiltin.
        builtin_names = (
            'Consolidate_Area', 'Auto_Open', 'Auto_Close', 'Extract', 'Database',
            'Criteria', 'Print_Area', 'Print_Titles', 'Recorder', 'Data_Form',
            'Auto_Activate', 'Auto_Deactivate', 'Sheet_Title', '_FilterDatabase',
        )
        name = builtin_names[ord(name)] if len(name) == 1 and ord(name) < len(builtin_names) else ''
    offset += byte_count
    tokens = record_data[offset:offset + formula_length]
    offset += formula_length
    if offset > len(record_data):
        return _DefinedName("")
    # RgbExtra precedes the optional menu/description/help/status strings.
    return _DefinedName(name, tokens, scope, record_data[offset:], bool(name_options & 0x0001))


def _defined_name_elements(
    defined_names: List[_DefinedName],
    external_sheets: List[Tuple[int, int]],
    sheet_names: List[str],
    name_labels: List[str],
    path: str,
    errors=None,
    internal_supbooks=None,
    formula_context=None,
) -> List[Paragraph]:
    elements = []
    for defined_name in defined_names:
        # 숨은 이름(_FilterDatabase 등)은 XLSX 리더도 낸다 — 같은 계약으로 낸다.
        # `_xlfn.` 은 미래 함수 자리표시자라 XLSX 정의 이름에 나타나지 않는다.
        if (not defined_name.name or not defined_name.tokens
                or defined_name.name.startswith("_xlfn.")):
            continue
        target = _decode_formula_token_stream(
            defined_name.tokens, extra_data=defined_name.extra,
            external_sheets=external_sheets,
            sheet_names=sheet_names,
            defined_names=name_labels,
            errors=errors, internal_supbooks=internal_supbooks, formula_context=formula_context,
        )
        if not target:
            continue
        provenance = Provenance(source_format="xls", path=path)
        elements.append(
            Paragraph(
                runs=[TextRun(text=f"Defined name: {_defined_name_label(defined_name.name)} = {target}", provenance=provenance)],
                provenance=provenance,
            )
        )
    return elements


def _defined_name_label(name: str) -> str:
    if name.startswith("_xlnm."):
        return name.split(".", 1)[1]
    return name


def _sheet_header_footer_elements(sheet: _SheetInfo, path: str) -> List[Paragraph]:
    elements = []
    provenance = Provenance(source_format="xls", sheet=sheet.name, path=path)
    header = _decode_header_footer_text(sheet.header)
    footer = _decode_header_footer_text(sheet.footer)
    if header:
        elements.append(Paragraph(runs=[TextRun(text=f"Header: {header}", provenance=provenance)], provenance=provenance))
    if footer:
        elements.append(Paragraph(runs=[TextRun(text=f"Footer: {footer}", provenance=provenance)], provenance=provenance))
    return elements


def _decode_header_footer_text(text: str) -> str:
    if not text:
        return ""
    decoded = text.replace("&&", "\u0000")
    replacements = {
        "&L": " ",
        "&C": " ",
        "&R": " ",
        "&P": "#",
        "&N": "#",
        "&D": "date",
        "&T": "time",
        "&F": "file",
        "&A": "sheet",
    }
    for marker, value in replacements.items():
        decoded = decoded.replace(marker, value)
    decoded = re.sub(r"&\"[^\"]*\"", " ", decoded)
    decoded = re.sub(r"&[0-9]{1,3}", " ", decoded)
    decoded = re.sub(r"&[A-Z]", " ", decoded)
    decoded = decoded.replace("\u0000", "&")
    return re.sub(r"\s+", " ", decoded).strip()


def _parse_sst(data: bytes) -> List[str]:
    return _parse_sst_segments([data])


class _SegmentReader:
    def __init__(self, segments: List[bytes]):
        self.segments = segments
        self.segment_index = 0
        self.offset = 0

    def read(self, size: int) -> bytes:
        chunks = []
        remaining = size
        while remaining > 0 and self.segment_index < len(self.segments):
            segment = self.segments[self.segment_index]
            available = len(segment) - self.offset
            if available <= 0:
                self._next_segment()
                continue
            take = min(available, remaining)
            chunks.append(segment[self.offset:self.offset + take])
            self.offset += take
            remaining -= take
        return b"".join(chunks)

    def read_byte(self) -> Optional[int]:
        raw = self.read(1)
        return raw[0] if raw else None

    def available_in_current_segment(self) -> int:
        if self.segment_index >= len(self.segments):
            return 0
        return max(0, len(self.segments[self.segment_index]) - self.offset)

    def _next_segment(self):
        self.segment_index += 1
        self.offset = 0


class _RichString(str):
    def __new__(cls, text, runs=(), damaged=False):
        value = super().__new__(cls, text)
        value.format_runs = runs
        value.damaged = damaged
        return value


def _parse_sst_segments(segments: List[bytes]) -> List[str]:
    strings = []
    reader = _SegmentReader(segments)
    header = reader.read(8)
    if len(header) < 8:
        return strings
    unique_count = struct.unpack_from("<I", header, 4)[0]
    for _ in range(unique_count):
        text = _read_sst_string(reader)
        strings.append(text)
        if reader.segment_index >= len(reader.segments):
            break
    return strings


def _read_sst_string(reader: _SegmentReader) -> str:
    header = reader.read(3)
    if len(header) < 3:
        return ""
    char_count = struct.unpack_from("<H", header, 0)[0]
    flags = header[2]
    rich_text_runs = 0
    extension_size = 0
    if flags & 0x08:
        raw = reader.read(2)
        if len(raw) < 2:
            return ""
        rich_text_runs = struct.unpack_from("<H", raw, 0)[0]
    if flags & 0x04:
        raw = reader.read(4)
        if len(raw) < 4:
            return ""
        extension_size = struct.unpack_from("<I", raw, 0)[0]

    text_parts: List[bytes] = []
    remaining_chars = char_count
    current_flags = flags
    while remaining_chars > 0:
        bytes_per_char = 2 if current_flags & 0x01 else 1
        available_chars = reader.available_in_current_segment() // bytes_per_char
        if available_chars <= 0:
            next_flags = reader.read_byte()
            if next_flags is None:
                break
            current_flags = next_flags
            continue
        take_chars = min(remaining_chars, available_chars)
        raw = reader.read(take_chars * bytes_per_char)
        # Decode once so a surrogate pair split by CONTINUE stays intact.
        text_parts.append(raw if current_flags & 1 else raw.decode("cp1252", errors="replace").encode("utf-16le"))
        remaining_chars -= take_chars

    raw_runs = reader.read(rich_text_runs * 4)
    runs = [struct.unpack_from("<HH", raw_runs, i) for i in range(0, len(raw_runs) - 3, 4)]
    extension = reader.read(extension_size)
    damaged = bool(remaining_chars or len(raw_runs) != rich_text_runs * 4 or len(extension) != extension_size)
    text = b"".join(text_parts).decode("utf-16le", errors="replace")
    return _RichString(text, runs, damaged) if runs or damaged else text


def _rich_cell_runs(text, default_flags, fonts, errors):
    """XLUnicodeRichExtendedString FormatRun. ich counts UTF-16 units."""
    raw = text.encode("utf-16le")
    total = len(raw) // 2
    result = []
    start = 0
    flags = default_flags
    damaged = getattr(text, "damaged", False)
    for position, font_index in getattr(text, "format_runs", ()):
        font_offset = font_index if font_index < 4 else font_index - 1
        if (position < start or position > total or font_index == 4
                or not 0 <= font_offset < len(fonts)
                or (position < total and 0xDC00 <= struct.unpack_from("<H", raw, position * 2)[0] <= 0xDFFF)):
            damaged = True
            continue
        if position > start:
            result.append((raw[start * 2:position * 2].decode("utf-16le", errors="replace"), flags))
        start, flags = position, fonts[font_offset]
    if start < total:
        result.append((raw[start * 2:].decode("utf-16le", errors="replace"), flags))
    if damaged and "WARN: XLS invalid or truncated rich text run" not in errors:
        errors.append("WARN: XLS invalid or truncated rich text run")
    return result


# Optional native reader for large sheets (built with DOCHAN_BUILD_ACCEL=1, needs a Rust toolchain).
# DOCHAN_DISABLE_ACCEL=1 or DOCHAN_XLS_RUST_PILOT=0 selects the pure-Python parser; a missing module
# (sdist/pure wheel install) does the same. Output is identical on every path.
_xls_sheet_rust_pilot = None
if os.environ.get("DOCHAN_DISABLE_ACCEL") != "1" and os.environ.get("DOCHAN_XLS_RUST_PILOT") != "0":
    try:
        from . import _xls_sheet_rust_pilot
    except ImportError:
        pass
XLS_SHEET_BACKEND = "rust" if _xls_sheet_rust_pilot is not None else "python"
_RUST_PILOT_MIN_BYTES = 64 * 1024
_RUST_PILOT_RECORDS = frozenset((0x0208, 0x0201, 0x0001, 0x00BE, 0x00FD, 0x0203, 0x0003, 0x027E, 0x00BD))


def _load_xls_rust_pilot():
    """Return the native sheet-cell reader, or None to use the Python parser."""
    return _xls_sheet_rust_pilot


# A cell's ixfe is a u16, so tables longer than this can never be indexed. The cap bounds the
# per-sheet setup when a hostile stream carries millions of XF records.
_RUST_XF_TABLE_LIMIT = 0x10000
_rust_xf_cache = None


def _rust_xf_tables(formats, xf_formats, xf_fonts, fonts):
    """Per-workbook display-format and font tables for the native reader, built once."""
    global _rust_xf_cache
    key = (id(formats), id(xf_formats), id(xf_fonts), id(fonts),
           len(xf_formats), len(xf_fonts or ()), len(fonts or ()))
    cached = _rust_xf_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    count = min(len(xf_formats), _RUST_XF_TABLE_LIMIT)
    display_formats = [_format_for_xf(i, formats, xf_formats) for i in range(count)]
    font_count = min(len(xf_fonts or ()), _RUST_XF_TABLE_LIMIT)
    font_flags = [_font_flags_for_xf(i, xf_fonts, fonts or []) for i in range(font_count)]
    tables = (display_formats, [flags if any(flags) else None for flags in font_flags],
              ["@" not in fmt and ";" not in fmt for fmt in display_formats],
              [not fmt or fmt.lower() == "general" for fmt in display_formats])
    # The cache keeps references to the keyed objects so their ids cannot be reused meanwhile.
    _rust_xf_cache = (key, tables, (formats, xf_formats, xf_fonts, fonts))
    return tables


def _native_failure(error):
    """A native panic is a BaseException; report it like any other parse failure."""
    if type(error).__name__ == "PanicException":
        return RuntimeError("XLS native reader failed")
    return error


def _large_sheet_number_formatter(number_formatter, date_1904):
    @lru_cache(maxsize=MAX_NUMBER_FORMAT_CACHE)
    def general_text(value):
        return _display_number_with_format(value, "", date_1904, number_formatter)

    def format_number(value, format_string, date_1904=False, formatter=None):
        # Finite General values render independently of the date system and
        # emit no diagnostics. Keep the original bits and XF for each cell.
        if format_string in ("", "General", "GENERAL", "general") and isfinite(value):
            return _NumericString(general_text(value), value, format_string)
        return _format_number_with_format(value, format_string, date_1904, formatter)

    return format_number


def _parse_sheet_records(
    data: bytes,
    sheet: _SheetInfo,
    shared_strings: List[str],
    formats: Dict[int, str],
    xf_formats: List[int],
    external_sheets: List[Tuple[int, int]],
    sheet_names: List[str],
    defined_names: List[str],
    date_1904: bool = False,
    fonts: Optional[List[Tuple[bool, bool, bool, bool]]] = None,
    xf_fonts: Optional[List[int]] = None,
    rich_cache=None,
    rich_budget=None,
    internal_supbooks=None,
    formula_context=None,
):
    number_formatter = SpreadsheetNumberFormatter()
    number_formatter._date_1904 = date_1904
    number_formatter._errors = sheet.errors
    rich_cache = {} if rich_cache is None else rich_cache
    rich_budget = [MAX_RICH_RUNS, MAX_RICH_BYTES] if rich_budget is None else rich_budget
    def _capture_font(row: int, col: int, xf_index: int) -> None:
        if not _valid_biff_range(row, row, col, col):
            return
        if (row, col) not in sheet.cells and len(sheet.cells) >= MAX_BIFF_DENSE_CELLS:
            return
        flags = _font_flags_for_xf(xf_index, xf_fonts or [], fonts or [])
        if any(flags):
            sheet.cell_fonts[(row, col)] = flags

    def _capture_rich(row, col, value):
        if isinstance(value, _RichString) and (row, col) in sheet.cells:
            flags = sheet.cell_fonts.get((row, col), (False,) * 4)
            key = (id(value), flags)
            estimated_runs = len(value.format_runs) + 1
            byte_cost = len(value) * 4  # Upper bound, without re-encoding per cell.
            if estimated_runs > rich_budget[0] or byte_cost > rich_budget[1]:
                _append_sheet_error_once(sheet, 'WARN: XLS rich text limit exceeded; plain text retained')
                return
            if key not in rich_cache:
                rich_cache[key] = (value, _rich_cell_runs(value, flags, fonts or [], sheet.errors))
            fragments = rich_cache[key][1]
            rich_budget[0] -= len(fragments)
            rich_budget[1] -= byte_cost
            sheet.cell_rich[(row, col)] = fragments

    pending_formula_cell: Optional[Tuple[int, int]] = None
    pending_formula_text = ""
    pending_formula_format = ""
    pending_shared_formula_anchor: Optional[Tuple[int, int]] = None
    shared_formula_cells: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}
    # MERGEDCELLS/HLINK 는 좌표 범위를 선언할 뿐인데 그 범위를 전부 채우면
    # 기형 파일 하나가 65536x256 번 반복하게 만든다. 채울 수 있는 총량을 제한한다.
    range_fill_budget = MAX_RANGE_FILL_CELLS
    shared_formula_templates: Dict[Tuple[int, int], bytes] = {}
    shared_formula_extras: Dict[Tuple[int, int], bytes] = {}
    array_formulas = {}
    table_formulas = {}
    table_ranges = {}
    table_cells = {}
    table_cell_count = 0
    chart_depth = 0
    pending_object = None
    drawing_object_count = 0
    note_texts = {}
    notes = []
    note_chars = 0
    drawing_chars = 0
    format_number = _format_number_with_format
    rust_reader = None
    if sheet.offset > 0 and len(data) >= _RUST_PILOT_MIN_BYTES:
        rust = _load_xls_rust_pilot()
        if rust is not None:
            format_number = _large_sheet_number_formatter(number_formatter, date_1904)
            tables = _rust_xf_tables(formats, xf_formats, xf_fonts, fonts)
            try:
                rust_reader = rust.SheetCellReader(
                    bytes(data),
                    (sheet.cells, sheet.cell_fonts, sheet.row_indices, shared_strings),
                    tables,
                    (_NumericString, format_number, date_1904, number_formatter),
                    MAX_BIFF_DENSE_CELLS,
                )
            except BaseException as error:
                raise _native_failure(error)
    records = iter(_iter_records(data))
    pending_record = None
    while True:
        item = pending_record if pending_record is not None else next(records, None)
        pending_record = None
        if item is None:
            break
        record_offset, record_type, record_data = item
        if record_type == 0x000A and not chart_depth and sheet.offset > 0:
            # [MS-XLS] 2.1.4: the worksheet substream ends at its own EOF.
            # Stale records after it (left by editors) are not cells. The
            # offset-0 fallback (no usable BOUNDSHEET) still reads on.
            break
        if record_type == 0x0809:
            if chart_depth:
                chart_depth += 1
            elif len(record_data) >= 4 and struct.unpack_from("<H", record_data, 2)[0] == 0x20:
                chart_depth = 1
        if chart_depth:
            if record_type in (0xFD, 0x27E, 0xBD, 6, 0x208, 0xBE):
                _append_sheet_error_once(sheet, 'WARN: XLS unterminated chart before worksheet record')
                chart_depth = 0
            else:
                if record_type == 0x000A:
                    chart_depth -= 1
                continue
        if rust_reader is not None and not chart_depth and record_type in _RUST_PILOT_RECORDS:
            if len(sheet.cells) >= MAX_BIFF_DENSE_CELLS:
                # Python can still update existing cells and emit the exact limit diagnostic.
                rust_reader = None
            else:
                try:
                    resume = rust_reader.apply(record_offset)
                except BaseException as error:
                    raise _native_failure(error)
                if resume > record_offset:
                    pending_formula_cell = None
                    pending_shared_formula_anchor = None
                    records = _iter_records(data, resume)
                    continue
        if record_type == 0x005D:  # Obj.ftCmo identifies the following TxO.
            pending_object = None
            header = object_header(record_data)
            if header is not None:
                if header[0] != 0x0019 and drawing_object_count >= MAX_DRAWING_OBJECTS:
                    _append_sheet_error_once(sheet, 'WARN: XLS object count limit exceeded')
                else:
                    pending_object = len(sheet.drawing_objects)
                    sheet.drawing_objects.append((header[0], header[1], "", record_offset))
                    if header[0] != 0x0019:
                        drawing_object_count += 1
        elif record_type == 0x01B6 and pending_object is not None:  # TxO
            index = pending_object
            pending_object = None
            object_type, object_id, _, object_offset = sheet.drawing_objects[index]
            used_chars = note_chars if object_type == 0x0019 else drawing_chars
            if used_chars >= MAX_SHEET_NOTE_CHARS:
                _append_sheet_error_once(sheet, 'WARN: XLS TxO text limit exceeded')
            else:
                text, pending_record, warning = read_txo_text(
                    record_data, records, normalize_lines=object_type != 0x0019)
                if warning:
                    _append_sheet_error_once(sheet, 'WARN: XLS ' + warning)
                elif text:
                    if used_chars + len(text) > MAX_SHEET_NOTE_CHARS:
                        _append_sheet_error_once(sheet, 'WARN: XLS TxO text limit exceeded')
                    else:
                        sheet.drawing_objects[index] = (object_type, object_id, text, object_offset)
                        if object_type == 0x0019:
                            note_texts[object_id] = text
                            note_chars += len(text)
                        else:
                            drawing_chars += len(text)
        elif record_type == 0x00FD and len(record_data) >= 10:  # LABELSST
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, ixfe, sst_index = struct.unpack_from("<HHHI", record_data, 0)
            _capture_font(row, col, ixfe)
            try:
                value = shared_strings[sst_index]
            except IndexError:
                value = ""
            value = _display_text_with_format(value, _format_for_xf(ixfe, formats, xf_formats), number_formatter)
            if _set_sheet_cell(sheet, row, col, value, "LABELSST"):
                _capture_rich(row, col, value)
        elif record_type == 0x0204 and len(record_data) >= 8:  # LABEL
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, ixfe = struct.unpack_from("<HHH", record_data, 0)
            _capture_font(row, col, ixfe)
            _set_sheet_cell(
                sheet,
                row,
                col,
                _display_text_with_format(_read_biff8_label_text(record_data, 6),
                                          _format_for_xf(ixfe, formats, xf_formats), number_formatter),
                "LABEL",
            )
        elif record_type == 0x0004 and len(record_data) >= 7:  # BIFF2/3/4 LABEL
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, _ = struct.unpack_from("<HHH", record_data, 0)
            _set_sheet_cell(
                sheet,
                row,
                col,
                _read_biff_label_text(record_data, 6),
                "LABEL",
            )
        elif record_type == 0x00D6 and len(record_data) >= 9:  # RSTRING
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, ixfe = struct.unpack_from("<HHH", record_data, 0)
            _capture_font(row, col, ixfe)
            value, end = _read_short_string(record_data, 6)
            count = struct.unpack_from("<H", record_data, end)[0] if end + 2 <= len(record_data) else 0
            raw_runs = record_data[end + 2:end + 2 + count * 4]
            runs = [struct.unpack_from("<HH", raw_runs, i) for i in range(0, len(raw_runs) - 3, 4)]
            value = _RichString(value, runs, end + 2 > len(record_data) or len(raw_runs) != count * 4)
            value = _display_text_with_format(value, _format_for_xf(ixfe, formats, xf_formats), number_formatter)
            if _set_sheet_cell(
                sheet,
                row,
                col,
                value,
                "RSTRING",
            ):
                _capture_rich(row, col, value)
        elif record_type in (0x0201, 0x0001) and len(record_data) >= 6:  # BLANK
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, _ = struct.unpack_from("<HHH", record_data, 0)
            _set_sheet_cell(sheet, row, col, "", "BLANK", overwrite=False)
        elif record_type == 0x00BE and len(record_data) >= 8:  # MULBLANK
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, first_col = struct.unpack_from("<HH", record_data, 0)
            last_col = struct.unpack_from("<H", record_data, len(record_data) - 2)[0]
            xf_payload_size = len(record_data) - 6
            if xf_payload_size % 2:
                sheet.errors.append(
                    f"ERR: XLS MULBLANK malformed XF payload size: {xf_payload_size}"
                )
                continue
            xf_count = xf_payload_size // 2
            declared_count = last_col - first_col + 1 if last_col >= first_col else 0
            valid_range = _valid_biff_range(row, row, first_col, last_col)
            if not valid_range:
                sheet.errors.append(
                    "ERR: XLS MULBLANK range out of bounds: "
                    f"row={row}, cols={first_col}:{last_col}"
                )
            if declared_count != xf_count:
                sheet.errors.append(
                    "ERR: XLS MULBLANK XF count mismatch: "
                    f"columns={declared_count}, xfs={xf_count}"
                )
            if not valid_range or declared_count != xf_count:
                continue
            coordinates = ((row, col) for col in range(first_col, last_col + 1))
            if not _reserve_sheet_cells(sheet, coordinates, "MULBLANK"):
                continue
            for col in range(first_col, last_col + 1):
                _set_sheet_cell(sheet, row, col, "", "MULBLANK", overwrite=False)
        elif record_type == 0x0208 and len(record_data) >= 2:  # ROW
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row = struct.unpack_from("<H", record_data, 0)[0]
            sheet.row_indices.add(row)
        elif record_type == 0x007D and len(record_data) >= 4:  # COLINFO
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            first_col, last_col = struct.unpack_from("<HH", record_data, 0)
            # ColInfo.colLast == 0x100 means formatting through the last
            # column, not 256 used columns. Expanding this default formatting
            # can exhaust the workbook cell budget before later sheets.
            if last_col == MAX_BIFF_COLUMNS and first_col <= last_col:
                continue
            if not _valid_biff_range(0, 0, first_col, last_col):
                sheet.errors.append(
                    f"ERR: XLS COLINFO range out of bounds: {first_col}:{last_col}"
                )
                continue
            for col in range(first_col, last_col + 1):
                sheet.col_indices.add(col)
        elif record_type == 0x0200 and len(record_data) >= 8:  # DIMENSION
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            # BIFF5+ 는 행을 UINT32 로 쓰고(12바이트), BIFF2/3/4 는 UINT16 이다(8바이트).
            if len(record_data) >= 12:
                first_row, last_row, first_col, last_col = struct.unpack_from("<IIHH", record_data, 0)
            else:
                first_row, last_row, first_col, last_col = struct.unpack_from("<HHHH", record_data, 0)
            if first_row == last_row == first_col == last_col == 0:
                sheet.dimension = None
            elif (
                first_row <= last_row <= MAX_BIFF_ROWS
                and first_col <= last_col <= MAX_BIFF_COLUMNS
            ):
                sheet.dimension = (first_row, last_row, first_col, last_col)
            else:
                sheet.errors.append(
                    "ERR: XLS DIMENSION range out of bounds: "
                    f"rows={first_row}:{last_row}, cols={first_col}:{last_col}"
                )
        elif record_type == 0x0014:  # HEADER
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            sheet.header = _read_biff8_label_text(record_data)
        elif record_type == 0x0015:  # FOOTER
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            sheet.footer = _read_biff8_label_text(record_data)
        elif record_type in (0x0203, 0x0003) and len(record_data) >= 14:  # NUMBER
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, xf_index = struct.unpack_from("<HHH", record_data, 0)
            _capture_font(row, col, xf_index)
            value = struct.unpack_from("<d", record_data, 6)[0]
            _set_sheet_cell(
                sheet,
                row,
                col,
                format_number(
                    value,
                    _format_for_xf(xf_index, formats, xf_formats),
                    date_1904=date_1904,
                    formatter=number_formatter,
                ),
                "NUMBER",
            )
        elif record_type == 0x0002 and len(record_data) >= 8:  # INTEGER
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, xf_index, value = struct.unpack_from("<HHHH", record_data, 0)
            _set_sheet_cell(
                sheet,
                row,
                col,
                format_number(
                    float(value),
                    _format_for_xf(xf_index, formats, xf_formats),
                    date_1904=date_1904,
                    formatter=number_formatter,
                ),
                "INTEGER",
            )
        elif record_type == 0x027E and len(record_data) >= 10:  # RK
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, xf_index, raw = struct.unpack_from("<HHHI", record_data, 0)
            value = _decode_rk(raw)
            _set_sheet_cell(
                sheet,
                row,
                col,
                format_number(
                    value,
                    _format_for_xf(xf_index, formats, xf_formats),
                    date_1904=date_1904,
                    formatter=number_formatter,
                ),
                "RK",
            )
        elif record_type == 0x00BD and len(record_data) >= 10:  # MULRK
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, first_col = struct.unpack_from("<HH", record_data, 0)
            last_col = struct.unpack_from("<H", record_data, len(record_data) - 2)[0]
            value_payload_size = len(record_data) - 6
            value_count = value_payload_size // 6
            declared_count = last_col - first_col + 1 if last_col >= first_col else 0
            valid_range = _valid_biff_range(row, row, first_col, last_col)
            if value_payload_size % 6 or declared_count != value_count:
                sheet.errors.append(
                    "ERR: XLS MULRK value count mismatch: "
                    f"columns={declared_count}, values={value_count}"
                )
            if not valid_range:
                sheet.errors.append(
                    "ERR: XLS MULRK range out of bounds: "
                    f"row={row}, cols={first_col}:{last_col}"
                )
            if value_payload_size % 6 or declared_count != value_count or not valid_range:
                continue
            coordinates = ((row, col) for col in range(first_col, last_col + 1))
            if not _reserve_sheet_cells(sheet, coordinates, "MULRK"):
                continue
            offset = 4
            for col in range(first_col, last_col + 1):
                xf_index, raw = struct.unpack_from("<HI", record_data, offset)
                value = _decode_rk(raw)
                _set_sheet_cell(
                    sheet,
                    row,
                    col,
                    format_number(
                        value,
                        _format_for_xf(xf_index, formats, xf_formats),
                        date_1904=date_1904,
                        formatter=number_formatter,
                    ),
                    "MULRK",
                )
                offset += 6
        elif record_type in (0x0205, 0x0005) and len(record_data) >= 8:  # BOOLERR
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col, xf_index, value, is_error = struct.unpack_from("<HHHBB", record_data, 0)
            if is_error:
                formatted = _format_biff_error(value)
            else:
                formatted = _display_text_with_format(
                    "TRUE" if value else "FALSE", _format_for_xf(xf_index, formats, xf_formats), number_formatter)
            _set_sheet_cell(sheet, row, col, formatted, "BOOLERR")
        elif record_type == 0x0006 and len(record_data) >= 14:  # FORMULA cached number
            row, col, xf_index = struct.unpack_from("<HHH", record_data, 0)
            formatted = _decode_formula_cached_result(
                record_data, _format_for_xf(xf_index, formats, xf_formats), date_1904,
                formatter=number_formatter)
            table_anchor = None
            if len(record_data) >= 27 and struct.unpack_from('<H', record_data, 20)[0] == 5 \
                    and record_data[22] == 0x02:
                table_anchor = struct.unpack_from('<HH', record_data, 23)
                if table_anchor in table_formulas:
                    first_row, last_row, first_col, last_col = table_ranges[table_anchor]
                    if not (first_row <= row <= last_row and first_col <= col <= last_col):
                        _append_sheet_error_once(sheet, 'WARN: XLS PtgTbl cell outside range of TABLE')
                        formula = ''
                    else:
                        formula = table_formulas[table_anchor]
                elif table_cell_count < MAX_BIFF_DENSE_CELLS:
                    table_cells.setdefault(table_anchor, []).append((row, col))
                    table_cell_count += 1
                    formula = ''
                else:
                    _append_sheet_error_once(sheet, 'WARN: XLS TABLE formula cell limit exceeded')
                    formula = ''
            else:
                formula = _decode_formula_tokens(record_data, external_sheets, sheet_names, defined_names,
                                                 errors=sheet.errors, internal_supbooks=internal_supbooks,
                                                 formula_context=formula_context)
            if not _set_sheet_cell(
                sheet,
                row,
                col,
                _with_formula_text(formatted, formula) if formula else formatted,
                "FORMULA",
            ):
                pending_formula_cell = None
                pending_shared_formula_anchor = None
                continue
            sheet.formula_values[(row, col)] = formatted or None
            formula_anchor = _formula_exp_anchor(record_data)
            if formula_anchor:
                if formula_anchor not in array_formulas:
                    shared_formula_cells.setdefault(formula_anchor, []).append((row, col))
                pending_shared_formula_anchor = formula_anchor
                if formula_anchor in array_formulas:
                    formula = array_formulas[formula_anchor]
                    if (row, col) != formula_anchor:
                        formula = ''
                    _set_sheet_cell(sheet, row, col, _with_formula_text(formatted, formula), 'ARRAY formula')
                elif formula_anchor in shared_formula_templates:
                    formula = _decode_shared_formula_for_cell(
                        shared_formula_templates[formula_anchor],
                        formula_anchor,
                        (row, col),
                        external_sheets,
                        sheet_names,
                        defined_names,
                        errors=sheet.errors, internal_supbooks=internal_supbooks, formula_context=formula_context,
                        extra_data=shared_formula_extras.get(formula_anchor, b''),
                    )
                    _set_sheet_cell(
                        sheet,
                        row,
                        col,
                        _with_formula_text(
                            formatted,
                            formula,
                        ),
                        "shared FORMULA",
                    )
            else:
                pending_shared_formula_anchor = None
            pending_formula_cell = (row, col)
            pending_formula_text = formula
            pending_formula_format = _format_for_xf(xf_index, formats, xf_formats)
        elif record_type == 0x0236:  # TABLE for a PtgTbl data-table range.
            anchor = None
            try:
                if len(record_data) < 6:
                    raise ValueError('truncated TABLE record')
                first_row, _, first_col, _ = struct.unpack_from('<HHBB', record_data)
                anchor = first_row, first_col
                if len(record_data) != 16:
                    raise ValueError('TABLE record length must be 16 bytes')
                if anchor in table_formulas:
                    _append_sheet_error_once(sheet, 'WARN: XLS duplicate TABLE at %s ignored' %
                                             _cell_ref(*anchor))
                    continue
                first_row, last_row, first_col, last_col, flags, row_in, row_col, col_in, col_col = \
                    struct.unpack('<HHBBH4H', record_data)
                if not _valid_biff_range(first_row, last_row, first_col, last_col):
                    raise ValueError('invalid range')
                if not table_cells.get(anchor):
                    raise ValueError('missing PtgTbl anchor')
                if flags & 0x0010 or (flags & 0x0008 and flags & 0x0020):
                    raise ValueError('deleted input')
                if row_col >= 256:
                    raise ValueError('invalid first input')
                first = _formula_cell_ref(row_in, row_col, False, False)
                if flags & 0x0008:  # Two input cells.
                    if col_col >= 256:
                        raise ValueError('invalid second input')
                    second = _formula_cell_ref(col_in, col_col, False, False)
                    formula = 'TABLE(%s,%s)' % (first, second)
                elif flags & 0x0004:
                    formula = 'TABLE(%s,)' % first
                else:
                    formula = 'TABLE(,%s)' % first
                table_formulas[anchor] = formula
                table_ranges[anchor] = (first_row, last_row, first_col, last_col)
                cells = table_cells.pop(anchor)
                for cell in cells:
                    if not (first_row <= cell[0] <= last_row and first_col <= cell[1] <= last_col):
                        _append_sheet_error_once(sheet, 'WARN: XLS PtgTbl cell outside range of TABLE')
                        continue
                    cached = sheet.formula_values.get(cell) or ''
                    _set_sheet_cell(sheet, cell[0], cell[1], _with_formula_text(cached, formula), 'TABLE formula')
                if (pending_formula_cell in cells and
                        first_row <= pending_formula_cell[0] <= last_row and
                        first_col <= pending_formula_cell[1] <= last_col):
                    pending_formula_text = formula
            except (ValueError, struct.error) as exc:
                location = _cell_ref(*anchor) if anchor is not None else 'unknown cell'
                _append_sheet_error_once(sheet, 'WARN: XLS invalid TABLE at %s: %s' %
                                         (location, exc))
        elif record_type in (0x0207, 0x0007) and pending_formula_cell is not None:  # STRING formula result
            if record_type == 0x0207:
                segments = [record_data]
                while True:
                    following = next(records, None)
                    if following is None or following[1] != 0x003C:
                        pending_record = following
                        break
                    segments.append(following[2])
                value = _read_sst_string(_SegmentReader(segments))
                if getattr(value, 'damaged', False):
                    _append_sheet_error_once(sheet, 'WARN: XLS truncated STRING formula result')
            else:
                value = _read_formula_string_result_text(record_type, record_data)
            value = _display_text_with_format(value, pending_formula_format, number_formatter)
            sheet.formula_values[pending_formula_cell] = value
            _set_sheet_cell(
                sheet,
                pending_formula_cell[0],
                pending_formula_cell[1],
                _with_formula_text(value, pending_formula_text),
                "STRING formula result",
            )
            pending_formula_cell = None
        elif record_type == 0x0221 and len(record_data) >= 14:  # ARRAY
            first_row, last_row, first_col, last_col = struct.unpack_from('<HHBB', record_data)
            size = struct.unpack_from('<H', record_data, 12)[0]
            if not _valid_biff_range(first_row, last_row, first_col, last_col) or size > len(record_data) - 14:
                _append_sheet_error_once(sheet, 'WARN: XLS invalid or truncated ARRAY formula')
                continue
            anchor = (first_row, first_col)
            if anchor in array_formulas:
                _append_sheet_error_once(sheet, 'WARN: XLS duplicate ARRAY at %s ignored' %
                                         _cell_ref(*anchor))
                continue
            formula = _decode_formula_token_stream(
                record_data[14:14 + size], extra_data=record_data[14 + size:], external_sheets=external_sheets,
                sheet_names=sheet_names, defined_names=defined_names,
                errors=sheet.errors, internal_supbooks=internal_supbooks, formula_context=formula_context)
            array_formulas[anchor] = formula
            cells = shared_formula_cells.pop(anchor, [])
            for cell in cells:
                cached = sheet.formula_values.get(cell) or ''
                _set_sheet_cell(sheet, cell[0], cell[1],
                                _with_formula_text(cached, formula if cell == anchor else ''),
                                'ARRAY formula')
            if pending_formula_cell in cells:
                pending_formula_text = formula if pending_formula_cell == anchor else ''
        elif record_type == 0x04BC and pending_shared_formula_anchor is not None:  # SHRFMLA
            tokens, extra_data = _shared_formula_data(record_data)
            if tokens:
                shared_formula_templates[pending_shared_formula_anchor] = tokens
                shared_formula_extras[pending_shared_formula_anchor] = extra_data
                # 앵커당 한 번만 적용하고 대기 목록을 비운다(같은 앵커의 SHRFMLA 반복이 셀 전체를 다시 디코드하지 않게).
                for cell in shared_formula_cells.pop(pending_shared_formula_anchor, []):
                    _set_sheet_cell(
                        sheet,
                        cell[0],
                        cell[1],
                        _with_formula_text(
                            sheet.cells.get(cell, ""),
                            _decode_shared_formula_for_cell(
                                tokens,
                                pending_shared_formula_anchor,
                                cell,
                                external_sheets,
                                sheet_names,
                                defined_names,
                                errors=sheet.errors, internal_supbooks=internal_supbooks, formula_context=formula_context,
                                extra_data=extra_data,
                            ),
                        ),
                        "shared FORMULA",
                    )
            if tokens and pending_formula_cell is not None:
                pending_formula_text = _decode_shared_formula_for_cell(
                    tokens, pending_shared_formula_anchor, pending_formula_cell,
                    external_sheets, sheet_names, defined_names,
                    errors=sheet.errors, internal_supbooks=internal_supbooks, formula_context=formula_context,
                    extra_data=extra_data,
                )
            pending_shared_formula_anchor = None
        elif record_type == 0x00E5 and len(record_data) >= 2:  # MERGEDCELLS
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            count = struct.unpack_from("<H", record_data, 0)[0]
            offset = 2
            for _ in range(count):
                if offset + 8 > len(record_data):
                    break
                first_row, last_row, first_col, last_col = struct.unpack_from("<HHHH", record_data, offset)
                if not _valid_biff_range(first_row, last_row, first_col, last_col):
                    sheet.errors.append("ERR: XLS merged range out of bounds")
                    offset += 8
                    continue
                area = _biff_range_area(first_row, last_row, first_col, last_col)
                if area > MAX_BIFF_RANGE_CELLS:
                    sheet.errors.append(
                        f"ERR: XLS range limit exceeded for merged cells: {area}"
                    )
                    offset += 8
                    continue
                cumulative_area = sheet.merged_cell_work + area
                if cumulative_area > MAX_BIFF_RANGE_CELLS:
                    _append_sheet_error_once(
                        sheet,
                        "ERR: XLS cumulative merged range limit exceeded: "
                        f"{cumulative_area} > {MAX_BIFF_RANGE_CELLS}",
                    )
                    offset += 8
                    continue
                sheet.merged_cell_work = cumulative_area
                sheet.merged_ranges.append((first_row, last_row, first_col, last_col))
                sheet.row_indices.update((first_row, last_row))
                sheet.col_indices.update((first_col, last_col))
                range_fill_budget = _fill_cell_range(
                    sheet, first_row, last_row, first_col, last_col, range_fill_budget
                )
                offset += 8
        elif record_type == 0x01B8 and len(record_data) >= 8:  # HLINK
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            first_row, last_row, first_col, last_col = struct.unpack_from("<HHHH", record_data, 0)
            link = parse_hlink(record_data, sheet.errors)
            url = link.target if link is not None else _extract_hlink_url(record_data)
            display = link.display if link is not None else ""
            if not _valid_biff_range(first_row, last_row, first_col, last_col):
                sheet.errors.append("ERR: XLS hyperlink range out of bounds")
            elif url:
                span = _range_span(first_row, last_row, first_col, last_col)
                area = _biff_range_area(first_row, last_row, first_col, last_col)
                over_limit = area > MAX_BIFF_RANGE_CELLS
                if not over_limit and 0 < span <= range_fill_budget:
                    coordinates = [
                        (row_idx, col_idx)
                        for row_idx in range(first_row, last_row + 1)
                        for col_idx in range(first_col, last_col + 1)
                    ]
                    if _reserve_sheet_cells(sheet, coordinates, "hyperlink"):
                        range_fill_budget -= span
                        for row_idx, col_idx in coordinates:
                            sheet.hyperlinks[(row_idx, col_idx)] = url
                            _set_sheet_cell(
                                sheet, row_idx, col_idx,
                                display if (row_idx, col_idx) == (first_row, first_col) else '', "hyperlink",
                                overwrite=not sheet.cells.get((row_idx, col_idx)),
                            )
                elif span > 0:
                    # 범위가 상한이나 예산을 넘으면 앵커 한 칸에만 링크를 붙인다.
                    # 범위 자체는 sheet.merged_ranges 로 남으므로 정보를 잃지 않는다.
                    if over_limit:
                        sheet.errors.append("ERR: XLS range limit exceeded for hyperlink")
                    sheet.hyperlinks[(first_row, first_col)] = url
                    _set_sheet_cell(
                        sheet, first_row, first_col, display, "hyperlink",
                        overwrite=not sheet.cells.get((first_row, first_col)),
                    )
        elif record_type == 0x001C and len(record_data) >= 11:  # NOTE
            pending_formula_cell = None
            pending_shared_formula_anchor = None
            row, col = struct.unpack_from("<HH", record_data, 0)
            author = _extract_note_author(record_data)
            object_id = struct.unpack_from("<H", record_data, 6)[0]
            # 목록 크기는 입력 레코드 수에 비례하고 출력은 셀 예산이 막는다 — 별도 상한을 두지 않는다.
            notes.append((row, col, object_id, author))

    for row, col, object_id, author in notes:
        text = note_texts.get(object_id, "")
        comment = (author + ": " + text if author and text else author or text)
        if comment and _set_sheet_cell(sheet, row, col, "", "NOTE", overwrite=False):
            sheet.comments[(row, col)] = comment

    if any(anchor not in table_formulas for anchor in table_cells):
        _append_sheet_error_once(sheet, 'WARN: XLS PtgTbl without valid TABLE record; cached value retained')
    if chart_depth:
        _append_sheet_error_once(sheet, 'WARN: XLS unterminated chart substream')


def has_filepass_record(data: bytes, scan_limit: int = 4096) -> bool:
    """BIFF FILEPASS(0x002F) 레코드 유무 — 암호로 보호된 워크북인지 판별한다.

    FILEPASS 이후의 레코드는 암호화되어 있어 그대로 해석하면 쓰레기 좌표가 나오고,
    그 좌표로 격자를 만들려다 시간과 메모리가 폭주한다.
    """
    offset = 0
    seen = 0
    while offset + 4 <= len(data) and seen < scan_limit:
        record_type, size = struct.unpack_from("<HH", data, offset)
        if record_type == 0x002F:
            return True
        offset += 4 + size
        seen += 1
    return False


def _warn_truncated(errors: Optional[List[str]], sheet: _SheetInfo, max_row: int, max_col: int) -> None:
    """격자를 잘랐다는 사실을 남긴다. 조용히 데이터를 버리면 안 된다."""
    if errors is None:
        return
    message = (
        f"WARN: XLS 시트 '{sheet.name}' 격자가 상한을 넘어 "
        f"{max_row + 1}행 x {max_col + 1}열로 잘렸습니다"
    )
    if message not in errors:
        errors.append(message)


def _range_span(first_row: int, last_row: int, first_col: int, last_col: int) -> int:
    if last_row < first_row or last_col < first_col:
        return 0
    return (last_row - first_row + 1) * (last_col - first_col + 1)


def _fill_cell_range(
    sheet: _SheetInfo,
    first_row: int,
    last_row: int,
    first_col: int,
    last_col: int,
    budget: int,
) -> int:
    """선언된 좌표 범위를 빈 셀로 채운다. 남은 예산을 돌려준다.

    예산을 넘는 범위는 앵커 한 칸만 남긴다 — 병합 정보 자체는
    sheet.merged_ranges 에 이미 있으므로 격자 복원에 필요한 정보는 잃지 않는다.
    """
    span = _range_span(first_row, last_row, first_col, last_col)
    if span <= 0:
        return budget
    if span > budget:
        sheet.cells.setdefault((first_row, first_col), "")
        return budget
    for row_idx in range(first_row, last_row + 1):
        for col_idx in range(first_col, last_col + 1):
            sheet.cells.setdefault((row_idx, col_idx), "")
    return budget - span


def _format_for_xf(xf_index: int, formats: Dict[int, str], xf_formats: List[int]) -> str:
    if xf_index < 0 or xf_index >= len(xf_formats):
        return ""
    format_index = xf_formats[xf_index]
    return formats.get(format_index, BUILTIN_NUM_FORMATS.get(format_index, ""))


def _font_flags_for_xf(
    xf_index: int,
    xf_fonts: List[int],
    fonts: List[Tuple[bool, bool, bool, bool]],
) -> Tuple[bool, bool, bool, bool]:
    """XF 의 폰트 인덱스로 (bold, italic, underline, strikeout) 플래그를 해석.

    BIFF 사양상 폰트 인덱스 4 는 존재하지 않는다 — 레코드 순서상 5번째
    FONT 레코드의 인덱스가 5 이므로, ifnt >= 5 는 리스트 위치 ifnt-1 이다.
    """
    if xf_index < 0 or xf_index >= len(xf_fonts):
        return (False, False, False, False)
    ifnt = xf_fonts[xf_index]
    font_idx = ifnt if ifnt < 4 else ifnt - 1
    if 0 <= font_idx < len(fonts):
        return fonts[font_idx]
    return (False, False, False, False)


def _extract_hlink_url(record_data: bytes) -> str:
    payload = record_data[8:]
    decoded_payloads = {
        payload.decode("utf-16-le", errors="ignore"),
        payload.decode("cp1252", errors="replace"),
    }

    url_patterns = [
        re.compile(r"(?:https?|ftp)://[^\s\"'<>]+", re.IGNORECASE),
        re.compile(r"mailto:[^\s\"'<>]+", re.IGNORECASE),
        re.compile(r"file://[^\s\"'<>]+", re.IGNORECASE),
        re.compile(r"[A-Za-z]:[\\/][^\s\"'<>]+", re.IGNORECASE),
        re.compile(r"\\\\[^\s\"'<>]+\\\\[^\s\"'<>]+", re.IGNORECASE),
        re.compile(r"www\.[^\s\"'<>]+", re.IGNORECASE),
    ]

    best_match = ""
    for decoded in decoded_payloads:
        for pattern in url_patterns:
            match = pattern.search(decoded)
            if not match:
                continue
            candidate = re.sub(r"[\x00\n\r]+", "", match.group(0)).strip()
            if len(candidate) <= 0:
                continue
            if len(candidate) > len(best_match):
                best_match = candidate

    return best_match


def _extract_note_author(record_data: bytes) -> str:
    author_length = struct.unpack_from("<H", record_data, 8)[0]
    if len(record_data) < 11:
        return ""
    flags = record_data[10]
    offset = 11
    byte_count = author_length * (2 if flags & 0x01 else 1)
    if offset + byte_count > len(record_data):
        return ""
    raw = record_data[offset:offset + byte_count]
    return raw.decode("utf-16-le" if flags & 0x01 else "cp1252", errors="replace").strip()


def _decode_formula_cached_result(record_data: bytes, format_string: str = "", date_1904: bool = False,
                                  formatter=None) -> str:
    if len(record_data) < 14:
        return ""
    result = record_data[6:14]
    if result[6:8] == b"\xff\xff":
        result_type = result[0]
        if result_type == 0x00:
            # The text is carried by the following STRING record.
            return ""
        if result_type == 0x01:
            return _display_text_with_format("TRUE" if result[2] else "FALSE", format_string, formatter)
        if result_type == 0x02:
            return _format_biff_error(result[2])
        if result_type == 0x03:
            return ""
    value = struct.unpack_from("<d", record_data, 6)[0]
    return _format_number_with_format(value, format_string, date_1904, formatter)


def _decode_formula_tokens(
    record_data: bytes,
    external_sheets: Optional[List[Tuple[int, int]]] = None,
    sheet_names: Optional[List[str]] = None,
    defined_names: Optional[List[str]] = None,
    errors: Optional[List[str]] = None,
    internal_supbooks=None,
    formula_context=None,
) -> str:
    if len(record_data) < 22:
        return ""
    token_size = struct.unpack_from("<H", record_data, 20)[0]
    if token_size > len(record_data) - 22:
        from .xls_formula import warn
        warn(errors, 'truncated FORMULA token data')
        return ""
    tokens = record_data[22:22 + token_size]
    return _decode_formula_token_stream(
        tokens, extra_data=record_data[22 + token_size:],
        external_sheets=external_sheets,
        sheet_names=sheet_names,
        defined_names=defined_names,
        errors=errors,
        diagnostic_cell=_cell_ref(*struct.unpack_from('<HH', record_data)),
        internal_supbooks=internal_supbooks, formula_context=formula_context,
    )


def _formula_exp_anchor(record_data: bytes) -> Optional[Tuple[int, int]]:
    if len(record_data) < 27:
        return None
    token_size = struct.unpack_from("<H", record_data, 20)[0]
    tokens = record_data[22:22 + token_size]
    if len(tokens) >= 5 and tokens[0] == 0x01:  # ptgExp
        return struct.unpack_from("<HH", tokens, 1)
    return None


def _decode_shared_formula(record_data: bytes) -> str:
    tokens, extra_data = _shared_formula_data(record_data)
    return _decode_formula_token_stream(tokens, extra_data=extra_data)


def _shared_formula_tokens(record_data: bytes) -> bytes:
    return _shared_formula_data(record_data)[0]


def _shared_formula_data(record_data: bytes) -> Tuple[bytes, bytes]:
    # Standard SHRFMLA and the existing legacy fallback must share their rgce
    # boundary with RgbExtra. Never return a truncated primary candidate.
    for start in (10, 11):
        if len(record_data) >= start:
            token_size = struct.unpack_from('<H', record_data, start - 2)[0]
            end = start + token_size
            if token_size and end <= len(record_data):
                return record_data[start:end], record_data[end:]
    return b'', b''


def _decode_shared_formula_for_cell(
    tokens: bytes,
    anchor: Tuple[int, int],
    cell: Tuple[int, int],
    external_sheets: Optional[List[Tuple[int, int]]] = None,
    sheet_names: Optional[List[str]] = None,
    defined_names: Optional[List[str]] = None,
    errors: Optional[List[str]] = None,
    internal_supbooks=None,
    formula_context=None,
    extra_data=b'',
) -> str:
    return _decode_formula_token_stream(
        tokens, extra_data=extra_data,
        row_delta=cell[0] - anchor[0],
        col_delta=cell[1] - anchor[1],
        base_row=cell[0],
        base_col=cell[1],
        external_sheets=external_sheets,
        sheet_names=sheet_names,
        defined_names=defined_names,
        errors=errors,
        diagnostic_cell=_cell_ref(*cell),
        internal_supbooks=internal_supbooks, formula_context=formula_context,
    )


def _decode_formula_token_stream(
    tokens: bytes,
    row_delta: int = 0,
    col_delta: int = 0,
    external_sheets: Optional[List[Tuple[int, int]]] = None,
    sheet_names: Optional[List[str]] = None,
    defined_names: Optional[List[str]] = None,
    base_row: int = 0,
    base_col: int = 0,
    errors: Optional[List[str]] = None,
    internal_supbooks=None,
    formula_context=None,
    extra_data=b"",
    diagnostic_cell="",
) -> str:
    def warn(message):
        if errors is not None:
            text = "WARN: XLS formula " + (diagnostic_cell + ": " if diagnostic_cell else "") + message
            if text not in errors and len(errors) < 1000:
                errors.append(text)

    stack: List[str] = []
    if len(tokens) > 65535:
        warn("token byte limit exceeded")
        return ""
    try:
        extra = ExtraReader(extra_data)
    except FormulaDataError as exc:
        warn(str(exc))
        return ""
    offset = 0
    # A memory token prefixes an independently evaluated reference expression.
    # Keep explicit byte/stack boundaries rather than recursing into untrusted
    # input. Its cached range data shares the enclosing RgbExtra cursor.
    frames = []
    legacy = getattr(formula_context, 'biff_version', 0x0600) == 0x0500
    while True:
        while frames and offset == frames[-1][0]:
            _, depth = frames.pop()
            if len(stack) != depth + 1:
                warn("unbalanced memory expression stack; expression omitted")
                return ""
        if offset == len(tokens):
            break
        token_end = frames[-1][0] if frames else len(tokens)
        available = len(stack) - (frames[-1][1] if frames else 0)
        token = tokens[offset]
        offset += 1
        token = _base_formula_token(token)
        if token == 0x18:  # PtgElf uses a second opcode byte.
            if legacy or offset + 5 > token_end or tokens[offset] != 0x01:
                warn('unsupported or truncated PtgElf token; expression omitted')
                return ''
            label_index, flags = struct.unpack_from('<HH', tokens, offset + 1)
            try:
                if formula_context is None:
                    raise FormulaDataError('unresolved PtgElfLel without Lel table')
                stack.append(formula_context.deleted_label(label_index, flags & 1))
            except FormulaDataError as exc:
                warn(str(exc))
                return ''
            offset += 5
            continue
        if token in (0x26, 0x27, 0x28, 0x29):
            # [MS-XLS] 2.5.198.70-73: reserved/error bytes then cce,
            # followed by a binary-reference-expression (not a stack value).
            size = 2 if token == 0x29 else 6
            if offset + size > token_end:
                warn("truncated memory token; expression omitted")
                return ""
            length = struct.unpack_from('<H', tokens, offset + size - 2)[0]
            offset += size
            if not length or offset + length > token_end:
                warn("invalid memory expression length; expression omitted")
                return ""
            if len(frames) >= 256:
                warn("memory nesting limit exceeded")
                return ""
            if token == 0x26:
                try:
                    extra.memory(legacy=legacy)
                except FormulaDataError as exc:
                    warn("memory token: " + str(exc))
                    return ""
            frames.append((offset + length, len(stack)))
            continue
        if legacy and token in (0x20, 0x23, 0x39, 0x3C, 0x3D):
            warn("unsupported BIFF5 token 0x%02X; expression omitted" % token)
            return ""
        if legacy and token in (0x3A, 0x3B):
            area = token == 0x3B
            size = 14 + (6 if area else 3)
            if offset + size > token_end:
                warn("truncated BIFF5 3D reference token; expression omitted")
                return ""
            if formula_context is None:
                warn("unresolved BIFF5 3D context; expression omitted")
                return ""
            try:
                prefix = formula_context.legacy_3d_prefix(tokens[offset:offset + 14])
            except FormulaDataError as exc:
                warn(str(exc) + '; expression omitted')
                return ""
            reference = offset + 14
            if area:
                r1, r2, c1, c2 = struct.unpack_from('<HHBB', tokens, reference)
            else:
                r1, c1 = struct.unpack_from('<HB', tokens, reference)
            def legacy_3d_ref(row, col):
                flags = row & 0xc000
                return _formula_cell_ref(row & 0x3fff, flags | col, row_delta, col_delta)
            value = prefix + legacy_3d_ref(r1, c1)
            if area:
                value += ':' + legacy_3d_ref(r2, c2)
            stack.append(value)
            offset += size
            continue
        if legacy and token in (0x24, 0x25, 0x2C, 0x2D, 0x2A, 0x2B):
            area = token in (0x25, 0x2D, 0x2B)
            size = 6 if area else 3
            if offset + size > token_end:
                warn("truncated BIFF5 reference token; expression omitted")
                return ""
            if token in (0x2A, 0x2B):
                value = '#REF!'
            else:
                if area:
                    r1, r2, c1, c2 = struct.unpack_from('<HHBB', tokens, offset)
                else:
                    r1, c1 = struct.unpack_from('<HB', tokens, offset)
                def legacy_ref(row, col):
                    flags = row & 0xc000
                    row &= 0x3fff
                    if token in (0x2C, 0x2D):
                        if flags & 0x8000:
                            row = (row + base_row) & 0x3fff
                        if flags & 0x4000:
                            col = (col + base_col) & 0xff
                        return _formula_cell_ref(row, flags | col)
                    return _formula_cell_ref(row, flags | col, row_delta, col_delta)
                value = legacy_ref(r1, c1)
                if area:
                    value += ':' + legacy_ref(r2, c2)
            stack.append(value)
            offset += size
            continue
        if legacy and token == 0x17:
            if offset >= token_end or offset + 1 + tokens[offset] > token_end:
                warn("truncated BIFF5 string token; expression omitted")
                return ""
            size = tokens[offset]
            offset += 1
            try:
                value = bytes(tokens[offset:offset + size]).decode(formula_context.codepage,
                                                                    errors='replace')
            except (LookupError, UnicodeDecodeError):
                warn("invalid BIFF5 string codepage data; expression omitted")
                return ""
            stack.append(_quote_formula_string(value))
            offset += size
            continue
        if token == 0x01:  # PtgExp is resolved by the shared/array formula owner.
            if frames:
                warn("PtgExp inside memory expression; expression omitted")
            return ""
        if token == 0x16:  # PtgMissArg occupies one function argument.
            stack.append("")
            continue
        if token == 0x20:  # PtgArray: 7 reserved bytes, values in RgbExtra.
            if offset + 7 > token_end:
                warn("truncated array token")
                return ""
            try:
                stack.append(extra.array())
            except FormulaDataError as exc:
                warn("array constant token 0x20: " + str(exc))
                return ""
            offset += 7
        elif token == 0x39 and offset + 6 <= token_end:  # PtgNameX
            xti_index, name_index = struct.unpack_from("<HI", tokens, offset)
            try:
                if formula_context is None:
                    raise FormulaDataError("unresolved NameX without link table")
                stack.append(formula_context.namex(xti_index, name_index))
            except FormulaDataError as exc:
                warn(str(exc))
                return ""
            offset += 6
        elif token in (0x2A, 0x2B, 0x3C, 0x3D):  # Deleted Ref/Area, including 3d.
            size = {0x2A: 4, 0x2B: 8, 0x3C: 6, 0x3D: 10}[token]
            if offset + size > token_end:
                warn('truncated deleted reference token')
                return ''
            prefix = ''
            if token in (0x3C, 0x3D):
                xti_index = struct.unpack_from('<H', tokens, offset)[0]
                try:
                    prefix = _formula_3d_prefix(xti_index, external_sheets, sheet_names,
                                               internal_supbooks, errors, formula_context)
                except FormulaDataError as exc:
                    warn(str(exc))
                    return ''
            stack.append(prefix + '#REF!' if prefix != '#REF!' else prefix)
            offset += size
        elif token == 0x2C and offset + 4 <= token_end:  # PtgRefN / RgceLocRel
            row, col = struct.unpack_from("<HH", tokens, offset)
            stack.append(_formula_relative_cell_ref(row, col, base_row, base_col))
            offset += 4
        elif token == 0x2D and offset + 8 <= token_end:  # PtgAreaN / RgceAreaRel
            first_row, last_row, first_col, last_col = struct.unpack_from("<4H", tokens, offset)
            stack.append(
                _formula_relative_cell_ref(first_row, first_col, base_row, base_col)
                + ":" + _formula_relative_cell_ref(last_row, last_col, base_row, base_col)
            )
            offset += 8
        elif token == 0x24 and offset + 4 <= token_end:  # ptgRef
            row, col = struct.unpack_from("<HH", tokens, offset)
            stack.append(_formula_cell_ref(row, col, row_delta=row_delta, col_delta=col_delta))
            offset += 4
        elif token == 0x25 and offset + 8 <= token_end:  # ptgArea
            first_row, last_row, first_col, last_col = struct.unpack_from("<HHHH", tokens, offset)
            stack.append(
                f"{_formula_cell_ref(first_row, first_col, row_delta=row_delta, col_delta=col_delta)}:"
                f"{_formula_cell_ref(last_row, last_col, row_delta=row_delta, col_delta=col_delta)}"
            )
            offset += 8
        elif token == 0x3A and offset + 6 <= token_end:  # ptgRef3d
            xti_index, row, col = struct.unpack_from("<HHH", tokens, offset)
            try:
                prefix = _formula_3d_prefix(xti_index, external_sheets, sheet_names, internal_supbooks, errors, formula_context)
            except FormulaDataError as exc:
                warn(str(exc))
                return ""
            stack.append(f"{prefix}{_formula_cell_ref(row, col)}")
            offset += 6
        elif token == 0x3B and offset + 10 <= token_end:  # ptgArea3d
            xti_index, first_row, last_row, first_col, last_col = struct.unpack_from("<HHHHH", tokens, offset)
            try:
                prefix = _formula_3d_prefix(xti_index, external_sheets, sheet_names, internal_supbooks, errors, formula_context)
            except FormulaDataError as exc:
                warn(str(exc))
                return ""
            stack.append(
                f"{prefix}{_formula_cell_ref(first_row, first_col)}:"
                f"{_formula_cell_ref(last_row, last_col)}"
            )
            offset += 10
        elif token == 0x23 and offset + 4 <= token_end:  # ptgName
            name_index, = struct.unpack_from("<I", tokens, offset)
            # Preserve the established low-word compatibility for producers
            # that leave nonzero bytes in the high word of the name index.
            if name_index > 0xffff:
                name_index &= 0xffff
            stack.append(_formula_name(name_index, defined_names))
            offset += 4
        elif token in {0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11} and available >= 2:
            right = stack.pop()
            left = stack.pop()
            stack.append(f"{left}{_formula_operator(token)}{right}")
        elif token in {0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11}:
            warn("operator argument stack underflow; expression omitted")
            return ""
        elif token in (0x21, 0x22):
            size = 3 if token == 0x22 else 2
            if offset + size > token_end:
                warn("truncated function token")
                return ""
            function_index = struct.unpack_from("<H", tokens, offset + (token == 0x22))[0]
            function_name, is_known = _formula_function_name(function_index)
            if token == 0x22:
                argument_count = tokens[offset] & 0x7f
            else:
                argument_count = _fixed_function_arg_count(function_index)
                if function_index == 5:
                    warn("variadic AVERAGE in fixed token; legacy single-range compatibility")
                    if available != 1:
                        return ""
                if not is_known or argument_count is None:
                    warn("unknown fixed function %d; expression omitted" % function_index)
                    return ""
            if available < argument_count:
                warn("function argument stack underflow")
                return ""
            args = stack[-argument_count:] if argument_count else []
            if argument_count:
                del stack[-argument_count:]
            if function_index == 255 and args and isinstance(args[0], FormulaName):
                function_name = args[0].function_name
                args = args[1:]
                is_known = True
            if not is_known:
                warn("unknown variable function %d" % function_index)
            stack.append(f"{function_name}({','.join(args)})")
            offset += size
        elif token == 0x1E and offset + 2 <= token_end:  # ptgInt
            stack.append(str(struct.unpack_from("<H", tokens, offset)[0]))
            offset += 2
        elif token == 0x1F and offset + 8 <= token_end:  # ptgNum
            stack.append(_format_number(struct.unpack_from("<d", tokens, offset)[0]))
            offset += 8
        elif token == 0x17 and offset + 2 <= token_end:  # ptgStr
            char_count = tokens[offset]
            flags = tokens[offset + 1]
            offset += 2
            byte_count = char_count * (2 if flags & 0x01 else 1)
            if offset + byte_count > token_end:
                warn("truncated string token; expression omitted")
                return ""
            raw = tokens[offset:offset + byte_count]
            text = raw.decode("utf-16-le" if flags & 0x01 else "cp1252", errors="replace")
            stack.append(_quote_formula_string(text))
            offset += byte_count
        elif token == 0x1D and offset + 1 <= token_end:  # ptgBool
            stack.append("TRUE" if tokens[offset] else "FALSE")
            offset += 1
        elif token == 0x1C and offset + 1 <= token_end:  # ptgErr
            stack.append(_format_biff_error(tokens[offset]))
            offset += 1
        elif token == 0x19:  # MS-XLS PtgAttr: one flag byte and two data bytes
            if offset + 3 > token_end:
                warn("truncated attribute token; expression omitted")
                return ""
            flags = tokens[offset]
            attr_data = struct.unpack_from("<H", tokens, offset + 1)[0]
            offset += 3
            if flags & 0x04:  # PtgAttrChoose has an additional jump-offset array.
                jump_bytes = 2 * (attr_data + 1)
                if jump_bytes > token_end - offset:
                    warn("truncated attribute jump table; expression omitted")
                    return ""
                offset += jump_bytes
            if flags & 0x10:  # PtgAttrSum is the optimized SUM form.
                if not available:
                    warn('SUM argument stack underflow; expression omitted')
                    return ''
                stack[-1] = f"SUM({stack[-1]})"
        elif token == 0x12 and available:  # ptgUplus
            stack[-1] = f"+{stack[-1]}"
        elif token == 0x13 and available:  # ptgUminus
            stack[-1] = f"-{stack[-1]}"
        elif token == 0x14 and available:  # ptgPercent
            stack[-1] = f"{stack[-1]}%"
        elif token == 0x15 and available:  # ptgParen
            stack[-1] = f"({stack[-1]})"
        else:
            warn("unsupported or truncated token 0x%02X; expression omitted" % token)
            return ""
        if stack and len(stack[-1]) > 65535:
            warn("rendered expression limit exceeded")
            return ""
    if len(stack) != 1:
        if stack:
            warn("unbalanced expression stack; expression omitted")
        return ""
    return stack[0]


def _formula_3d_prefix(
    xti_index: int,
    external_sheets: Optional[List[Tuple[int, int]]],
    sheet_names: Optional[List[str]],
    internal_supbooks=None,
    errors=None,
    formula_context=None,
) -> str:
    if formula_context is not None and formula_context.books:
        return formula_context.prefix(xti_index)
    if not external_sheets or not sheet_names or xti_index >= len(external_sheets):
        return ""
    entry = external_sheets[xti_index]
    if len(entry) == 3:
        supbook, first_sheet, last_sheet = entry
        if internal_supbooks is None or supbook not in internal_supbooks:
            warning = "WARN: XLS formula external workbook reference is unresolved"
            if errors is not None and warning not in errors:
                errors.append(warning)
            return "[External%d]Sheet%d!" % (supbook, first_sheet + 1)
    else:
        first_sheet, last_sheet = entry
    if first_sheet >= len(sheet_names):
        return ""
    first_name = _quote_sheet_name(sheet_names[first_sheet])
    if last_sheet != first_sheet and last_sheet < len(sheet_names):
        return f"{first_name}:{_quote_sheet_name(sheet_names[last_sheet])}!"
    return f"{first_name}!"


def _quote_sheet_name(name: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return f"'{name.replace(chr(39), chr(39) + chr(39))}'"


def _formula_name(name_index: int, defined_names: Optional[List[str]]) -> str:
    if not defined_names or name_index <= 0 or name_index > len(defined_names):
        return f"Name{name_index}"
    name = defined_names[name_index - 1]
    return FormulaName(name) if name else f"Name{name_index}"


def _formula_relative_cell_ref(row: int, col_flags: int, base_row: int, base_col: int) -> str:
    # Relative tokens hold offsets, wrapping in the BIFF8 65536 x 256 grid.
    if col_flags & 0x8000:
        row = (base_row + row) & 0xFFFF
    col = col_flags & 0x00FF
    if col_flags & 0x4000:
        col = (base_col + col) & 0xFF
    return _formula_cell_ref(row, (col_flags & 0xC000) | col)


def _formula_cell_ref(row: int, col_flags: int, row_delta: int = 0, col_delta: int = 0) -> str:
    col = col_flags & 0x00FF
    col_relative = bool(col_flags & 0x4000)
    row_relative = bool(col_flags & 0x8000)
    if row_relative:
        row += row_delta
    if col_relative:
        col += col_delta
    if row < 0 or col < 0:
        return "#REF!"
    ref = _cell_ref(row, col)
    letters = "".join(char for char in ref if char.isalpha())
    row_number = ref[len(letters):]
    col_prefix = "" if col_relative else "$"
    row_prefix = "" if row_relative else "$"
    return f"{col_prefix}{letters}{row_prefix}{row_number}"


def _base_formula_token(token: int) -> int:
    # Operand class bits change R/V/A evaluation, not token payload layout.
    return (token & 0x1f) | 0x20 if 0x20 <= token < 0x80 else token


def _quote_formula_string(text: str) -> str:
    return f'"{text.replace(chr(34), chr(34) + chr(34))}"'


def _with_formula_text(value: str, formula: str) -> str:
    if not formula or "(=" in value:
        return value
    if not value:
        return f"={formula}"
    return f"{value} (={formula})"


def _formula_operator(token: int) -> str:
    return {
        0x03: "+",
        0x04: "-",
        0x05: "*",
        0x06: "/",
        0x07: "^",
        0x08: "&",
        0x09: "<",
        0x0A: "<=",
        0x0B: "=",
        0x0C: ">=",
        0x0D: ">",
        0x0E: "<>",
        0x0F: " ",
        0x10: ",",
        0x11: ":",
    }.get(token, "")


def _formula_function_name(function_index: int) -> tuple[str, bool]:
    # 0x00FF labels a UDF, whose actual name requires Name/NameX resolution.
    # Unresolved UDF operands retain F255 + WARN; resolved names override it.
    if function_index in FUNCTION_NAMES and function_index != 0x00FF:
        return FUNCTION_NAMES[function_index], True
    return f"F{function_index}", False


def _fixed_function_arg_count(function_index: int) -> Optional[int]:
    # Unknown arity cannot be inferred from the current RPN stack.
    # Retain the established single-range AVERAGE synthetic-reader contract.
    # This warned compatibility path is deliberately outside the generated facts.
    if function_index == 5:
        return 1
    return FIXED_ARGUMENT_COUNTS.get(function_index)


def _sheet_to_table(
    sheet: _SheetInfo,
    path: str,
    errors: Optional[List[str]] = None,
    budget: Optional[List[int]] = None,
    text_budget: Optional[list] = None,
    *,
    batch_cell_refs: bool = False,
) -> Table:
    if not sheet.cells and not sheet.merged_ranges and not sheet.hyperlinks and not sheet.comments:
        return Table()

    # 경계는 '내용이 있는 좌표' 로 잡아야 한다. MULBLANK/BLANK 가 만든 빈 자리표시자까지
    # 세면 실제로는 30열짜리 표가 108열로 잡혀 상한에 걸리고 본문이 잘린다.
    content_keys = [key for key, value in sheet.cells.items() if value]
    content_keys.extend(sheet.hyperlinks.keys())
    content_keys.extend(sheet.comments.keys())
    for first_row, last_row, first_col, last_col in sheet.merged_ranges:
        content_keys.extend(((first_row, first_col), (last_row, last_col)))
    content_rows = {row for row, _ in content_keys}
    content_cols = {col for _, col in content_keys}

    # ROW, COLINFO, DIMENSION and BLANK describe formatting/used range, not
    # visible content. XLSX likewise stops at the last displayed cell or merge.
    max_row = max(content_rows, default=-1)
    max_col = max(content_cols, default=-1)

    if max_row < 0 or max_col < 0:
        return Table()


    # 병합만 있고 표시 내용이 없는 큰 격자는 출력하지 않는다.
    has_content = any(sheet.cells.values()) or sheet.hyperlinks or sheet.comments
    if not has_content and (max_row + 1) * (max_col + 1) > MAX_EMPTY_GRID_CELLS:
        return Table()

    # 선언된 격자를 그대로 실체화하면 셀마다 Provenance/Paragraph/TextRun/Cell 네 객체가
    # 생겨 시간과 메모리가 폭주한다(XLS 최대 65536x256 = 1677만 셀).
    # 실제 셀 수에 비해 격자가 지나치게 큰 경우만 선언값으로 부풀려진 것으로 보고 되돌린다.
    def _is_sparse(size: int) -> bool:
        return size > MAX_SHEET_CELLS and size > len(content_keys) * SPARSE_GRID_FACTOR

    grid_size = (max_row + 1) * (max_col + 1)
    if _is_sparse(grid_size):
        # 선언값과 빈 자리표시자로 부풀려진 격자를 내용이 있는 범위로 되돌린다.
        max_row = max(content_rows, default=-1)
        max_col = max(content_cols, default=-1)
        if max_row < 0 or max_col < 0:
            return Table()
        grid_size = (max_row + 1) * (max_col + 1)
        if _is_sparse(grid_size):
            # 되돌려도 희소하면 내용이 넓게 흩어진 것이다. 대부분 빈 칸이므로 잘라낸다.
            max_col = min(max_col, MAX_SHEET_COLS - 1)
            max_row = min(max_row, max(0, MAX_SPARSE_GRID_CELLS // (max_col + 1) - 1))
            grid_size = (max_row + 1) * (max_col + 1)
            _warn_truncated(errors, sheet, max_row, max_col)

    # 내용이 빽빽이 뒷받침하더라도 절대 상한은 넘지 않는다.
    # 워크북 전체 예산도 함께 본다 — 시트별 상한만으로는 시트를 여럿 두는 우회를 못 막는다.
    cap = MAX_SHEET_CELLS if budget is None else min(MAX_SHEET_CELLS, max(0, budget[0]))
    if grid_size > cap:
        max_col = min(max_col, MAX_SHEET_COLS - 1)
        max_row = min(max_row, max(0, cap // (max_col + 1) - 1))
        grid_size = (max_row + 1) * (max_col + 1)
        _warn_truncated(errors, sheet, max_row, max_col)
    if max_row < 0 or max_col < 0:
        return Table()

    if budget is not None:
        budget[0] -= grid_size

    # A large BIFF grid uses the same column labels on every row.
    column_labels = [_cell_ref(0, col)[:-1] for col in range(max_col + 1)] if batch_cell_refs else []
    cell_text = sheet.cells.get
    hyperlinks = sheet.hyperlinks.get if not batch_cell_refs or sheet.hyperlinks else None
    comments = sheet.comments.get if not batch_cell_refs or sheet.comments else None
    fonts = sheet.cell_fonts.get if not batch_cell_refs or sheet.cell_fonts else None
    rich_cells = sheet.cell_rich.get if not batch_cell_refs or sheet.cell_rich else None
    columns = range(max_col + 1)
    rows = []
    for row_idx in range(max_row + 1):
        row = []
        row_label = str(row_idx + 1) if column_labels else ""
        for col_idx in columns:
            coord = (row_idx, col_idx)
            original_text = cell_text(coord, "")
            text = original_text
            hyperlink = hyperlinks(coord, "") if hyperlinks is not None else ""
            if hyperlink:
                text = f"{text} <{hyperlink}>" if text else hyperlink
            comment = comments(coord, "") if comments is not None else ""
            if comment:
                text = f"{text} [comment: {comment}]" if text else f"[comment: {comment}]"
            limited = False
            if text_budget is not None:
                text_length = len(text)
                if text_length > text_budget[0]:
                    text = text[:text_budget[0]]
                    text_length = len(text)
                    limited = True
                    if not text_budget[2]:
                        text_budget[2] = True
                        if errors is not None:
                            errors.append("WARN: XLS cell text limit exceeded "
                                          f"({text_budget[1]} characters, repeated shared strings); "
                                          "later cell text omitted")
                text_budget[0] -= text_length
            cell_ref = column_labels[col_idx] + row_label if column_labels else _cell_ref(row_idx, col_idx)
            provenance = Provenance(
                source_format="xls",
                sheet=sheet.name,
                cell=cell_ref,
                path=path,
            )
            run = TextRun(text=text, provenance=provenance)
            font_flags = fonts(coord) if fonts is not None else None
            if font_flags:
                run.bold, run.italic, run.underline, run.strikeout = font_flags
            runs = [run]
            rich = rich_cells(coord) if rich_cells is not None and not limited else None
            if rich:
                runs = []
                for fragment, flags in rich:
                    rich_run = TextRun(text=fragment, provenance=provenance)
                    rich_run.bold, rich_run.italic, rich_run.underline, rich_run.strikeout = flags
                    runs.append(rich_run)
                suffix = text[len(original_text):]
                if suffix:
                    runs.append(TextRun(text=suffix, provenance=provenance))
            paragraph = Paragraph(
                runs=runs,
                provenance=provenance,
            )
            row.append(Cell(paragraphs=[paragraph], row=row_idx, col=col_idx, provenance=provenance))
        rows.append(row)
    _apply_merged_ranges(rows, sheet.merged_ranges)
    return Table(rows=rows)


def _apply_merged_ranges(rows: List[List[Cell]], merged_ranges: List[Tuple[int, int, int, int]]) -> None:
    for first_row, last_row, first_col, last_col in merged_ranges:
        if first_row >= len(rows) or first_col >= len(rows[first_row]):
            continue
        anchor = rows[first_row][first_col]
        # 격자가 잘렸을 수 있으므로 span 이 표 밖을 가리키지 않게 한다.
        anchor.row_span = max(1, min(last_row, len(rows) - 1) - first_row + 1)
        anchor.col_span = max(1, min(last_col, len(rows[first_row]) - 1) - first_col + 1)
        for row_idx in range(first_row, min(last_row + 1, len(rows))):
            for col_idx in range(first_col, min(last_col + 1, len(rows[row_idx]))):
                if row_idx == first_row and col_idx == first_col:
                    continue
                rows[row_idx][col_idx].row_span = 0
                rows[row_idx][col_idx].col_span = 0


def _score_biff_document(document: Document) -> tuple[int, int, int]:
    section_count = len(document.sections)
    table_cells = 0
    text_elements = 0
    for section in document.sections:
        for element in section.elements:
            if hasattr(element, "rows"):
                for row in element.rows:
                    table_cells += len(row)
            elif hasattr(element, "runs"):
                text_elements += 1
    return (section_count, table_cells, text_elements)


class XLSReader:
    format_name = "xls"
    extensions = (".xls",)

    def __init__(self, password=None):
        self._password = password

    def read(self, file_path: str) -> Document:
        doc = Document(source_format="xls")
        try:
            validate_file_size(file_path, MAX_OLE_DOCUMENT_SIZE)
        except ResourceLimitError as exc:
            doc.errors.append(f"ERR: XLS stream validation failed: {exc}")
            return doc

        try:
            ole = cfb.OleFileIO(file_path)
        except Exception as exc:
            doc.errors.append(f"ERR: XLS OLE 파일 열기 실패: {exc}")
            return doc

        stream_budget = ByteBudget(MAX_OLE_DOCUMENT_SIZE)
        try:
            if is_encrypted_container(ole):
                doc.errors.append("ERR: XLS 암호로 보호된 문서입니다")
                return doc
            stream_names = [name for name in ("Workbook", "Book") if ole.exists(name)]
            if not stream_names:
                doc.errors.append("ERR: XLS Workbook stream not found")
                return doc

            best_document = None
            best_score = None
            for stream_name in stream_names:
                try:
                    workbook_data = read_ole_stream(
                        ole,
                        stream_name,
                        max_bytes=MAX_OLE_STREAM_SIZE,
                        budget=stream_budget,
                    )
                    if has_filepass_record(workbook_data):
                        try:
                            from ..crypto.legacy import LegacyCryptoError, decrypt_xls_workbook
                            workbook_data = decrypt_xls_workbook(workbook_data, self._password)
                        except Exception as exc:
                            if self._password is not None and isinstance(exc, LegacyCryptoError):
                                doc.errors.append("ERR: 암호화된 문서 XLS: " + str(exc))
                            else:
                                doc.errors.append(
                                    f"ERR: XLS {stream_name} 은 암호로 보호되어 있습니다 (FILEPASS)"
                                )
                            continue
                    candidate = parse_biff_workbook(workbook_data, workbook_stream=stream_name)
                    score = _score_biff_document(candidate)
                    if best_document is None or score > best_score:
                        best_document = candidate
                        best_score = score
                except BoundedIOError as exc:
                    fatal_doc = Document(source_format="xls")
                    fatal_doc.errors.append(
                        f"ERR: XLS stream validation failed: {exc}"
                    )
                    doc = fatal_doc
                    return doc
                except Exception as exc:
                    doc.errors.append(f"ERR: XLS {stream_name} stream 처리 실패: {exc}")
                    continue
            if best_document is not None:
                if doc.errors:
                    best_document.errors.extend(doc.errors)
                doc = best_document
                prepend_summary(ole, doc, "XLS", stream_budget, warn_partial=False)
                return doc
            return doc
        except Exception as exc:
            doc.errors.append(f"ERR: XLS 파싱 중 오류: {exc}")
            return doc
        finally:
            append_recovery_warnings(ole, doc.errors)
            ole.close()
