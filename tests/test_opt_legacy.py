import struct

from dochan.office_binary.doc import SECTION_BREAK, _line_quality
from dochan.office_binary.officeart import Limits, parse_header, parse_records, walk_records
from dochan.office_binary.ppt import _find_next_record_offset


def test_doc_fallback_quality_retains_character_classes():
    # Arabic decimal and superscript digits count, but fractions do not.
    assert _line_quality(['Az9 \t.,:;!?-_/()[] @#', '가١²½�', SECTION_BREAK]) == 73
    assert _line_quality([]) == 0
    assert _line_quality([SECTION_BREAK]) == 12


def test_officeart_count_and_truncation_keep_their_order():
    leaf = struct.pack('<HHI', 0x1230, 0xF123, 1) + b'a'
    container = struct.pack('<HHI', 15, 0xF000, len(leaf) + 1) + leaf + b'x'
    data = bytearray(container + leaf)
    errors = []
    records = list(walk_records(parse_records(data, limits=Limits(max_records=2), errors=errors)))
    assert [record.offset for record in records] == [0, 8]
    assert records[1].header == parse_header(data, 8)
    assert errors == ['WARN: OfficeArt record count limit exceeded']
    data[16] = ord('b')
    assert bytes(records[1].data) == b'b'

    errors.clear()
    records = list(walk_records(parse_records(data, errors=errors)))
    assert [record.offset for record in records] == [0, 8, len(container)]
    assert errors == ['WARN: OfficeArt truncated record at 17']


def test_ppt_recovery_scan_accepts_the_last_complete_header():
    header = struct.pack('<HHI', 0xFFFF, 0xFFFF, 0)
    data = b'\xff' * 12 + header
    assert _find_next_record_offset(data, 0) == 12
    assert _find_next_record_offset(data, 13) is None
    assert _find_next_record_offset(data[:-1], 0) is None
