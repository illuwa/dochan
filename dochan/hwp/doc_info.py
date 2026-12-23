"""
hwp/doc_info.py — DocInfo 스트림 파싱
DocInfo에는 문서 전체에서 참조하는 서식 정보가 포함됨:
- FaceName (글꼴 이름)
- CharShape (글자 모양)
- ParaShape (문단 모양)
- Style (스타일)
- BinData (바이너리 데이터 참조)
"""

import struct
from dataclasses import dataclass, field
from typing import Dict, List

from ..utils.safe_decompress import MAX_DECOMPRESSED_SIZE, safe_zlib_decompress

from ..constants import (
    HWPTAG_DOCUMENT_PROPERTIES, HWPTAG_BIN_DATA, HWPTAG_FACE_NAME, HWPTAG_CHAR_SHAPE,
    HWPTAG_PARA_SHAPE, HWPTAG_STYLE,
)
from ..model.style import FaceName, ParaShape, StyleEntry
from .records.char_shape import CharShape
from .records.style import parse_style_record
from .revisions import parse_change, parse_author, HWPTAG_TRACK_CHANGE, HWPTAG_TRACK_CHANGE_AUTHOR


# Public corpus maximum is 5,361; retain the original independent cap.
MAX_HWP_RECORDS = 200_000


@dataclass
class HWPParaShape(ParaShape):
    """HWP 문단 모양 속성1의 0 기반 개요 수준."""
    heading_level: int = 0


@dataclass
class BinDataEntry:
    """BinData 항목 (DocInfo 내)"""
    type: int = 0        # 0=LINK, 1=EMBEDDING, 2=STORAGE
    abs_path: str = ""
    rel_path: str = ""
    bin_data_id: int = 0
    extension: str = ""


@dataclass
class DocInfo:
    """DocInfo 스트림 전체 파싱 결과"""
    face_names: List[FaceName] = field(default_factory=list)
    char_shapes: List[CharShape] = field(default_factory=list)
    para_shapes: List[ParaShape] = field(default_factory=list)
    styles: List[StyleEntry] = field(default_factory=list)
    bin_data_entries: List[BinDataEntry] = field(default_factory=list)
    section_count: int = 0
    errors: List[str] = field(default_factory=list)
    track_changes: Dict[int, object] = field(default_factory=dict)
    track_authors: List[object] = field(default_factory=list)


class DocInfoParser:

    def __init__(self):
        self.errors = []

    def parse_stream(self, stream_data: bytes, is_compressed: bool) -> DocInfo:
        if is_compressed:
            try:
                stream_data = safe_zlib_decompress(stream_data, max_size=MAX_DECOMPRESSED_SIZE)
            except ValueError as exc:
                if "Decompressed size exceeds limit" not in str(exc):
                    raise
                self.errors.append(f"ERR: HWP DocInfo size limit: {exc}")
                return DocInfo(errors=list(self.errors))

        doc_info = DocInfo()
        records = self._read_all_records(stream_data)
        change_index = 0

        for rec_tag, rec_data in records:
            try:
                if rec_tag == HWPTAG_DOCUMENT_PROPERTIES:
                    self._parse_doc_properties(rec_data, doc_info)
                elif rec_tag == HWPTAG_FACE_NAME:
                    self._parse_face_name(rec_data, doc_info)
                elif rec_tag == HWPTAG_CHAR_SHAPE:
                    doc_info.char_shapes.append(CharShape.parse(rec_data))
                elif rec_tag == HWPTAG_PARA_SHAPE:
                    self._parse_para_shape(rec_data, doc_info)
                elif rec_tag == HWPTAG_STYLE:
                    sr = parse_style_record(rec_data)
                    doc_info.styles.append(StyleEntry(
                        name=sr.name,
                        type=sr.type,
                        char_shape_id=sr.char_shape_id,
                        para_shape_id=sr.para_shape_id,
                        next_style_id=sr.next_style_id,
                    ))
                elif rec_tag == HWPTAG_BIN_DATA:
                    self._parse_bin_data(rec_data, doc_info)
                elif rec_tag == HWPTAG_TRACK_CHANGE:
                    # 실패한 레코드도 번호를 차지한다. 뒤 참조를 앞당기지 않는다.
                    change_index += 1
                    doc_info.track_changes[change_index] = parse_change(rec_data)
                elif rec_tag == HWPTAG_TRACK_CHANGE_AUTHOR:
                    doc_info.track_authors.append(None)
                    doc_info.track_authors[-1] = parse_author(rec_data)
            except Exception as e:
                doc_info.errors.append(f"WARN: DocInfo 레코드 {rec_tag} 파싱 실패: {e}")

        doc_info.errors.extend(self.errors)
        return doc_info

    def _read_all_records(self, data: bytes):
        """레코드 순차 읽기 (트리 구축 불필요 — DocInfo는 flat)"""
        records = []
        # Compressed input was checked by safe_zlib_decompress. Uncompressed
        # DocInfo and direct record-reader calls still need this guard.
        if len(data) > MAX_DECOMPRESSED_SIZE:
            self.errors.append("ERR: HWP DocInfo size exceeds limit")
            return records
        i = 0
        while i < len(data) - 3:
            if len(records) >= MAX_HWP_RECORDS:
                self.errors.append(
                    "ERR: HWP DocInfo record count exceeds limit: "
                    f"more than {MAX_HWP_RECORDS}"
                )
                break
            try:
                header = struct.unpack_from("<I", data, i)[0]
                tag_id = header & 0x3FF
                size = (header >> 20) & 0xFFF

                if size == 0xFFF:
                    if i + 8 > len(data):
                        raise ValueError("truncated extended record header")
                    size = struct.unpack_from("<I", data, i + 4)[0]
                    payload_start = i + 8
                    payload_end = payload_start + size
                    if payload_end > len(data):
                        raise ValueError(
                            f"truncated record payload: declared={size}, "
                            f"available={max(len(data) - payload_start, 0)}"
                        )
                    rec_data = data[payload_start:payload_end]
                    records.append((tag_id, rec_data))
                    i = payload_end
                else:
                    payload_start = i + 4
                    payload_end = payload_start + size
                    if payload_end > len(data):
                        raise ValueError(
                            f"truncated record payload: declared={size}, "
                            f"available={max(len(data) - payload_start, 0)}"
                        )
                    rec_data = data[payload_start:payload_end]
                    records.append((tag_id, rec_data))
                    i = payload_end
            except ValueError as e:
                self.errors.append(f"ERR: DocInfo 레코드 읽기 실패 offset={i}: {e}")
                break
            except Exception as e:
                self.errors.append(f"ERR: DocInfo 레코드 읽기 실패 offset={i}: {e}")
                i += 4
        return records

    def _parse_doc_properties(self, data: bytes, doc_info: DocInfo):
        """DOCUMENT_PROPERTIES — 섹션 수 등"""
        # 레거시 DES 암호 문서의 문서 속성 레코드는 표 14 앞에 256바이트
        # 난수 채움을 둔다 — 공개 표본 password-12345.hwp 에서 282 =
        # 256(채움) + 26(표 14) 로 관찰했고, 채움은 배포용 문서의 난수
        # 배열과 같은 MSVC rand 계열 출력이다(파일 안에 저장되지 않으며
        # 파싱에 쓰이지 않는다). 평문 코퍼스 5,699건의 레코드 0은 모두
        # 26바이트 이하라 이 분기는 암호 문서에서만 탄다.
        if len(data) > 256:
            data = data[256:]
        if len(data) >= 2:
            doc_info.section_count = struct.unpack_from("<H", data, 0)[0]

    def _parse_face_name(self, data: bytes, doc_info: DocInfo):
        """FACE_NAME — 글꼴 이름 파싱"""
        fn = FaceName()
        if len(data) < 3:
            doc_info.face_names.append(fn)
            return

        # offset 0: UINT8 속성
        fn.type_info = data[0]
        i = 1

        # 이름 (WORD len + WCHAR[len])
        if i + 2 > len(data):
            doc_info.face_names.append(fn)
            return
        name_len = struct.unpack_from("<H", data, i)[0]
        i += 2
        if name_len > 0 and i + name_len * 2 <= len(data):
            fn.name = data[i:i + name_len * 2].decode('utf-16-le', errors='replace').rstrip('\x00')

        doc_info.face_names.append(fn)

    def _parse_para_shape(self, data: bytes, doc_info: DocInfo):
        """PARA_SHAPE — 문단 모양 파싱"""
        ps = HWPParaShape()
        if len(data) < 4:
            doc_info.para_shapes.append(ps)
            return

        # offset 0: UINT32 속성1
        props = struct.unpack_from("<I", data, 0)[0]
        ps.align = (props >> 2) & 0x7  # bit 2-4: 정렬 (공개 HWP/HWPX 쌍 확인)
        ps.heading_type = (props >> 23) & 0x3
        ps.heading_level = (props >> 25) & 0x7

        # offset 4: INT32 왼쪽 여백
        if len(data) >= 8:
            ps.left_margin = struct.unpack_from("<i", data, 4)[0]
        # offset 8: INT32 오른쪽 여백
        if len(data) >= 12:
            ps.right_margin = struct.unpack_from("<i", data, 8)[0]
        # offset 12: INT32 들여쓰기
        if len(data) >= 16:
            ps.indent = struct.unpack_from("<i", data, 12)[0]

        # offset 20: INT32 줄 간격 종류
        if len(data) >= 24:
            ps.line_spacing_type = struct.unpack_from("<i", data, 20)[0]
        # offset 24: INT32 줄 간격
        if len(data) >= 28:
            ps.line_spacing = struct.unpack_from("<i", data, 24)[0]

        doc_info.para_shapes.append(ps)

    def _parse_bin_data(self, data: bytes, doc_info: DocInfo):
        """BIN_DATA — 바이너리 데이터 참조"""
        entry = BinDataEntry()
        if len(data) < 2:
            doc_info.bin_data_entries.append(entry)
            return

        # offset 0: UINT16 속성
        props = struct.unpack_from("<H", data, 0)[0]
        entry.type = props & 0xF  # bit 0-3: Type

        i = 2

        if entry.type == 0:  # LINK
            # 절대 경로
            if i + 2 <= len(data):
                path_len = struct.unpack_from("<H", data, i)[0]
                i += 2
                if path_len > 0 and i + path_len * 2 <= len(data):
                    entry.abs_path = data[i:i + path_len * 2].decode('utf-16-le', errors='replace').rstrip('\x00')
                    i += path_len * 2
            # 상대 경로
            if i + 2 <= len(data):
                path_len = struct.unpack_from("<H", data, i)[0]
                i += 2
                if path_len > 0 and i + path_len * 2 <= len(data):
                    entry.rel_path = data[i:i + path_len * 2].decode('utf-16-le', errors='replace').rstrip('\x00')
                    i += path_len * 2

        elif entry.type in (1, 2):  # EMBEDDING or STORAGE
            # BinData ID
            if i + 2 <= len(data):
                entry.bin_data_id = struct.unpack_from("<H", data, i)[0]
                i += 2
            # STORAGE points to BINxxxx.OLE and has no extension field.
            if entry.type == 1 and i + 2 <= len(data):
                ext_len = struct.unpack_from("<H", data, i)[0]
                i += 2
                if ext_len > 0 and i + ext_len * 2 <= len(data):
                    entry.extension = data[i:i + ext_len * 2].decode('utf-16-le', errors='replace').rstrip('\x00')

        doc_info.bin_data_entries.append(entry)
