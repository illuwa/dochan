"""
hwpx/parser.py — HWPX (OWPML) 전체 파서
HWPX는 ZIP 아카이브 내부에 XML 파일들로 구성.
KS X 6101:2011 / OWPML 표준 기반.

구조:
  META-INF/manifest.xml — 파일 목록
  Contents/header.xml — 문서 헤더 (글꼴/글자모양/문단모양/스타일)
  Contents/content.hpf — 섹션 목록 + 바이너리 항목 매핑
  Contents/section0.xml, section1.xml, ... — 본문
  BinData/ — 바이너리 데이터 (이미지 등)
"""
import os
from io import StringIO
from itertools import islice

import posixpath
import re
import zipfile
from typing import BinaryIO, Optional, Sequence, Union
from urllib.parse import unquote

from ..utils import safe_xml as etree
from ..utils.heading_font import (
    MAX_FONT_HEADING_LENGTH, MAX_FONT_HEADING_PARAGRAPHS,
    finalize_font_headings, first_visible_font_size,
    heading_level_from_style_name, is_nonheading_style_name,
)

from ..model.document import Document, Section, Paragraph, TextRun
from ..model.table import Table, Cell
from ..model.equation import Equation
from ..model.image import Image
from ..model.header_footer import HeaderFooter, Footnote
from ..model.style import FaceName, ParaShape, StyleEntry
from ..hwp.records.char_shape import CharShape
from ..hwp.forms import caption_display
from ..hwp.records.ctrl_header import field_command_to_url
from . import charts
from .revisions import RevisionProjector, validate_revision_mode
from .tags import LOCAL_TAGS, TagCache, split_tag
from .crypto import (AESBudget, HWPXCryptoError, MAX_MANIFEST_SIZE, MAX_SPIN_COUNT, decrypt_part,
                     read_encryption_manifest)
from ..constants import MAX_OUTLINE_HEADING_LEVEL

# Zip bomb protection constants
MAX_FILE_SIZE = 100 * 1024 * 1024  # 100MB
# 단일 deflate 스트림의 압축률만으로는 zip bomb 여부를 판단하지 않는다.
# BMP 등 비압축 픽셀 포맷은 단색 영역이 넓은 실사용 이미지에서도 흔히 100배를
# 넘긴다 (실측: 기상청 보도자료의 7.85MB BMP 차트가 101.1배). 실질적 방어는
# 절대 해제 크기 상한(MAX_FILE_SIZE)이 담당하므로, 여기서는 그 상한 근처까지
# 도달하고도 원본이 비정상적으로 작은 명백한 이상치만 걸러낸다.
MAX_COMPRESSION_RATIO = 2000


def _compression_ratio_exceeded(file_size: int, compress_size: int) -> bool:
    """zip 항목의 압축 해제 비율이 이상치로 볼 만큼 큰지 판단."""
    return compress_size > 0 and file_size / compress_size > MAX_COMPRESSION_RATIO

# 표/도형 폭주 방어
MAX_TABLE_CELLS = 1_000_000          # 표 하나가 주장할 수 있는 최대 격자 크기
# 문서 전체에서 실체화할 셀 총량. 표를 여럿 두어 상한을 우회하는 메모리 폭탄을 막는다.
# 실측 기준 실문서 80개의 셀 총합이 31,399개이므로 20만이면 충분히 여유롭다.
MAX_DOCUMENT_CELLS = 200_000
# 서식 런만 제한한다. 초과 텍스트와 문단/개체 경계는 무서식으로 보존한다.
# 공개 HWPX 실측 최대 33,617개의 4.46배이다.
# 근거: docs/benchmarks/2026-10-03-hwp-runs-real-docs.md.
MAX_DOCUMENT_TEXT_RUNS = 150_000
# 공개 문서의 문단+각주 최대 31,301개에 여유를 둔 예약 상한이다.
# 문단 분할 가능성이 있는 개체 경계도 미리 예약한다.
MAX_DOCUMENT_BODY_NODES = 150_000
MAX_DRAWING_DEPTH = 32
MAX_FIELD_DEPTH = 64                 # 짝이 안 맞는 fieldBegin 이 무한히 쌓이는 것을 막는다
MAX_FONT_SIZE_PT = 4096.0            # HWP 스펙상 글자 크기 상한

# header.xml / content.hpf 도 zip bomb 대상이다
MAX_META_FILE_SIZE = 32 * 1024 * 1024

# OUTLINE 레벨을 Markdown 헤딩으로 승격할 상한.
# 한글 규정문서는 '개요 5' 같은 깊은 레벨을 평범한 본문 열거 항목에 쓰는 일이 잦아서,
# 전 레벨을 승격하면 목록이 통째로 헤딩이 된다. 상한은 constants.MAX_OUTLINE_HEADING_LEVEL 이다.

# 패키지 자체의 폭주 방어 — 엔트리 수·해제 총량·XML 크기·섹션 수 상한
MAX_XML_FILE_SIZE = 32 * 1024 * 1024
# 본문 섹션은 표가 많은 공개 통계 보도자료에서 41.7MB 가 나와 따로 둔다(파싱 2초·RSS 0.5GB 실측).
MAX_SECTION_XML_SIZE = 64 * 1024 * 1024
MAX_XML_ELEMENTS = 1000000
MAX_ARCHIVE_UNCOMPRESSED_SIZE = 512 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000
# 넘으면 섹션을 읽기 전에 문서를 거부한다(손상 ZIP 복구 경로와 같은 값). 실물 문서의 섹션 수는
# docs/benchmarks/2026-12-26-hwpx-manifest-section-limit.md 에 적어 두었다.
MAX_SECTION_COUNT = 1000
MAX_TABLE_SPAN = 200000

# Count placements, not unique parts: repeated references also consume budgets.
MAX_DOCUMENT_CHARTS = 256
MAX_DOCUMENT_CHART_BYTES = 32 * 1024 * 1024
MAX_DOCUMENT_CHART_SERIES = 1024
MAX_DOCUMENT_CHART_POINTS = 200_000
MAX_DOCUMENT_CHART_CELLS = 200_000


# Safe XML parser (XXE protection)
_safe_xml_parser = etree.XMLParser(resolve_entities=False, no_network=True)

# XML 1.0 Char 생산 규칙에 없는 C0 제어문자 (탭/개행/캐리지리턴은 허용됨).
# UTF-8 에서는 0x00-0x1F 범위가 항상 단독 바이트로만 나타나므로(멀티바이트
# 시퀀스의 후행 바이트는 절대 0x80 미만일 수 없다) 디코딩 전에 바이트 단위로
# 제거해도 안전하다.
_INVALID_XML_CHAR_RE = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_APPLE_DOUBLE = b"\x00\x05\x16\x07"  # macOS 가 압축할 때 끼워 넣는 ._ 파일의 머리


def _parse_xml_tolerant(data: bytes, *, sanitize=True):
    """일부 실제 문서에는 XML 1.0에서 금지된 제어문자가 하나씩 섞여 있어
    XML 파서가 전체를 못 읽는 경우가 있다. 그런 경우 무효 문자만 제거하고
    한 번 더 시도한다 — 그래도 안 되면(다른 종류의 오류) 원래 예외를
    그대로 올려 호출자의 기존 처리 로직을 그대로 탄다.
    """
    if sanitize:
        data = etree.sanitize_dtd(data)
    try:
        return etree.fromstring(data, parser=_safe_xml_parser)
    except etree.XMLSyntaxError:
        cleaned = _INVALID_XML_CHAR_RE.sub(b"", data)
        if cleaned == data:
            raise
        return etree.fromstring(cleaned, parser=_safe_xml_parser)

# OWPML 네임스페이스
NS = {
    'hp': 'http://www.hancom.co.kr/hwpml/2011/paragraph',
    'hs': 'http://www.hancom.co.kr/hwpml/2011/section',
    'hc': 'http://www.hancom.co.kr/hwpml/2011/core',
    'hpf': 'urn:oasis:names:tc:opendocument:xmlns:container',
}
_SWITCH_TAG = '{%s}switch' % NS['hp']
_CELL_TAG = '{%s}tc' % NS['hp']

# <hp:switch>/<hp:case required-namespace="..."> 에서 우리가 해석할 수 있다고 선언하는 확장.
# 이 목록에 없는 case 는 건너뛰고 <hp:default> 를 쓴다.
#
# HwpUnitChar 는 일부러 제외한다. 그 분기의 값은 default 와 단위계가 달라 정확히 1/2 스케일이며
# (실측: 같은 문서의 .hwp/.hwpx 쌍 76개에서 여백 3468건이 예외 없이 2.0배 차이),
# 우리는 그 단위를 해석하지 않는다. default 를 써야 HWP 바이너리 경로와 값이 일치한다.
SUPPORTED_SWITCH_NAMESPACES = {
    'http://www.hancom.co.kr/hwpml/2016/paragraph',
    'http://www.hancom.co.kr/hwpml/2016/ooxmlchart',
}

# <hp:run> 아래에 올 수 있는 도형 컨테이너. 내부에 <hp:drawText> 로 텍스트를 품는다.
# compose(글자 겹치기)는 여기 넣지 않는다 — drawText 가 없고 composeText 속성이 본문이다.
DRAWING_TAGS = {
    'rect', 'ellipse', 'line', 'connectLine', 'curve', 'polygon',
    'arc', 'container', 'ole',
}
FORM_TAGS = {'btn', 'checkBtn', 'radioBtn', 'comboBox', 'edit'}
_INVISIBLE_STRIKEOUT_SHAPES = {'NONE', '3D', '3D_REVERS', 'THICK_3D', 'THICK_3D_REVERS'}

# 스타일 이름에서 개요 수준을 읽어내기 위한 패턴 ("개요 1", "Outline 2", "Heading 3")
_ALIGN_MAP = {'JUSTIFY': 0, 'LEFT': 1, 'RIGHT': 2, 'CENTER': 3, 'DISTRIBUTE': 4}
_STYLE_TYPE_MAP = {'PARA': 0, 'CHAR': 1}
_HEADER_ENTRIES = TagCache(lambda tag: split_tag(tag) in ('charPr', 'paraPr', 'style', 'font'))
_BODY_BLOCK_TAGS = DRAWING_TAGS | {'p', 'memo', 'tbl', 'pic', 'equation', 'chart', 'header', 'footer'}
_NOTE_TAGS = {'footNote', 'endNote', 'hiddenComment'}


class HWPXParser:

    def __init__(self):
        self._reset()

    def _reset(self):
        """인스턴스 상태 초기화. 같은 파서로 두 번 parse 해도 값이 섞이지 않게 한다."""
        self.errors = []
        self._revisions = RevisionProjector(self.errors)
        self._bin_path_by_id = {}     # content.hpf 의 item id → zip 내 전체 경로
        self._bin_path_by_stem = {}   # 파일명(확장자 제외) → zip 내 전체 경로 (폴백)
        self._section_files = []
        self._unproven_sections = set()  # 이름 탐색으로 골랐지만 본문인지 아직 확인하지 못한 섹션
        self._skipped_candidates = []  # 0바이트이거나 macOS 가 만든 부속 파일이라 뺀 후보
        self._char_shapes = []        # 본문 서식 조회용 (dict 목록)
        self._char_shapes_by_id = {}  # charPr id → 본문 서식 (XML 등장 순서와 무관)
        self._para_prs = {}           # paraPr id → {'heading_type', 'heading_level'}
        self._styles = {}             # style id → {'name', 'eng_name', 'para_pr_id'}
        self._face_names = []
        self._para_shapes = []
        self._style_entries = []
        self._char_shape_entries = []
        self._link_stack = []         # 문단 스코프 하이퍼링크 스택 (top 이 현재 유효 URL)
        self._field_overflow = 0      # 상한을 넘겨 버려진 fieldBegin 수 (짝 맞추기용)
        self._note_seq = 0            # 각주/미주 참조 번호
        self._cell_budget = MAX_DOCUMENT_CELLS
        self._text_runs_remaining = MAX_DOCUMENT_TEXT_RUNS
        self._text_run_budget_warned = False
        self._body_nodes_remaining = MAX_DOCUMENT_BODY_NODES
        self._body_budget_exceeded = False
        self._body_tail = StringIO()
        self._body_tail_run = None
        self._part_name_map = {}  # normalized package path -> ZIP entry name
        self._table_cells_remaining = MAX_TABLE_CELLS
        self._table_cell_budget_exhausted = False
        self._chart_archive = None
        self._section_root = None
        self._section_parents = None
        self._section_cell_nodes = None
        self._section_has_equations = True  # _limit_body_nodes 가 섹션마다 실제 값으로 바꾼다.
        self._chart_cache = {}  # Immutable XML bytes/counts only; never shared models.
        self._chart_seen = set()
        # 중첩 글상자 문단이 텍스트 뒤에 이미 배치한 그림·각주(id → 개체). 모델에 표지를 남기지 않는다.
        # 개체를 함께 들고 있어야 버려진 셀의 그림 주소를 새 그림이 물려받아 오인되지 않는다.
        self._placed_pictures = {}
        self._chart_count = 0
        self._font_heading_paragraphs = []
        self._chart_bytes = 0
        self._chart_series = 0
        self._chart_points = 0
        self._chart_cells = 0
        self._chart_document_cells = 0  # Actual table cells + grid fillers + charts.
        self._password = None
        self._encrypted_parts = {}
        self._crypto_budget = [MAX_SPIN_COUNT]
        self._crypto_keys = {}
        self._aes_budget = AESBudget()

    def parse(self, file_path: Union[str, os.PathLike[str], BinaryIO], *, include_assets: bool = True,
              revision_mode: str = "preserve", password: Optional[str] = None) -> Document:
        """HWPX 경로 또는 seek 가능한 바이너리 스트림 파싱.

        include_assets=False면 이미지 참조·대체 텍스트·캡션은 보존하고
        이미지 바이너리 로딩만 생략한다. 옵션은 이번 호출에만 적용된다.
        revision_mode는 preserve(기존 텍스트), final(삭제 제외),
        original(삽입 제외). 해석 미확정 범위는 보존하고 errors에 기록한다.
        """
        validate_revision_mode(revision_mode)
        self._reset()
        self._password = password
        self._revisions = RevisionProjector(self.errors, revision_mode)
        doc = Document()
        doc.source_format = "hwpx"

        try:
            from ..utils.zip_salvage import ZipSalvageError, open_document_zip

            with open_document_zip(file_path, self.errors, kind='hwpx') as zf:
                self._chart_archive = zf
                # 패키지 자체가 폭탄인지 먼저 본다 — 엔트리 수·해제 총량·중복 파트.
                infos = zf.infolist()
                if len(infos) > MAX_ARCHIVE_ENTRIES:
                    raise ValueError(
                        f"HWPX entry count exceeds limit: {len(infos)} > {MAX_ARCHIVE_ENTRIES}"
                    )
                total_size = sum(info.file_size for info in infos)
                if total_size > MAX_ARCHIVE_UNCOMPRESSED_SIZE:
                    raise ValueError(
                        "HWPX total uncompressed size exceeds limit: "
                        f"{total_size} > {MAX_ARCHIVE_UNCOMPRESSED_SIZE}"
                    )
                for info in infos:
                    normalized = _normalize_part_name(info.filename)
                    if normalized in self._part_name_map:
                        raise ValueError(f"duplicate HWPX part name: {normalized}")
                    self._part_name_map[normalized] = info.filename

                mimetype_part = self._part_name_map.get("mimetype")
                if mimetype_part is None:
                    raise ValueError("HWPX mimetype marker is missing")
                mimetype = self._read_zip_part(zf, mimetype_part, 128).decode(
                    "ascii", errors="strict"
                ).strip()
                if mimetype != "application/hwp+zip":
                    raise ValueError(f"invalid HWPX mimetype marker: {mimetype!r}")

                manifest_name = self._part_name_map.get('META-INF/manifest.xml')
                if manifest_name:
                    try:
                        manifest = self._read_zip_part(zf, manifest_name, MAX_MANIFEST_SIZE)
                    except Exception:
                        self.errors.append('META-INF/manifest.xml 읽기 실패')
                        manifest = None
                    if manifest is not None and b'encryption-data' in manifest:
                        self._encrypted_parts = read_encryption_manifest(
                            manifest, self._part_name_map, self._encrypted_limit)
                        if any(self._part_name_map[name] != name
                               for name in self._encrypted_parts):
                            raise HWPXCryptoError(
                                'ERR: 지원하지 않는 HWPX 암호화 또는 손상된 암호화 데이터')
                        logical_total = total_size + sum(
                            metadata[4] - zf.getinfo(name).file_size
                            for name, metadata in self._encrypted_parts.items())
                        if logical_total > MAX_ARCHIVE_UNCOMPRESSED_SIZE:
                            raise HWPXCryptoError(
                                'ERR: 지원하지 않는 HWPX 암호화 또는 손상된 암호화 데이터')
                        if self._encrypted_parts and password is None:
                            raise HWPXCryptoError('ERR: 암호화된 HWPX 문서 — 암호가 필요함')
                        if self._encrypted_parts:
                            # 본문이 평문이고 그림만 암호화된 문서에서도 틀린 암호를 조용히
                            # 넘기지 않도록, 가장 작은 암호화 파트로 암호를 먼저 확인한다.
                            probe = min(self._encrypted_parts,
                                        key=lambda name: (zf.getinfo(name).file_size, name))
                            self._read_zip_part(zf, probe, self._encrypted_limit(probe))

                # content.hpf 를 한 번만 읽어 섹션 목록과 바이너리 매핑을 함께 얻는다
                self._read_content_hpf(zf)

                # 바이너리 데이터 인덱스 (content.hpf 에 없는 항목 폴백)
                self._collect_bin_data(zf)

                # 글자모양/문단모양/스타일 파싱
                self._parse_header_xml(zf)

                # 각 섹션 파싱
                for sf in list(self._section_files):
                    try:
                        info = zf.getinfo(sf)
                        if info.file_size > MAX_SECTION_XML_SIZE + (
                                16 if sf in self._encrypted_parts else 0):
                            self.errors.append(f"ERR: 섹션 {sf} 크기 초과: {info.file_size} bytes")
                            continue
                        if _compression_ratio_exceeded(info.file_size, info.compress_size):
                            self.errors.append(f"ERR: 섹션 {sf} 압축률 초과")
                            continue
                        # Release the previous section's tree before parsing
                        # the next, so two large trees never live together.
                        self._section_root = None
                        self._section_parents = None
                        self._section_cell_nodes = None
                        xml_data = self._read_zip_part(zf, sf, MAX_SECTION_XML_SIZE)
                        if sf in self._unproven_sections and not self._may_be_section(sf, xml_data):
                            self._section_files.remove(sf)
                            continue
                        section = self._parse_section_xml(xml_data, part_name=sf)
                        doc.sections.append(section)
                    except Exception as e:
                        if isinstance(e, HWPXCryptoError):
                            raise
                        self.errors.append(f"ERR: 섹션 {sf} 파싱 실패: {e}")

                if self._skipped_candidates:
                    self.errors.append(
                        f"WARN: 비어 있거나 macOS 부속 파일인 section 이름의 파일 "
                        f"{len(self._skipped_candidates)}개를 건너뜀(첫 파일 {self._skipped_candidates[0]})")
                if not self._section_files:
                    self.errors.append("ERR: HWPX section parts not found")

                # 이미지 바이너리 데이터 로드
                if include_assets:
                    self._load_image_data(zf, doc)

        except zipfile.BadZipFile:
            self.errors.append("ERR: 유효하지 않은 HWPX 파일")
        except HWPXCryptoError as e:
            self.errors.append(str(e))
        except Exception as e:
            # The ZIP opener has already recorded its exact fatal diagnostic.
            if not isinstance(e, ZipSalvageError):
                self.errors.append(f"ERR: HWPX 파싱 실패: {e}")
        finally:
            # No closed ZIP handle, source XML or section nodes escape parse().
            self._chart_archive = None
            self._section_root = None
            self._section_parents = None
            self._section_cell_nodes = None
            self._chart_cache.clear()
            self._chart_seen.clear()
            self._placed_pictures.clear()
            self._password = None
            self._crypto_keys.clear()

        # HWP 경로(reader.py)와 대칭이 되도록 서식 목록을 문서에 실어준다
        doc.char_shapes = self._char_shape_entries
        doc.para_shapes = self._para_shapes
        doc.styles = self._style_entries
        doc.face_names = self._face_names
        if self._body_tail_run is not None:
            self._body_tail_run.text = self._body_tail.getvalue()
        self._body_tail.close()
        try:
            finalize_font_headings(self._font_heading_paragraphs, doc=doc)
        finally:
            self._font_heading_paragraphs.clear()
        doc.errors = self.errors
        return doc

    def _read_zip_part(self, zf: zipfile.ZipFile, name: str, max_size: int) -> bytes:
        """zip 파트를 크기·압축률 상한 안에서만 읽는다."""
        info = zf.getinfo(name)
        encrypted = name in self._encrypted_parts
        if info.file_size > max_size + (16 if encrypted else 0):
            raise ValueError(
                f"{name} size exceeds limit: {info.file_size} > {max_size}"
            )
        if encrypted and info.file_size > self._aes_budget.remaining:
            raise HWPXCryptoError('ERR: 암호화된 HWPX 문서 — AES 작업량 상한 초과')
        if _compression_ratio_exceeded(info.file_size, info.compress_size):
            raise ValueError(f"{name} compression ratio exceeds limit")
        # zf.read() 는 압축을 전부 푼 뒤 선언 크기로 잘라, 크기를 속인 파트가 위 상한을 피한다. 크기를 주고 읽으면 선언
        # 크기에서 멈춘다. bzip2·LZMA 는 출력 상한을 줄 수 없어 입력을 나눠 읽는다. 0바이트도 읽어야 CRC 를 확인한다.
        bounded = info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        step = max(info.file_size, 1) if bounded else 4096
        with zf.open(info) as stream:
            data = b''.join(iter(lambda: stream.read(step), b''))
        if encrypted:
            plain = decrypt_part(data, self._encrypted_parts[name], self._password,
                                 max_size, self._crypto_budget, self._crypto_keys,
                                 self._aes_budget)
            return plain
        return data

    @staticmethod
    def _encrypted_limit(name):
        if re.search(r'(^|/)section\d+\.xml$', name, re.IGNORECASE):
            return MAX_SECTION_XML_SIZE
        if name.startswith('BinData/'):
            return MAX_FILE_SIZE
        return MAX_XML_FILE_SIZE

    # ── Chart/ parts (only read while the package is open) ──

    def _chart_error(self, code: str, detail: str) -> None:
        message = f"[chart:{code}] {detail}"
        if message not in self.errors:
            self.errors.append(message)

    def _parse_chart_elem(self, elem) -> list:
        self._chart_seen.add(elem)
        self._chart_count += 1
        if self._chart_count > MAX_DOCUMENT_CHARTS:
            self._chart_error("document_limit", "chart placement count exceeded")
            return []
        if elem.tag != '{%s}chart' % NS['hp']:
            self._chart_error("unsupported_namespace", "expected hp:chart QName")
            return []

        ref = elem.get('chartIDRef', '')
        # Root-relative exact package names, never URLs/manifest IDs/normalized
        # aliases. Reject traversal even if normpath would end inside Chart/.
        if (not ref.startswith('Chart/') or not ref.endswith('.xml')
                or len(ref) > 1024 or any(c in ref for c in '\\:%?#')
                or any(ord(c) < 33 or ord(c) == 127 for c in ref)
                or any(p in ('', '.', '..') for p in ref.split('/'))):
            self._chart_error("invalid_reference", "expected an exact Chart/ XML package path")
            return []
        label = ref[:120]
        actual = self._part_name_map.get(ref)
        if actual is None:
            self._chart_error("missing_part", label)
            return []
        if actual != ref:
            self._chart_error("invalid_reference", "noncanonical ZIP chart part name")
            return []
        zf = self._chart_archive
        if zf is None:
            self._chart_error("part_read", "chart requires an open HWPX package")
            return []

        try:
            info = zf.getinfo(actual)
            if (info.file_size > charts.MAX_XML_BYTES + (
                    16 if actual in self._encrypted_parts else 0)
                    or (info.file_size > 0 and info.compress_size <= 0)
                    or _compression_ratio_exceeded(info.file_size, info.compress_size)):
                self._chart_error("limit", label + ": ZIP size/compression ratio exceeded")
                return []
            if self._chart_bytes + info.file_size > MAX_DOCUMENT_CHART_BYTES:
                self._chart_error("document_limit", "chart XML byte budget exceeded")
                return []
            self._chart_bytes += info.file_size
            if actual not in self._chart_cache:
                # ZipFile.read() has no bound. Check both metadata and bytes
                # actually returned, including a one-byte overrun sentinel.
                if actual in self._encrypted_parts:
                    data = self._read_zip_part(zf, actual, charts.MAX_XML_BYTES)
                else:
                    with zf.open(actual) as stream:
                        data = stream.read(charts.MAX_XML_BYTES + 1)
                if len(data) > charts.MAX_XML_BYTES:
                    self._chart_error("limit", label + ": chart XML bytes exceeded")
                    return []
                if actual not in self._encrypted_parts and len(data) != info.file_size:
                    self._chart_error("part_read", label + ": ZIP size mismatch")
                    return []
                series, points = _chart_input_counts(data)
                self._chart_cache[actual] = (data, series, points)
            data, series, points = self._chart_cache[actual]
        except HWPXCryptoError:
            self._chart_error("part_read", label + ": encrypted chart part failed validation")
            return []
        except Exception:
            # ZIP codecs have different exception classes (zlib/LZMA/CRC,
            # encryption, unsupported methods). Isolate a damaged chart part
            # without discarding its surrounding section text.
            self._chart_error("part_read", label + ": unreadable/corrupt ZIP part")
            return []

        if (self._chart_series + series > MAX_DOCUMENT_CHART_SERIES
                or self._chart_points + points > MAX_DOCUMENT_CHART_POINTS):
            self._chart_error("document_limit", "chart series/point budget exceeded")
            return []
        # Count raw nodes even in unsupported groups and invalid/duplicate caches.
        self._chart_series += series
        self._chart_points += points
        elements, warnings = charts.parse_chart_xml(data, display_values=True)
        for warning in warnings:
            self.errors.append(f"{warning} ({label}, chart #{self._chart_count})")
        cells = sum(len(row) for item in elements if isinstance(item, Table) for row in item.rows)
        if (self._chart_cells + cells > MAX_DOCUMENT_CHART_CELLS
                or self._chart_document_cells + cells > MAX_DOCUMENT_CELLS
                or cells > self._cell_budget or cells > self._table_cells_remaining):
            self._chart_error("document_limit", "chart/document output cell budget exceeded")
            return []
        # charts.py bounds the temporary result to MAX_GRID_CELLS before we
        # admit it to the document. Every call constructs fresh mutable models.
        self._chart_cells += cells
        self._chart_document_cells += cells
        self._cell_budget -= cells
        self._table_cells_remaining -= cells
        return elements

    # ── content.hpf / BinData ──

    def _read_content_hpf(self, zf: zipfile.ZipFile):
        """content.hpf 에서 섹션 목록과 바이너리 항목 매핑을 한 번에 읽는다."""
        self._section_files = []
        names = zf.namelist()
        # 항목마다 이름 목록을 훑으면 매니페스트 항목 수 × 패키지 파트 수가 든다.
        name_set = set(names)
        seen_sections = set()
        unresolved = 0
        exact = False  # 표기를 정리하지 않고도 찾은 섹션이 있는가
        unreadable = False  # 어느 파트인지 알아내지 못한 섹션 참조가 있는가

        # 현재 규칙으로는 못 찾고 표기를 정리해서 찾은 그림. 현재 규칙이 정한 매핑은 바꾸지 않는다.
        late_binaries = {}

        def add_section(name):
            if name not in seen_sections:
                seen_sections.add(name)
                self._section_files.append(name)

        for hpf in ('Contents/content.hpf', 'content.hpf'):
            if hpf not in name_set:
                continue
            data = self._read_meta(zf, hpf)
            if data is None:
                break
            try:
                root = _parse_xml_tolerant(data)
            except Exception as e:
                self.errors.append(f"content.hpf 파싱 실패: {e}")
                break

            for item in root.iter():
                href = item.get('href', '')
                if not href:
                    continue
                full_path = href if href.startswith('Contents/') else f"Contents/{href}"

                item_id = item.get('id', '')
                if item_id and href.startswith('BinData/'):
                    if href in name_set:
                        self._bin_path_by_id[item_id] = href
                    elif full_path in name_set:
                        self._bin_path_by_id[item_id] = full_path
                if item_id and 'BinData' in href and item_id not in self._bin_path_by_id:
                    bin_path = self._manifest_binary(hpf, href)
                    if bin_path:
                        late_binaries[item_id] = bin_path

                lower = href.lower()
                if 'section' in lower and lower.endswith('.xml'):
                    if href.endswith('.xml') and full_path in name_set:
                        exact = True
                        add_section(full_path)
                        continue
                    section = self._manifest_section(hpf, href)
                    if section is None:
                        unresolved += 1
                        unreadable = True
                    elif _is_body_section(section):
                        add_section(section)
                    elif section.startswith('Contents/'):
                        unreadable = True  # 본문인지 이름만으로는 알 수 없다
                elif '.xml' in lower and 'section' in unquote(lower):
                    unreadable = True
            break

        for item_id, bin_path in late_binaries.items():
            self._bin_path_by_id.setdefault(item_id, bin_path)

        if unresolved:
            self.errors.append(
                f"WARN: HWPX content.hpf 의 섹션 참조 {unresolved}개를 패키지에서 찾지 못함")

        # 폴백: content.hpf 가 없거나 섹션을 못 찾은 경우 직접 탐색
        if not self._section_files:
            for name in sorted(self._scan_sections(zf)):
                add_section(name)
        elif unreadable and not exact:
            self._fill_missing_sections(zf)

        # 섹션을 하나도 읽기 전에 문서를 거부한다(엔트리 수·해제 총량 상한과 같은 처리).
        # 서로 다른 섹션 파트는 패키지 엔트리 수(MAX_ARCHIVE_ENTRIES)를 넘지 못한다.
        if len(self._section_files) > MAX_SECTION_COUNT:
            raise ValueError(
                "HWPX section count exceeds limit: "
                f"{len(self._section_files)} > {MAX_SECTION_COUNT}"
            )

    def _may_be_section(self, name, data):
        """끝까지 읽어 CRC 를 확인한 후보가 본문일 수 있는가."""
        root = etree.root_name(data)
        if root is not None:
            return root == 'sec'
        # 압축하기 전에 깨진 본문은 CRC 가 맞고 sec 태그도 없을 수 있다. 본문이 아니라는 증거가 없으면 읽어서 오류를 남긴다.
        if data and not data.startswith(_APPLE_DOUBLE):
            return True
        self._skipped_candidates.append(name)
        return False

    def _scan_sections(self, zf, known=()):
        """이름에 section 이 든 XML 가운데 본문 섹션의 ZIP 항목 이름을 고른다. 파일 이름이 known 에 있으면 뺀다.

        표준 이름(Contents/section<번호>.xml)은 그대로 고르고, 나머지는 내용을 본다. 상한을 넘거나 손상되어
        내용을 믿을 수 없는 후보도 고른다. 본문을 읽을 때 오류가 남는다.
        """
        found = []
        for name, actual in self._part_name_map.items():
            if (not actual.endswith('.xml') or 'section' not in actual.lower()
                    or name.startswith(('BinData/', 'Chart/')) or posixpath.basename(name).lower() in known):
                continue
            if not re.fullmatch(r'Contents/section[0-9]+\.xml', name):
                # 암호화된 파트를 여기서 풀면 AES 작업량 상한을 두 번 쓰고, zipfile 은 bzip2·LZMA 를 출력 상한
                # 없이 푼다. 둘은 섹션 수 상한을 센 뒤 본문을 읽을 때 확인한다.
                if (actual in self._encrypted_parts
                        or zf.getinfo(actual).compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    self._unproven_sections.add(actual)
                else:
                    try:
                        data = self._read_zip_part(zf, actual, MAX_SECTION_XML_SIZE)
                    except Exception:  # 상한 초과·CRC 손상 등. 본문을 읽을 때 같은 오류가 남는다.
                        pass
                    else:
                        if not self._may_be_section(actual, data):
                            continue
            found.append(actual)
        return found

    def _fill_missing_sections(self, zf):
        """정리한 표기로 일부만 찾았을 때, 이름 탐색이면 읽었을 본문 섹션을 채운다."""
        found = {posixpath.basename(_normalize_part_name(name)).lower() for name in self._section_files}
        missing = self._scan_sections(zf, found)
        if missing:
            # 빠진 섹션의 자리는 매니페스트로 알 수 없어 번호 순서(짧은 이름 먼저)로 놓는다.
            self._section_files = sorted(self._section_files + missing, key=lambda name: (len(name), name))

    def _manifest_section(self, manifest: str, href: str):
        """표기를 정리한 섹션 href 가 가리키는 ZIP 항목 이름. 패키지에서 찾지 못하면 None."""
        # 고르는 순서는 정리하지 않은 표기와 같게 Contents/ 아래가 먼저이고,
        # 그 다음이 적힌 그대로(루트 기준), 매니페스트 폴더 기준이다.
        root_name, local_name = _manifest_href_names(manifest, href)
        candidates = []
        if root_name is not None:
            if not root_name.startswith('Contents/'):
                candidates.append('Contents/' + root_name)
            candidates.append(root_name)
        if local_name is not None:
            candidates.append(local_name)
        for candidate in candidates:
            actual = self._part_name_map.get(candidate)
            if actual is not None and not actual.endswith('/'):
                return actual
        return None

    def _manifest_binary(self, manifest: str, href: str):
        """표기를 정리한 그림 href 가 가리키는 ZIP 항목 이름. 패키지에서 찾지 못하면 None."""
        # 정리한 이름이 루트의 BinData/ 아래일 때만 그림으로 본다(읽는 쪽도 그 폴더만 연다).
        for candidate in _manifest_href_names(manifest, href):
            if candidate is None or not candidate.startswith('BinData/'):
                continue
            actual = self._part_name_map.get(candidate)
            if actual is not None and actual.startswith('BinData/') and not actual.endswith('/'):
                return actual
        return None

    def _read_meta(self, zf: zipfile.ZipFile, name: str):
        """메타 XML(content.hpf / header.xml)도 zip bomb 가드를 통과시킨다."""
        try:
            info = zf.getinfo(name)
        except KeyError:
            return None
        if info.file_size > MAX_META_FILE_SIZE + (
                16 if name in self._encrypted_parts else 0):
            self.errors.append(
                f"ERR: {name} size exceeds limit: {info.file_size} > {MAX_META_FILE_SIZE}"
            )
            return None
        if _compression_ratio_exceeded(info.file_size, info.compress_size):
            self.errors.append(f"{name} 압축률 초과")
            return None
        try:
            return self._read_zip_part(zf, name, MAX_META_FILE_SIZE)
        except HWPXCryptoError:
            raise
        except Exception as e:
            self.errors.append(f"{name} 읽기 실패: {e}")
            return None

    def _collect_bin_data(self, zf: zipfile.ZipFile):
        """BinData 폴더의 파일 목록을 stem 기준으로 색인 (content.hpf 매핑의 폴백)"""
        for name in zf.namelist():
            if not name.startswith('BinData/'):
                continue
            basename = os.path.basename(name)
            if not basename:
                continue
            stem = os.path.splitext(basename)[0]
            # 정확 일치를 우선하기 위해 먼저 들어온 항목을 유지한다
            self._bin_path_by_stem.setdefault(stem, name)
            self._bin_path_by_stem.setdefault(basename, name)

    def _resolve_bin_path(self, bin_id: str) -> str:
        """binaryItemIDRef → zip 내 전체 경로. 부분 문자열 매칭을 쓰지 않는다."""
        if not bin_id:
            return ""
        path = self._bin_path_by_id.get(bin_id)
        if path:
            return path
        return self._bin_path_by_stem.get(bin_id, "")

    # ── header.xml ──

    def _parse_header_xml(self, zf: zipfile.ZipFile):
        """Contents/header.xml에서 글자모양/문단모양/스타일/글꼴 파싱"""
        self._char_shapes = []
        self._char_shapes_by_id = {}

        names = zf.namelist()
        for candidate in ('Contents/header.xml', 'header.xml'):
            if candidate not in names:
                continue
            data = self._read_meta(zf, candidate)
            if data is None:
                break
            # 서식은 부가 정보다. 여기서 무슨 일이 나든 본문 파싱을 막아서는 안 된다.
            try:
                root = _parse_xml_tolerant(data)
                self._revisions.read_header(root)
                for elem in _HEADER_ENTRIES.matching(root):
                    tag = LOCAL_TAGS[elem.tag]
                    if tag == 'charPr' and elem.get('id') is not None:
                        self._collect_char_pr(elem)
                    elif tag == 'paraPr' and elem.get('id') is not None:
                        self._collect_para_pr(elem)
                    elif tag == 'style' and elem.get('id') is not None:
                        self._collect_style(elem)
                    elif tag == 'font':
                        # OWPML 은 <hh:font face="굴림체" type="TTF"/> 로 face 속성을 쓴다.
                        name = elem.get('face') or elem.get('name') or ''
                        if name:
                            face = FaceName()
                            face.name = name
                            self._face_names.append(face)
            except Exception as e:
                self.errors.append(f"header.xml 파싱 실패: {e}")
            break

    def _collect_char_pr(self, elem):
        """<hh:charPr> → 본문 조회용 dict + Document.char_shapes 용 CharShape"""
        cs = {
            'bold': False,
            'italic': False,
            'underline': False,
            'strikeout': False,
            'superscript': False,
            'subscript': False,
            'size_pt': 10.0,
        }
        height = elem.get('height')
        if height:
            try:
                size = int(height) / 100.0
            except (ValueError, TypeError, OverflowError):
                size = 0.0
            if 0.0 < size <= MAX_FONT_SIZE_PT:
                cs['size_pt'] = size

        for child in elem:
            ctag = LOCAL_TAGS[child.tag]
            if ctag == 'bold':
                cs['bold'] = True
            elif ctag == 'italic':
                cs['italic'] = True
            elif ctag == 'supscript':
                # OWPML 은 위 첨자를 <hh:supscript/> 로 적는다(HWP 글자 모양 속성 비트 15 와 같은 뜻).
                cs['superscript'] = True
            elif ctag == 'subscript':
                cs['subscript'] = True
            elif ctag == 'underline':
                cs['underline'] = child.get('type', 'NONE') != 'NONE'
            elif ctag == 'strikeout':
                # 한컴오피스는 3D 계열 모양의 취소선을 그리지 않는다(화면 실측). HWP 모양 15 가 3D 로 저장된다.
                cs['strikeout'] = child.get('shape', 'NONE') not in _INVISIBLE_STRIKEOUT_SHAPES

        self._char_shapes.append(cs)
        char_pr_id = _int_attr(elem, 'id', -1)
        if char_pr_id >= 0:
            self._char_shapes_by_id[char_pr_id] = cs

        entry = CharShape()
        entry.base_size = int(round(cs['size_pt'] * 100))  # size_pt 는 읽기 전용 프로퍼티
        entry.bold = cs['bold']
        entry.italic = cs['italic']
        entry.underline_type = 1 if cs['underline'] else 0
        entry.strikeout = 1 if cs['strikeout'] else 0
        entry.superscript = cs['superscript']
        entry.subscript = cs['subscript']
        self._char_shape_entries.append(entry)

    def _collect_para_pr(self, elem):
        """<hh:paraPr> → 개요 정보 + Document.para_shapes 용 ParaShape"""
        para_pr_id = _int_attr(elem, 'id', -1)
        heading = _find_child(elem, 'heading')
        info = {'heading_type': 'NONE', 'heading_level': 0}
        if heading is not None:
            info['heading_type'] = (heading.get('type') or 'NONE').upper()
            info['heading_level'] = _int_attr(heading, 'level', 0)
        if para_pr_id >= 0:
            self._para_prs[para_pr_id] = info

        shape = ParaShape()
        align = _find_child(elem, 'align')
        if align is not None:
            shape.align = _ALIGN_MAP.get((align.get('horizontal') or '').upper(), 0)
        margin = _find_child(elem, 'margin')
        if margin is not None:
            left = _find_child(margin, 'left')
            right = _find_child(margin, 'right')
            intent = _find_child(margin, 'intent')
            if left is not None:
                shape.left_margin = _int_attr(left, 'value', 0)
            if right is not None:
                shape.right_margin = _int_attr(right, 'value', 0)
            if intent is not None:
                shape.indent = _int_attr(intent, 'value', 0)
        spacing = _find_child(elem, 'lineSpacing')
        if spacing is not None:
            shape.line_spacing = _int_attr(spacing, 'value', 0)
        if info['heading_type'] == 'OUTLINE':
            shape.heading_type = 1
        self._para_shapes.append(shape)

    def _collect_style(self, elem):
        """<hh:style> → 이름 기반 개요 판별용 맵 + Document.styles 용 StyleEntry"""
        style_id = _int_attr(elem, 'id', -1)
        name = elem.get('name', '') or ''
        eng_name = elem.get('engName', '') or ''
        para_pr_id = _int_attr(elem, 'paraPrIDRef', -1)
        char_pr_id = _int_attr(elem, 'charPrIDRef', -1)
        if style_id >= 0:
            self._styles[style_id] = {
                'name': name,
                'eng_name': eng_name,
                'para_pr_id': para_pr_id,
            }
        self._style_entries.append(StyleEntry(
            name=name,
            type=_STYLE_TYPE_MAP.get((elem.get('type') or '').upper(), 0),
            char_shape_id=char_pr_id,
            para_shape_id=para_pr_id,
        ))

    # ── 섹션 ──

    def _parse_section_xml(self, xml_data: bytes, *, part_name: str = "section") -> Section:
        """섹션 XML → Section 모델"""
        if xml_data.count(b"<") > MAX_XML_ELEMENTS:
            raise ValueError("HWPX section XML element limit exceeded")
        etree.check_prolog(xml_data)
        section = Section()
        root = _parse_xml_tolerant(xml_data, sanitize=False)
        self._section_root = root
        self._section_parents = None
        self._section_cell_nodes = None
        # The revision module deliberately projects text only. Present charts
        # as opaque objects during that pass so ranges crossing a chart retain
        # the established "object / unresolved content preserved" diagnostic.
        chart_nodes = list(root.iter('{%s}chart' % NS['hp']))
        for node in chart_nodes:
            node.tag = '{%s}ole' % NS['hp']
        try:
            self._revisions.project_section(root, part_name)
        finally:
            for node in chart_nodes:
                if node.tag == '{%s}ole' % NS['hp']:
                    node.tag = '{%s}chart' % NS['hp']
        self._chart_seen.clear()

        self._limit_body_nodes(root)

        # ★ 최상위 <p>만 처리 (직접 자식)
        #   표 셀 안의 <p>는 _parse_table_cell에서 재귀 처리되므로
        #   root.iter()를 쓰면 중복됨
        for child in _selected_children(root):
            tag = LOCAL_TAGS[child.tag]
            if tag == 'p':
                elements = self._parse_paragraph_elem(child)
                section.elements.extend(elements)
            elif tag == 'memogroup':
                # 메모(주석)는 섹션 루트의 <hp:memogroup>/<hp:memo> 로 온다
                # (실측 leap-source.hwpx). DOCX 주석과 같은 comment 규약.
                section.elements.extend(self._parse_memogroup(child))

        # Selected charts in unknown containers must be visible as unsupported;
        # unselected alternatives and revision-deleted nodes are not omissions.
        if self._section_has_charts:
            for child in _selected_descendants(root):
                if LOCAL_TAGS[child.tag] == 'chart' and child not in self._chart_seen:
                    self._chart_error("unsupported_placement", part_name + ": chart in an unsupported container")
        self._chart_seen.clear()
        if self._body_budget_exceeded and self._body_tail_run is None:
            self._body_tail_run = TextRun()
            section.elements.append(Paragraph(runs=[self._body_tail_run]))
        return section

    def _limit_body_nodes(self, root):
        """모델 생성 전에 문서 순서대로 문단·각주와 분할 경계를 예약한다.

        빈 문단도 예약한다. 각주는 정의와 참조 문단에 두 자리를 쓴다.
        나머지 블록은 뒤쪽 문단이 분리될 수 있어 한 자리를 더 예약한다.
        초과 이후에는 XML을 한 번만 훑어 표시 텍스트를 문서 꼬리에 모은다.
        """
        seen = set()

        def body_cost(tag):
            name = split_tag(tag)
            if name in ('chart', 'equation'):
                seen.add(name)
            return 1 if name in _BODY_BLOCK_TAGS else 2 if name in _NOTE_TAGS else 0

        costs = TagCache(body_cost)
        # 합계가 예산 안이면 노드마다 파이썬 코드를 돌리지 않는다. switch 가 없으면 고를 분기도 없다.
        nodes = (islice(root.iter(), 1, None) if next(root.iter(_SWITCH_TAG), None) is None
                 else _selected_descendants(root))
        total = sum(costs.values_of(nodes))
        self._section_has_charts = 'chart' in seen
        self._section_has_equations = 'equation' in seen
        if not self._body_budget_exceeded and total <= self._body_nodes_remaining:
            self._body_nodes_remaining -= total
            return

        removed = {}
        for node in _selected_descendants(root):
            cost = costs[node.tag]
            if not self._body_budget_exceeded and cost > self._body_nodes_remaining:
                self._body_budget_exceeded = True
                self.errors.append(
                    'WARN: HWPX paragraph/note budget exceeded; remaining text is '
                    'preserved in one paragraph without formatting or hyperlinks'
                )
            if self._body_budget_exceeded:
                self._append_plain_body(node)
                # 본문을 수집한 뒤 원래 문서 안에서 비우고 빈 노드만 분리한다.
                parent = self._xml_parents().get(node)
                node.clear()
                if parent is not None:
                    removed.setdefault(parent, set()).add(node)
            else:
                self._body_nodes_remaining -= cost
        # Clearing the yielded node is safe: traversal only descends after
        # resuming. Defer removal from its parent until all siblings are read.
        for parent, discarded in removed.items():
            parent[:] = [child for child in parent if child not in discarded]

    def _append_plain_body(self, root):
        """선택된 분기의 표시 텍스트만 보존한다. 양식 비밀번호 정책도 재사용한다."""
        stack = [iter((root,))]
        while stack:
            node = next(stack[-1], None)
            if node is None:
                stack.pop()
                continue
            tag = LOCAL_TAGS[node.tag]
            if tag == 't':
                self._body_tail.write(_text_of_t(node))
            elif tag in FORM_TAGS:
                run = self._parse_form_run(node)
                if run is not None:
                    self._body_tail.write(run.text)
            elif tag == 'compose':
                self._body_tail.write(node.get('composeText', '') or '')
            elif tag == 'dutmal':
                self._body_tail.write(_dutmal_text(node))
            elif tag in ('tab', 'lineBreak'):
                self._body_tail.write('\t' if tag == 'tab' else '\n')
            elif tag == 'equation':
                self._body_tail.write(_parse_equation_elem(node).script)
            elif tag == 'ctrl' and _bookmark_marker(node):
                self._body_tail.write(_bookmark_marker(node))
            elif len(node):
                stack.append(iter(_selected_children(node)))

    def _parse_memogroup(self, memogroup_elem) -> list:
        """<hp:memogroup> → Footnote(type='comment') 목록"""
        comments = []
        for memo in memogroup_elem:
            if LOCAL_TAGS[memo.tag] != 'memo':
                continue
            paragraphs = []
            for para_list in memo:
                if LOCAL_TAGS[para_list.tag] != 'paraList':
                    continue
                for p_elem in para_list:
                    if LOCAL_TAGS[p_elem.tag] == 'p':
                        paragraphs.extend(self._parse_paragraph_elem(p_elem))
            if paragraphs:
                comments.append(Footnote(type='comment', paragraphs=paragraphs))
        return comments

    @staticmethod
    def _detect_heading_level_by_font(runs) -> int:
        """Font size 기반 제목 레벨 감지 (개요 정보가 없을 때의 폴백)"""
        if len(''.join(run.text for run in runs).strip()) > MAX_FONT_HEADING_LENGTH:
            return 0
        size = first_visible_font_size(runs)
        if size >= 20:
            return 1
        if size >= 16:
            return 2
        if size >= 13:
            return 3
        return 0

    def _xml_parents(self):
        if self._section_parents is None:
            self._section_parents = (etree.parent_map(self._section_root)
                                     if self._section_root is not None else {})
        return self._section_parents

    def _cell_nodes(self):
        """표 셀(hp:tc) 안에 있는 모든 노드. 문단마다 조상을 거슬러 오르지 않게 섹션당 한 번 모은다."""
        if self._section_cell_nodes is None:
            self._section_cell_nodes = nodes = set()
            if self._section_root is not None:
                for cell in self._section_root.iter(_CELL_TAG):
                    if cell not in nodes:  # 중첩 셀은 바깥 셀이 이미 담았다.
                        nodes.update(islice(cell.iter(), 1, None))
        return self._section_cell_nodes

    def _heading_level_for(self, p_elem, runs, para=None) -> int:
        """직접 개요 → 스타일 이름/기본 개요 → 폰트 크기로 제목 수준을 정한다."""
        direct_id = _int_attr(p_elem, 'paraPrIDRef', -1)
        direct = self._para_prs.get(direct_id)
        if direct and direct['heading_type'] == 'OUTLINE':
            # 직접 지정은 스타일보다 우선한다. 깊은 개요는 글꼴 크기와
            # 관계없이 본문 열거 항목으로 유지한다(HWP와 같은 규칙).
            return self._outline_level(direct_id)

        style_id = _int_attr(p_elem, 'styleIDRef', -1)
        style = self._styles.get(style_id)

        if style:
            # (a) 스타일 이름이 "개요 N" / "Outline N" / "Heading N"
            level = style.get('level')
            if level is None:
                # 영문 이름은 쓰지 않는다: 이름만 바꾼 기본 스타일(예: 한글 '통계표 데이터' + 영문 'Outline 2')을
                # 제목으로 올리고, HWP 리더도 영문 이름을 읽지 않는다.
                level = style['level'] = (0 if is_nonheading_style_name(style['name'])
                                          else _heading_level_from_style_name(style['name']))
            if level:
                return level if level <= MAX_OUTLINE_HEADING_LEVEL else 0

            # (b) 유효한 직접 문단 모양이 없을 때만 스타일의 기본 개요를 쓴다.
            inherited = self._para_prs.get(style['para_pr_id']) if not direct else None
            if inherited and inherited['heading_type'] == 'OUTLINE':
                return self._outline_level(style['para_pr_id'])

        # (c) 셀 안의 문단/중첩 개체는 글꼴 크기만으로 제목이 되지 않는다.
        if p_elem in self._cell_nodes():
            return 0
        if para is not None:
            if len(self._font_heading_paragraphs) < MAX_FONT_HEADING_PARAGRAPHS:
                self._font_heading_paragraphs.append(para)
            elif len(self._font_heading_paragraphs) == MAX_FONT_HEADING_PARAGRAPHS:
                self.errors.append('WARN: HWPX 글꼴 제목 문단 한도 초과')
                self._font_heading_paragraphs.append(None)
        return self._detect_heading_level_by_font(runs)

    def _outline_level(self, para_pr_id: int) -> int:
        info = self._para_prs.get(para_pr_id)
        if not info or info['heading_type'] != 'OUTLINE':
            return 0
        level = info['heading_level'] + 1  # OWPML level 은 0-based
        return level if level <= MAX_OUTLINE_HEADING_LEVEL else 0

    def _make_paragraph(self, runs, p_elem) -> Paragraph:
        para = Paragraph(runs=runs)
        para.style_id = _int_attr(p_elem, 'styleIDRef', -1)
        para.para_shape_id = _int_attr(p_elem, 'paraPrIDRef', -1)
        para.heading_level = self._heading_level_for(p_elem, runs, para)
        return para

    def _visible_run_text(self, part):
        tag = LOCAL_TAGS[part.tag]
        if tag == 't':
            return _text_of_t(part)
        if tag == 'compose':
            return part.get('composeText', '') or ''
        if tag == 'dutmal':
            return _dutmal_text(part)
        if tag in FORM_TAGS:
            form = self._parse_form_run(part)
            return form.text if form is not None else ''
        if tag == 'ctrl':
            return ''.join(self._visible_run_text(child) for child in _selected_children(part)
                           if LOCAL_TAGS[child.tag] in FORM_TAGS)
        return ''

    def _parse_paragraph_elem(self, p_elem) -> list:
        """<p> 요소 → Paragraph/Table/등"""
        elements = []
        # Only text in this paragraph's own runs counts; nested cell/note text
        # must not turn an equation-only host paragraph into inline math.
        has_other_text = self._section_has_equations and any(
            self._visible_run_text(part).strip()
            for child in _selected_children(p_elem) if LOCAL_TAGS[child.tag] == 'run'
            for part in _selected_children(child)
        )

        # 하이퍼링크 상태는 문단 안에서만 유효하다. 중첩 호출(표 셀, 도형)을 위해 저장/복원.
        saved_links = self._link_stack
        saved_overflow = self._field_overflow
        self._link_stack = []
        self._field_overflow = 0
        try:
            runs = []
            plain_parts = []
            deferred = []
            direct_equation_ids = set()

            def flush_plain():
                if plain_parts:
                    if len(plain_parts) > 1:
                        self._text_run_limit()
                    runs.append(TextRun(text=''.join(plain_parts)))
                    plain_parts.clear()

            def flush_flow():
                nonlocal runs
                flush_plain()
                if runs:
                    if direct_equation_ids:
                        next_text = [None] * len(runs)
                        source = None
                        for index in range(len(runs) - 1, -1, -1):
                            next_text[index] = source
                            run = runs[index]
                            if run.equation is None and run.text.strip() and not run.note_ref:
                                source = run
                        previous = None
                        for index, run in enumerate(runs):
                            if id(run) in direct_equation_ids:
                                source = previous or next_text[index]
                                if source is not None:
                                    for field in ('bold', 'italic', 'underline', 'strikeout',
                                                  'superscript', 'subscript', 'font_size_pt'):
                                        setattr(run, field, getattr(source, field))
                            elif run.equation is None and run.text.strip() and not run.note_ref:
                                previous = run
                    para = self._make_paragraph(runs, p_elem)
                    if para.text.strip():
                        elements.append(para)
                        # 중첩 글상자 문단에서 이미 텍스트 뒤에 배치한 그림은
                        # 바깥 문단의 대기 목록에 다시 넣지 않는다.
                        self._placed_pictures.update((id(item), item) for item in deferred)
                    runs = []
                    direct_equation_ids.clear()
                elements.extend(deferred)
                deferred.clear()

            for child in _selected_children(p_elem):
                tag = LOCAL_TAGS[child.tag]

                if tag == 'run':
                    # run 안에 tbl/pic이 있을 수 있음 (실제 HWPX 구조)
                    inline_elems = self._parse_run_with_objects(child, has_other_text)
                    for item in inline_elems:
                        if isinstance(item, str):
                            plain_parts.append(item)
                            continue
                        flush_plain()
                        if isinstance(item, TextRun):
                            runs.append(item)
                        elif isinstance(item, Image):
                            if id(item) in self._placed_pictures:
                                flush_flow()
                                elements.append(item)
                            else:
                                deferred.append(item)
                        elif isinstance(item, Footnote) and item.type in ('footnote', 'endnote'):
                            if id(item) in self._placed_pictures:
                                flush_flow()
                                elements.append(item)
                            else:
                                deferred.append(item)
                        elif isinstance(item, Table) and item._floats and any(
                                run.text.strip() for run in runs):
                            # 떠 있는 표(treatAsChar=0) 이 *의미 있는* 글자 앞에
                            # 있으면 문단을 자르지 않는다. 정답: 같은 이름의 HWP 는
                            # 표 앞뒤 글자를 한 문단으로 내고 표를 뒤에 둔다(공개
                            # SQUARE 2건 — 시장구조조사형 수학 문제지, 그리고
                            # text_footnote HWP 짝 — 표 뒤 탭 문자까지 한 문단으로
                            # 합친다). 표는 문단 끝에 대기 목록으로 나가 앞뒤 글자와
                            # 한 문단으로 합쳐진다.
                            #
                            # 표 앞에 공백 런만 있거나 아무 글자도 없으면 그 공백은
                            # 패딩일 뿐이다. HWP 는 이런 표를 문단 앞에 낸다
                            # (position==0 → movable 와 같은 관측). 정답: 보도자료
                            # 156781661 PDF 는 떠 있는 표 *아래*에 뒤 글자를 낸다.
                            # 그 경우는 기존 동작(flush_flow·append)이 이미 맞으므로
                            # defer 하지 않는다 — 선행 표가 뒤집히던 회귀도 막는다.
                            deferred.append(item)
                        else:
                            # 표·수식·도형은 기존 문단 경계를 유지한다.
                            flush_flow()
                            elements.append(item)
                elif tag == 'ctrl':
                    ctrl_elem = self._parse_ctrl(child)
                    if ctrl_elem:
                        if isinstance(ctrl_elem, TextRun):
                            if self._reserve_text_run(self._run_has_formatting(ctrl_elem)):
                                flush_plain()
                                runs.append(ctrl_elem)
                            else:
                                plain_parts.append(ctrl_elem.text)
                            continue
                        if (isinstance(ctrl_elem, Equation) and has_other_text
                                and ctrl_elem._treat_as_char):
                            flush_plain()
                            # 앞 런 하나만 본다(상수 시간). 앞뒤 글자 서식은 flush_flow 가 다시 맞춘다.
                            source = runs[-1] if runs else TextRun()
                            equation_run = TextRun(
                                text=ctrl_elem.latex, equation=ctrl_elem,
                                bold=source.bold, italic=source.italic,
                                underline=source.underline, strikeout=source.strikeout,
                                font_size_pt=source.font_size_pt)
                            runs.append(equation_run)
                            direct_equation_ids.add(id(equation_run))
                            continue
                        flush_plain()
                        if isinstance(ctrl_elem, Image):
                            deferred.append(ctrl_elem)
                            continue
                        flush_flow()
                        if isinstance(ctrl_elem, list):
                            elements.extend(ctrl_elem)
                        else:
                            elements.append(ctrl_elem)

            # 남은 텍스트
            flush_flow()
        finally:
            self._link_stack = saved_links
            self._field_overflow = saved_overflow

        return elements

    # ── run ──

    def _reserve_text_run(self, loses_formatting=True) -> bool:
        """모든 섹션과 중첩 본문이 같은 서식 런 예산을 소비한다."""
        if self._text_runs_remaining > 0:
            self._text_runs_remaining -= 1
            return True
        if loses_formatting:
            self._text_run_limit()
        return False

    def _text_run_limit(self):
        if not self._text_run_budget_warned:
            self.errors.append(
                "WARN: HWPX text run budget exceeded; remaining text is preserved "
                "without formatting or hyperlinks"
            )
            self._text_run_budget_warned = True

    @staticmethod
    def _run_has_formatting(run):
        return (run.bold or run.italic or run.underline or run.strikeout
                or run.superscript or run.subscript or run.link
                or run.font_size_pt != 10.0)

    def _budgeted_text(self, text, **properties):
        # 문자열은 문단 수집기가 합친 뒤 한 번만 TextRun으로 만든다.
        # 초과 런마다 TextRun을 만들거나 문자열을 += 하면 메모리/시간이 증폭된다.
        if self._reserve_text_run(loses_formatting=False):
            return TextRun(text=text, **properties)
        if any(value != (10.0 if key == 'font_size_pt' else '' if key == 'link' else False)
               for key, value in properties.items()):
            self._text_run_limit()
        return text

    def _budgeted_existing_run(self, run):
        if self._reserve_text_run(self._run_has_formatting(run)):
            return run
        return run.text

    def _current_link(self) -> str:
        # 비어있지 않은 URL 만 스택에 담으므로 O(1) 이다.
        # 전체를 역순 순회하면 짝이 안 맞는 fieldBegin 이 쌓일 때 O(n^2) 가 된다.
        return self._link_stack[-1] if self._link_stack else ""

    def _push_field(self, url: str):
        if len(self._link_stack) >= MAX_FIELD_DEPTH:
            # 짝이 안 맞는 fieldBegin 이 무한히 쌓이지 못하게 한다.
            self._field_overflow += 1
            return
        # 링크가 아닌 필드(CLICK_HERE, FORMULA)도 짝을 맞춰야 하므로 현재 링크를 이어 담는다.
        self._link_stack.append(url or self._current_link())

    def _pop_field(self):
        if self._field_overflow > 0:
            self._field_overflow -= 1
            return
        if self._link_stack:
            self._link_stack.pop()

    def _parse_run_with_objects(self, run_elem, has_other_text=False) -> list:
        """<run> 내부의 텍스트 + 인라인 개체(표, 이미지, 도형) 파싱"""
        results = []
        text_parts = []
        font_size_pt = 10.0
        bold = False
        italic = False
        underline = False
        strikeout = False
        superscript = False
        subscript = False

        # CharShape lookup from charPrIDRef
        cs = self._char_shapes_by_id.get(_int_attr(run_elem, 'charPrIDRef', -1))
        if cs is not None:
            bold = cs['bold']
            italic = cs['italic']
            font_size_pt = cs['size_pt']
            underline = cs['underline']
            strikeout = cs['strikeout']
            superscript = cs.get('superscript', False)
            subscript = cs.get('subscript', False)

        def append_text(text):
            # 비어 있는 조각은 예약 여부를 검사할 때 다시 순회하지 않는다.
            if text:
                text_parts.append(text)

        def flush(reserved=False):
            """누적 텍스트를 TextRun 으로 확정한다. 링크 경계에서도 호출된다."""
            if not text_parts:
                return
            text = ''.join(text_parts)
            del text_parts[:]
            if text:
                make_run = TextRun if reserved else self._budgeted_text
                results.append(make_run(
                    text=text,
                    bold=bold, italic=italic,
                    font_size_pt=font_size_pt,
                    underline=underline, strikeout=strikeout,
                    superscript=superscript, subscript=subscript,
                    link=self._current_link(),
                ))

        def parse_after_prefix(parse_nested):
            # 앞 본문의 예산만 먼저 예약한다. 문자열 확정은 실제 개체가
            # 생긴 경우에만 한다. 빈 개체 반복에서 누적 본문 복사/합침을
            # 되풀이하면 런 예산 이내에서도 제곱 시간이 걸린다.
            remaining = self._text_runs_remaining
            warned = self._text_run_budget_warned
            reserved = bool(text_parts) and remaining > 0
            if reserved:
                self._text_runs_remaining -= 1
            nested = parse_nested()
            if nested:
                flush(reserved=reserved)
            else:
                self._text_runs_remaining = remaining
                if not warned and self._text_run_budget_warned:
                    self.errors[:] = [e for e in self.errors if 'HWPX text run budget' not in e]
                    self._text_run_budget_warned = False
            return nested

        for child in _selected_children(run_elem):
            tag = LOCAL_TAGS[child.tag]

            if tag in ('charPrIDRef', 'charPr'):
                # charPr 속성은 별도 처리하지 않고 charPrIDRef 기반
                pass
            elif tag == 't':
                append_text(_text_of_t(child))
            elif tag == 'tab':
                append_text('\t')
            elif tag == 'lineBreak':
                append_text('\n')
            elif tag == 'tbl':
                flush()
                results.append(self._parse_table_elem(child))
            elif tag == 'pic':
                flush()
                results.append(self._parse_picture_elem(child))
            elif tag == 'equation':
                flush()
                equation = _parse_equation_elem(child)
                if has_other_text and _equation_treat_as_char(child):
                    results.append(TextRun(
                        text=equation.latex, equation=equation,
                        bold=bold, italic=italic, underline=underline,
                        strikeout=strikeout, font_size_pt=font_size_pt,
                        superscript=superscript, subscript=subscript))
                else:
                    results.append(equation)
            elif tag == 'chart':
                flush()
                results.extend(self._parse_chart_elem(child))
            elif tag == 'compose':
                # 글자 겹치기 — 표시 문자는 composeText 속성에 있다
                append_text(child.get('composeText', '') or '')
            elif tag == 'dutmal':
                append_text(_dutmal_text(child))
            elif tag in FORM_TAGS:
                flush()
                form = self._parse_form_run(child, TextRun(
                    bold=bold, italic=italic, underline=underline,
                    strikeout=strikeout, font_size_pt=font_size_pt,
                    link=self._current_link()))
                if form is not None:
                    results.append(self._budgeted_existing_run(form))
            elif tag in DRAWING_TAGS:
                # 도형(사각형/타원/그룹 등) 내부의 <drawText> 텍스트
                drawn = parse_after_prefix(lambda: self._parse_drawing_elem(child))
                if drawn:
                    results.extend(drawn)
            elif tag == 'ctrl':
                bookmark = _bookmark_marker(child)
                if bookmark:
                    # 문서 내 책갈피(앵커) — DOCX 규약과 같은 [bookmark: NAME] 마커.
                    flush()
                    results.append(self._budgeted_text(text=bookmark, font_size_pt=font_size_pt))
                    continue

                action = _field_action(child)
                if action is not None:
                    # 하이퍼링크 필드 경계 — 링크가 걸린 범위를 정확히 자른다
                    flush()
                    kind, url = action
                    if kind == 'begin':
                        self._push_field(url)
                    else:
                        self._pop_field()
                    continue

                ctrl_result = parse_after_prefix(lambda: self._parse_ctrl(child, TextRun(
                    bold=bold, italic=italic, underline=underline,
                    strikeout=strikeout, font_size_pt=font_size_pt,
                    link=self._current_link())))
                if ctrl_result is not None:
                    if isinstance(ctrl_result, TextRun):
                        # Forms remain inline, just like DOCX content controls.
                        results.append(self._budgeted_existing_run(ctrl_result))
                        continue
                    if isinstance(ctrl_result, Footnote) and \
                            ctrl_result.type in ('footnote', 'endnote'):
                        # 주석(comment)은 여기서 번호를 매기지 않는다 — 마커는
                        # 각주 카운터([^N])인데 정의 라벨은 comment-N 이라
                        # 서로 어긋난 채 정의가 문서 끝으로 밀려 사라진다.
                        # 각주/미주는 본문에 참조 마커를 남긴다. 마커 없는 정의만 남으면
                        # Markdown 렌더러가 각주를 통째로 버린다.
                        # 마커는 반드시 별도 런이어야 한다 — 앞 텍스트와 합쳐지면
                        # 그 텍스트 전체가 마커로 치환되어 사라진다.
                        self._note_seq += 1
                        ctrl_result.number = self._note_seq
                        results.append(TextRun(
                            text=f"[{self._note_seq}]",
                            note_ref=self._note_seq,
                            font_size_pt=font_size_pt,
                        ))
                    if isinstance(ctrl_result, list):
                        results.extend(ctrl_result)
                    else:
                        results.append(ctrl_result)

        flush()
        return results

    def _parse_form_run(self, elem, context=None):
        """Read the current displayed value, never command/name or the other list options."""
        if elem.tag not in {'{' + NS['hp'] + '}' + tag for tag in FORM_TAGS}:
            return None
        tag = LOCAL_TAGS[elem.tag]
        if tag in ('btn', 'checkBtn', 'radioBtn'):
            text = caption_display(elem.get('caption', ''))
            if tag in ('checkBtn', 'radioBtn'):
                marker = '[x]' if elem.get('value') == 'CHECKED' else '[ ]'
                text = marker + text
        elif tag == 'edit':
            if elem.get('passwordChar'):
                return None
            text_elem = elem.find('hp:text', namespaces=NS)
            text = ''.join(etree.itertext(text_elem)) if text_elem is not None else ''
        else:
            # 한컴오피스는 selectedValue·displayText 와 관계없이 첫 listItem 의 value 를 콤보 상자에
            # 표시한다(통제 표본 실측). HWP 의 ComboBoxSet Text 가 이 자리에 저장된다.
            first = elem.find('hp:listItem', namespaces=NS)
            text = first.get('value', '') if first is not None else ''
        if not text:
            return None
        context = context or TextRun(link=self._current_link())
        props = dict(bold=context.bold, italic=context.italic,
                     underline=context.underline, strikeout=context.strikeout,
                     font_size_pt=context.font_size_pt, link=context.link)
        form_pr = elem.find('hp:formCharPr', namespaces=NS)
        if form_pr is not None and form_pr.get('followContext') not in ('1', 'true'):
            shape = self._char_shapes_by_id.get(_int_attr(form_pr, 'charPrIDRef', -1))
            if shape is not None:
                props.update(bold=shape['bold'], italic=shape['italic'],
                             underline=shape['underline'], strikeout=shape['strikeout'],
                             font_size_pt=shape['size_pt'])
        return TextRun(text=text, **props)

    def _parse_ctrl(self, ctrl_elem, context=None):
        """<ctrl> 요소 → Table/Equation/Image 등"""
        for child in _selected_descendants(ctrl_elem):
            tag = LOCAL_TAGS[child.tag]

            if tag in FORM_TAGS:
                return self._parse_form_run(child, context)
            elif tag == 'tbl':
                return self._parse_table_elem(child)
            elif tag == 'equation':
                equation = _parse_equation_elem(child)
                equation._treat_as_char = _equation_treat_as_char(child)
                return equation
            elif tag == 'pic':
                return self._parse_picture_elem(child)
            elif tag == 'chart':
                return self._parse_chart_elem(child)
            elif tag == 'header':
                return self._parse_header_footer_elem(child, 'header')
            elif tag == 'footer':
                return self._parse_header_footer_elem(child, 'footer')
            elif tag == 'footNote':
                return self._parse_footnote_elem(child, 'footnote')
            elif tag == 'endNote':
                return self._parse_footnote_elem(child, 'endnote')
            elif tag == 'hiddenComment':
                # 숨은 설명 — HWP 바이너리 tcmt 대응 (실측 hwp2hwpx-from_18.hwpx).
                # DOCX 주석과 같은 Footnote(type='comment') 규약.
                return self._parse_footnote_elem(child, 'comment')

        return None

    # ── 도형 ──

    def _parse_drawing_elem(self, elem, depth: int = 0) -> list:
        """도형 컨테이너 내부의 텍스트/표/이미지를 문서 순서대로 뽑는다.

        <hp:container> 는 중첩되므로 재귀가 필요하다.
        run_elem.iter() 같은 통짜 순회를 쓰면 표 하위를 다시 훑어 텍스트가 중복된다.
        """
        results = []
        if depth > MAX_DRAWING_DEPTH:
            return results

        for child in _selected_children(elem):
            tag = LOCAL_TAGS[child.tag]
            if tag == 'drawText':
                for sub in child:
                    if LOCAL_TAGS[sub.tag] != 'subList':
                        continue
                    for p_elem in sub:
                        if LOCAL_TAGS[p_elem.tag] == 'p':
                            results.extend(self._parse_paragraph_elem(p_elem))
            elif tag == 'tbl':
                results.append(self._parse_table_elem(child))
            elif tag == 'pic':
                results.append(self._parse_picture_elem(child))
            elif tag == 'chart':
                results.extend(self._parse_chart_elem(child))
            elif tag in DRAWING_TAGS:
                results.extend(self._parse_drawing_elem(child, depth + 1))

        return results

    # ── 머리글/바닥글/각주 ──

    def _sublist_paragraphs(self, elem) -> list:
        """<...><subList><p>... 구조의 내용을 뽑는다.

        문단만 걸러내면 안 된다 — 실제로 표가 든 미주가 존재하고(실측),
        그런 표는 통째로 사라진다. Table/Image 도 그대로 담고 출력 계층이 처리한다.
        """
        blocks = []
        for child in elem:
            if LOCAL_TAGS[child.tag] != 'subList':
                continue
            for sub in child:
                if LOCAL_TAGS[sub.tag] != 'p':
                    continue
                blocks.extend(self._parse_paragraph_elem(sub))
        return blocks

    def _parse_header_footer_elem(self, elem, hf_type: str):
        """<header>/<footer> → HeaderFooter"""
        return HeaderFooter(type=hf_type, paragraphs=self._sublist_paragraphs(elem))

    def _parse_footnote_elem(self, elem, fn_type: str):
        """<footNote>/<endNote> → Footnote"""
        return Footnote(type=fn_type, paragraphs=self._sublist_paragraphs(elem))

    # ── 표 ──

    def _parse_table_elem(self, tbl_elem) -> Table:
        """<tbl> → Table.

        <hp:cellAddr> 의 colAddr/rowAddr 가 절대 좌표를 주므로 그것으로 격자를 복원한다.
        병합에 가려진 셀은 XML 에 아예 존재하지 않기 때문에, <tr> 안의 <tc> 순서로만
        배치하면 병합이 있는 행부터 열이 통째로 밀린다.
        """
        table = Table()
        table._floats = _table_floats(tbl_elem)

        row_cnt = _int_attr(tbl_elem, 'rowCnt', 0)
        col_cnt = _int_attr(tbl_elem, 'colCnt', 0)

        anchors = []      # (row, col, row_span, col_span, Cell)
        ordered = []      # 한 번 파싱한 행을 폴백에서도 그대로 사용
        has_coords = True

        for child in tbl_elem:
            tag = LOCAL_TAGS[child.tag]
            if tag == 'caption':
                table.caption = self._sublist_paragraphs(child)
                table.caption_side = (child.get('side') or 'TOP').upper()
                continue
            if tag != 'tr':
                continue

            row_cells = []
            for tc in child:
                if LOCAL_TAGS[tc.tag] != 'tc':
                    continue
                # 중첩 표/각주를 읽기 전에 예약해야 버려질 셀의 부작용이 없다.
                if not self._reserve_table_cell():
                    break
                cell = self._parse_table_cell(tc)
                row_cells.append(cell)

                addr = _find_child(tc, 'cellAddr')
                if addr is None:
                    has_coords = False
                    continue
                row = _int_attr(addr, 'rowAddr', -1)
                col = _int_attr(addr, 'colAddr', -1)
                if row < 0 or col < 0:
                    has_coords = False
                    continue
                anchors.append((row, col, cell.row_span, cell.col_span, cell))
            ordered.append(row_cells)
            if self._table_cell_budget_exhausted:
                break

        declared = row_cnt * col_cnt
        if has_coords and anchors and row_cnt > 0 and col_cnt > 0:
            if declared > MAX_TABLE_CELLS:
                # 선언된 격자가 너무 크다 — 실제 셀만으로 폴백한다
                self.errors.append(f"표 크기 초과: {row_cnt}x{col_cnt}")
                table.rows = ordered
                return table
            extra_cells = max(0, declared - len(anchors))
            if (declared > self._cell_budget
                    or (self._chart_cells and self._chart_document_cells + extra_cells > MAX_DOCUMENT_CELLS)):
                # 문서 전체 셀 예산 초과. 표를 여럿 두어 우회하는 메모리 폭탄을 막는다.
                self.errors.append(
                    f"문서 셀 예산 초과 — 표 {row_cnt}x{col_cnt} 를 좌표 배치하지 않음"
                )
                table.rows = ordered
                return table
            self._cell_budget -= declared
            self._chart_document_cells += extra_cells
            table.rows, dropped = _build_grid(anchors, row_cnt, col_cnt)
            if dropped:
                self.errors.append(
                    f"표 셀 {dropped}개가 격자({row_cnt}x{col_cnt}) 밖 좌표라 배치되지 못함"
                )
        else:
            table.rows = ordered

        return table

    def _reserve_table_cell(self) -> bool:
        if self._table_cell_budget_exhausted:
            return False
        if self._chart_cells and self._chart_document_cells >= MAX_DOCUMENT_CELLS:
            self._chart_error("document_limit", "chart/document output cell budget exceeded")
            self._table_cell_budget_exhausted = True
            return False
        if self._table_cells_remaining <= 0:
            error = (
                "ERR: HWPX table cell limit exceeded: "
                f"more than {MAX_TABLE_CELLS} cells"
            )
            if error not in self.errors:
                self.errors.append(error)
            self._table_cell_budget_exhausted = True
            return False
        self._table_cells_remaining -= 1
        self._chart_document_cells += 1
        return True

    def _parse_table_cell(self, tc_elem) -> Cell:
        """<tc> → Cell"""
        cell = Cell()

        # 병합 속성 — tc 속성 또는 하위 cellSpan 태그
        col_span = self._validated_table_span(tc_elem.get('colSpan'))
        row_span = self._validated_table_span(tc_elem.get('rowSpan'))
        if col_span is not None:
            cell.col_span = col_span
        if row_span is not None:
            cell.row_span = row_span

        # <hp:cellSpan colSpan="1" rowSpan="1"/> 태그에서도 읽기 (실문서는 이쪽을 쓴다)
        span = _find_child(tc_elem, 'cellSpan')
        if span is not None:
            # 손상·조작된 문서가 억대 span 을 주장해 격자를 폭주시키지 못하게 검증한다.
            col_span = self._validated_table_span(span.get('colSpan'))
            row_span = self._validated_table_span(span.get('rowSpan'))
            if col_span is not None:
                cell.col_span = max(col_span, 1)
            if row_span is not None:
                cell.row_span = max(row_span, 1)

        # 셀 내 문단+이미지 — 직접 자식 <subList> 또는 <p>에서
        for child in tc_elem:
            tag = LOCAL_TAGS[child.tag]
            if tag == 'subList':
                for sub_child in child:
                    if LOCAL_TAGS[sub_child.tag] == 'p':
                        cell.paragraphs.extend(self._parse_paragraph_elem(sub_child))
            elif tag == 'p':
                cell.paragraphs.extend(self._parse_paragraph_elem(child))

        return cell

    def _validated_table_span(self, raw_value):
        if raw_value is None:
            return None
        if raw_value == '1':  # 병합되지 않은 대부분의 셀
            return 1
        value = raw_value.strip()
        digits = value.lstrip('0') or '0'
        max_digits = str(MAX_TABLE_SPAN)
        if (
            not value
            or not value.isascii()
            or not value.isdigit()
            or len(digits) > len(max_digits)
        ):
            self._record_invalid_table_span()
            return 1
        span = int(digits)
        if span <= 0 or span > MAX_TABLE_SPAN:
            self._record_invalid_table_span()
            return 1
        return span

    def _record_invalid_table_span(self):
        error = "ERR: HWPX invalid table span value"
        if error not in self.errors:
            self.errors.append(error)

    # ── 이미지 ──

    def _parse_picture_elem(self, pic_elem) -> Image:
        """<pic> → Image"""
        img = Image()

        for child in pic_elem:
            tag = LOCAL_TAGS[child.tag]
            if tag == 'img':
                # 속성명: binaryItemIDRef 또는 binaryItemId
                # 주의: <hc:img> 는 core 네임스페이스다. _local_tag 덕에 무관하게 잡힌다.
                bid = (child.get('binaryItemIDRef', '') or
                       child.get('binaryItemId', '') or
                       child.get('binaryItemIdRef', ''))
                if bid:
                    resolved = self._resolve_bin_path(bid)
                    img.filename = resolved or bid
            elif tag == 'shapeComment':
                # 한글이 자동 생성한 그림 설명. 본문이 아니라 대체 텍스트로 쓴다.
                img.alt_text = (child.text or '').strip()
            elif tag == 'caption':
                img.caption = self._sublist_paragraphs(child)
                img.caption_side = (child.get('side') or 'BOTTOM').upper()

        return img

    def _load_image_data(self, zf: zipfile.ZipFile, doc: Document):
        """Document 내 모든 Image 객체에 ZIP 바이너리 데이터 로드"""
        images = doc.find_all('image')
        if not images:
            return

        cache = {}
        names = set(zf.namelist())  # 이미지마다 재구축하면 O(이미지 수 x 엔트리 수)
        for img in images:
            if not img.filename or img.has_data:
                continue
            zip_name = img.filename
            if zip_name not in names:
                zip_name = self._resolve_bin_path(os.path.splitext(os.path.basename(zip_name))[0])
            # 이미지 데이터는 BinData/ 안에서만 읽는다.
            # 아카이브 내 임의 엔트리를 가리켜 그 바이트를 실어가지 못하게 한다.
            if not zip_name or not zip_name.startswith('BinData/'):
                continue

            if zip_name in cache:
                img.image_data = cache[zip_name]
                continue

            try:
                info = zf.getinfo(zip_name)
            except KeyError:
                continue
            if info.file_size > MAX_FILE_SIZE + (
                    16 if zip_name in self._encrypted_parts else 0):
                self.errors.append(f"이미지 {zip_name} 크기 초과: {info.file_size} bytes")
                continue
            if _compression_ratio_exceeded(info.file_size, info.compress_size):
                self.errors.append(f"이미지 {zip_name} 압축률 초과")
                continue
            try:
                data = self._read_zip_part(zf, zip_name, MAX_FILE_SIZE)
            except HWPXCryptoError as e:
                if 'AES 작업량' in str(e):
                    self.errors.append(f"WARN: 이미지 {zip_name} 생략 — 암호 해제 AES 작업량 상한 초과")
                else:
                    self.errors.append(f"이미지 {zip_name} 복호화 실패")
                continue
            except Exception:
                continue
            cache[zip_name] = data
            img.image_data = data


# ── 모듈 헬퍼 ──


def _local_tag(tag: str) -> str:
    """'{namespace}localname' → 'localname'"""
    return LOCAL_TAGS[tag] if isinstance(tag, str) else ""


def _int_attr(elem, name: str, default: int) -> int:
    value = elem.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _chart_input_counts(data: bytes) -> tuple[int, int]:
    """Preflight document work limits; charts.py owns all XML diagnostics.

    Count all series/point nodes, including title caches and duplicate indices.
    No DTD loading, entity expansion, network access or tolerant XML recovery.
    """
    safe = etree.XMLParser(resolve_entities=False, no_network=True,
                           load_dtd=False, huge_tree=False, recover=False)
    try:
        root = etree.fromstring(data, parser=safe)
    except (etree.XMLSyntaxError, ValueError):
        return 0, 0
    namespace = '{http://schemas.openxmlformats.org/drawingml/2006/chart}'
    return (sum(1 for _ in root.iter(namespace + 'ser')),
            sum(1 for _ in root.iter(namespace + 'pt')))


def _selected_children(parent):
    """Flatten only selected switch branches, retaining XML document order."""
    return parent if parent.find(_SWITCH_TAG) is None else _flatten_switches(parent)


def _flatten_switches(parent):
    for child in parent:
        if child.tag == _SWITCH_TAG:
            branch = _choose_switch_branch(child)
            if branch is not None:
                yield from _selected_children(branch)
        else:
            yield child


def _selected_descendants(parent):
    # Traverse ordinary children directly. No generator/list/iterator stack
    # for leaf nodes, and no Python next() dispatch per node.
    stack = [iter(parent)]
    while stack:
        for child in stack[-1]:
            if child.tag == _SWITCH_TAG:
                branch = _choose_switch_branch(child)
                if branch is not None and len(branch):
                    stack.append(iter(branch))
                    break
                continue
            yield child
            if len(child):
                stack.append(iter(child))
                break
        else:
            stack.pop()


def _choose_switch_branch(switch_elem):
    """<hp:switch> 에서 유효한 분기 하나만 고른다.

    case 와 default 가 서로 다른 값을 담고 있어서(실측: 좌여백 9000 vs 18000),
    양쪽을 다 읽으면 값이 두 번 반영되거나 마지막 것이 이겨 조용히 틀린다.
    """
    default_branch = None
    for branch in switch_elem:
        tag = LOCAL_TAGS[branch.tag]
        if tag == 'case':
            required = None
            for key, value in branch.attrib.items():
                if _local_tag(key) == 'required-namespace':
                    required = value
                    break
            if required in SUPPORTED_SWITCH_NAMESPACES:
                return branch
        elif tag == 'default':
            default_branch = branch
    return default_branch


def _find_child(parent, name: str):
    """직계 자식에서 name 태그를 찾는다. <hp:switch> 안에 있으면 분기 하나만 본다."""
    for child in parent:
        tag = LOCAL_TAGS[child.tag]
        if tag == name:
            return child
        if tag == 'switch':
            branch = _choose_switch_branch(child)
            if branch is None:
                continue
            for sub in branch:
                if LOCAL_TAGS[sub.tag] == name:
                    return sub
    return None


def _dutmal_text(node) -> str:
    """덧말 본말과 주석을 기존 본문 문자열 계약으로 평탄화한다."""
    main = ''
    sub = ''
    for child in _selected_children(node):
        tag = LOCAL_TAGS[child.tag]
        if tag == 'mainText':
            main = ''.join(child.itertext())
        elif tag == 'subText':
            sub = ''.join(child.itertext())
    return main + ('(' + sub + ')' if sub else '')


def _text_of_t(t_elem) -> str:
    """<hp:t> 의 전체 텍스트.

    <hp:t> 는 tab/fwSpace/markpenBegin 같은 자식을 가질 수 있는데, 자식 뒤에 이어지는
    tail 텍스트를 놓치면 문장 나머지가 통째로 사라진다(실측 270건 3234자).
    """
    if not len(t_elem):
        return t_elem.text or ''
    parts = []
    if t_elem.text:
        parts.append(t_elem.text)

    for sub in t_elem:
        # 주석과 처리명령은 본문이 아니지만 뒤에 이어진 tail은 보존한다.
        if not isinstance(sub.tag, str):
            if sub.tail:
                parts.append(sub.tail)
            continue

        tag = LOCAL_TAGS[sub.tag]
        if tag == 'tab':
            parts.append('\t')
        elif tag == 'lineBreak':
            parts.append('\n')
        elif tag in ('fwSpace', 'nbSpace'):
            parts.append(' ')
        else:
            inner = ''.join(etree.itertext(sub))
            if inner:
                parts.append(inner)
        if sub.tail:
            parts.append(sub.tail)

    return ''.join(parts)


def _equation_treat_as_char(eq_elem) -> bool:
    position = _find_child(eq_elem, 'pos')
    value = position.get('treatAsChar') if position is not None else eq_elem.get('treatAsChar')
    return value in ('1', 'true')


def _table_floats(tbl_elem) -> bool:
    """<hp:pos treatAsChar="0"> 인 떠 있는 표인가.

    속성이 없으면 글자처럼 취급하는 기존 동작을 유지한다(명세의 기본값 추정
    대신 관측한 "0"만 떠 있는 표로 본다).
    """
    position = _find_child(tbl_elem, 'pos')
    if position is None:
        return False
    return position.get('treatAsChar') in ('0', 'false')


def _parse_equation_elem(eq_elem) -> Equation:
    """<hp:equation> → Equation.

    수식 원문은 <hp:script> 자식 요소에 들어 있다. 요소 자신의 text 는 공백뿐이다.
    """
    script = _find_child(eq_elem, 'script')
    if script is not None and script.text:
        return Equation(script=script.text.strip())
    return Equation(script=(eq_elem.text or eq_elem.get('script', '') or '').strip())


def _string_param(field_elem, name: str) -> str:
    """<hp:parameters> 안의 <hp:stringParam name="..."> 값"""
    for node in field_elem.iter():
        if LOCAL_TAGS[node.tag] != 'stringParam':
            continue
        if node.get('name') == name:
            return (node.text or '').strip()
    return ""


def _bookmark_marker(ctrl_elem) -> str:
    """<hp:ctrl> 안에 <hp:bookmark name="..."> 가 있으면 [bookmark: NAME] 마커를,
    아니면 '' 를 돌려준다.

    문서 내 책갈피(앵커)다. DOCX 리더와 같은 규약을 쓴다: 밑줄로 시작하는 자동
    생성 책갈피(_GoBack, _Toc... 등)는 본문 노이즈라 내보내지 않는다.
    """
    for child in ctrl_elem:
        if LOCAL_TAGS[child.tag] != 'bookmark':
            continue
        name = (child.get('name') or '').strip()
        if not name or name.startswith('_'):
            return ""
        return f"[bookmark: {name}] "
    return ""


def _field_action(ctrl_elem):
    """<hp:ctrl> 이 필드 경계면 ('begin'|'end', URL) 을, 아니면 None 을 돌려준다.

    HYPERLINK 가 아닌 필드(CLICK_HERE, FORMULA)도 begin/end 짝을 이루므로
    스택 균형을 위해 빈 URL 로 push 한다.
    """
    for child in ctrl_elem:
        tag = LOCAL_TAGS[child.tag]
        if tag == 'fieldBegin':
            if (child.get('type') or '').upper() != 'HYPERLINK':
                return ('begin', '')
            # Command 는 'http\://host;1;0;0;' 처럼 이스케이프되어 있다. Path 가 깨끗하다.
            path = _string_param(child, 'Path')
            if path:
                return ('begin', path)
            # 일부 생성기는 Path 없이 Command 만 싣는다 (실측: corpus
            # 80168_regulatory_analysis.hwpx 의 law.go.kr 링크). HWP 바이너리와
            # 같은 규칙으로 Command 에서 URL 을 복원한다.
            return ('begin', field_command_to_url(_string_param(child, 'Command')))
        if tag == 'fieldEnd':
            return ('end', '')
    return None


def _heading_level_from_style_name(name: str) -> int:
    """HWP와 같은 스타일 이름 판정."""
    return heading_level_from_style_name(name)


def _build_grid(
    anchors: Sequence[tuple[int, int, int, int, Cell]], row_cnt: int, col_cnt: int,
) -> tuple[list[list[Cell]], int]:
    """앵커 셀을 좌표에 배치하고, 병합에 가려진 자리를 placeholder 로 채운다.

    rowSpan 이 덮는 칸은 나중에 오는 <tr> 에 걸리므로 반드시 2패스여야 한다.
    앵커를 전부 놓기 전에 placeholder 를 채우면 뒤 행의 앵커를 덮어쓴다.

    반환: (rows, dropped) — dropped 는 격자 밖 좌표라 배치하지 못한 앵커 수.
    """
    grid: list[list[Optional[Cell]]] = [[None] * col_cnt for _ in range(row_cnt)]
    dropped = 0

    # 1패스: 앵커 배치
    for row, col, _rs, _cs, cell in anchors:
        if not (0 <= row < row_cnt and 0 <= col < col_cnt):
            dropped += 1
            continue
        if grid[row][col] is not None:
            # 같은 좌표를 두 셀이 주장한다 — 먼저 온 것을 남기고 손실을 보고한다
            dropped += 1
            continue
        cell.row = row
        cell.col = col
        grid[row][col] = cell

    # 2패스: 병합에 먹힌 자리 채우기 (is_merged_away 가 True 가 되도록 span=0)
    for row, col, rs, cs, _cell in anchors:
        if (rs <= 1 and cs <= 1) or not (0 <= row < row_cnt and 0 <= col < col_cnt):
            continue
        for rr in range(row, min(row + max(rs, 1), row_cnt)):
            for cc in range(col, min(col + max(cs, 1), col_cnt)):
                if rr == row and cc == col:
                    continue
                if grid[rr][cc] is None:
                    grid[rr][cc] = Cell(row=rr, col=cc, row_span=0, col_span=0)

    # 남은 빈 칸은 평범한 빈 셀
    rows = [
        [cell if cell is not None else Cell(row=row, col=col)
         for col, cell in enumerate(cells)]
        for row, cells in enumerate(grid)
    ]

    return rows, dropped

def _normalize_part_name(name: str) -> str:
    """Return a canonical, relative POSIX path for one ZIP package part."""
    normalized = posixpath.normpath(name.replace('\\', '/'))
    if (
        not normalized
        or normalized == '.'
        or normalized == '..'
        or normalized.startswith('../')
        or normalized.startswith('/')
    ):
        raise ValueError(f"invalid HWPX part name: {name!r}")
    return normalized


def _is_body_section(name: str) -> bool:
    """정리한 표기로 찾은 파트를 본문 섹션으로 볼지 정한다. 매니페스트에는 본문이 아닌 XML 도 적힌다."""
    name = name.replace('\\', '/')
    return (not name.startswith(('BinData/', 'Chart/'))
            and re.fullmatch(r'section[0-9]+\.xml', posixpath.basename(name), re.IGNORECASE) is not None)


def _manifest_href_names(manifest: str, href: str):
    """content.hpf 의 href 를 파트 이름으로 읽는 두 방법: (패키지 루트 기준, 매니페스트 폴더 기준).

    한컴이 쓰는 표기는 루트 기준이다("Contents/section0.xml", "BinData/image1.png"). 역슬래시와
    "."·".." 을 정리하며, 절대 경로이거나 패키지 밖을 가리키면 그 자리는 None 이다.
    """
    slashed = href.replace('\\', '/')
    names = []
    for base in ('', posixpath.dirname(manifest)):
        try:
            names.append(_normalize_part_name(posixpath.join(base, slashed)))
        except ValueError:
            names.append(None)
    return names
