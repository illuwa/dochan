"""Safe helpers for Office Open XML ZIP packages."""
import posixpath
import re
import zipfile
import zlib
from typing import List

from ..utils import safe_xml as etree


MAX_PART_SIZE = 100 * 1024 * 1024
MAX_XML_PART_SIZE = 32 * 1024 * 1024
MAX_XML_ELEMENTS = 1000000
MAX_XML_NAMESPACE_BINDINGS = 1000000
# Valid Office packages can contain highly compressible XML or bitmap parts.
# The absolute per-part and archive budgets remain the primary allocation caps;
# this ratio is a secondary signal and therefore intentionally conservative.
MAX_COMPRESSION_RATIO = 2000
MAX_ARCHIVE_UNCOMPRESSED_SIZE = 512 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000
# 관계 파트는 한 문서에서 같은 것을 여러 번 읽는다. 작은 것만 최근 몇 개를 들고 있는다.
MAX_CACHED_RELS_PARTS = 8
MAX_CACHED_RELS_SIZE = 64 * 1024

# ISO/IEC 29500-1 namespace names -> the Part 4 names used by our readers.
# These are exact URI mappings, not a replacement of user text or ZIP bytes.
_STRICT_BASE = "http://purl.oclc.org/ooxml/"
_TRANSITIONAL_BASE = "http://schemas.openxmlformats.org/"
_STRICT_NAMESPACES = {
    _STRICT_BASE + name: _TRANSITIONAL_BASE + target
    for name, target in (
        ("wordprocessingml/main", "wordprocessingml/2006/main"),
        ("spreadsheetml/main", "spreadsheetml/2006/main"),
        ("presentationml/main", "presentationml/2006/main"),
        ("drawingml/main", "drawingml/2006/main"),
        ("drawingml/chart", "drawingml/2006/chart"),
        ("drawingml/chartDrawing", "drawingml/2006/chartDrawing"),
        ("drawingml/diagram", "drawingml/2006/diagram"),
        ("drawingml/lockedCanvas", "drawingml/2006/lockedCanvas"),
        ("drawingml/picture", "drawingml/2006/picture"),
        ("drawingml/spreadsheetDrawing", "drawingml/2006/spreadsheetDrawing"),
        ("drawingml/wordprocessingDrawing", "drawingml/2006/wordprocessingDrawing"),
        ("officeDocument/math", "officeDocument/2006/math"),
        ("officeDocument/relationships", "officeDocument/2006/relationships"),
        ("officeDocument/extendedProperties", "officeDocument/2006/extended-properties"),
        ("officeDocument/customProperties", "officeDocument/2006/custom-properties"),
        ("officeDocument/docPropsVTypes", "officeDocument/2006/docPropsVTypes"),
        ("officeDocument/customXml", "officeDocument/2006/customXml"),
        ("officeDocument/bibliography", "officeDocument/2006/bibliography"),
    )
}
_STRICT_RELATIONSHIP = _STRICT_BASE + "officeDocument/relationships/"
_TRANSITIONAL_RELATIONSHIP = _TRANSITIONAL_BASE + "officeDocument/2006/relationships/"
_RELATIONSHIP_TAG = "{" + _TRANSITIONAL_BASE + "package/2006/relationships}Relationship"
_GRAPHIC_DATA_TAG = "{" + _TRANSITIONAL_BASE + "drawingml/2006/main}graphicData"
_STRICT_BASE_BYTES = _STRICT_BASE.encode()
# 이미 정규화된 이름: 빈 조각이나 점으로 시작하는 조각, 역슬래시, NUL 이 없다.
_PLAIN_PART_NAME = re.compile(r"[^./\\\0][^/\\\0]*(?:/[^./\\\0][^/\\\0]*)*")
_PATH_PREFIX = re.compile(r"(\w+):")


class QualifiedNames(dict):
    """``QN["w:pPr/w:b"]`` -> ``"{uri}pPr/{uri}b"``, 경로마다 한 번만 펼친다.

    find(path, namespaces=NS) 는 호출마다 NS 를 정렬하지만, 펼친 한 단계 경로는
    ElementTree 의 C 구현이 바로 처리한다. 키는 소스에 적힌 경로뿐이라 늘어나지 않는다.
    """

    def __init__(self, namespaces):
        super().__init__()
        self._namespaces = namespaces

    def __missing__(self, path):
        name = _PATH_PREFIX.sub(lambda match: "{%s}" % self._namespaces[match[1]], path)
        self[path] = name
        return name


def _transitional_name(name: str) -> str:
    if name.startswith("{"):
        namespace, local_name = name[1:].split("}", 1)
        mapped = _STRICT_NAMESPACES.get(namespace)
        if mapped:
            return "{" + mapped + "}" + local_name
    return name


def _normalize_strict_tree(root):
    if root is None:
        return root
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        node.tag = _transitional_name(node.tag)
        for key, value in list(node.attrib.items()):
            mapped = _transitional_name(key)
            if mapped != key:
                del node.attrib[key]
                node.set(mapped, value)
        if node.tag == _RELATIONSHIP_TAG:
            kind = node.get("Type", "")
            if kind.startswith(_STRICT_RELATIONSHIP):
                suffix = kind[len(_STRICT_RELATIONSHIP):]
                if suffix == "metadata/thumbnail":
                    kind = _TRANSITIONAL_BASE + "package/2006/relationships/" + suffix
                else:
                    suffix = {"extendedProperties": "extended-properties",
                              "customProperties": "custom-properties"}.get(suffix, suffix)
                    kind = _TRANSITIONAL_RELATIONSHIP + suffix
                node.set("Type", kind)
        elif node.tag == _GRAPHIC_DATA_TAG:
            uri = node.get("uri", "")
            if uri in _STRICT_NAMESPACES:
                node.set("uri", _STRICT_NAMESPACES[uri])
    etree.map_namespaces(root, _STRICT_NAMESPACES)
    return root


def _validate_part_name(name: str) -> str:
    if _PLAIN_PART_NAME.fullmatch(name):
        return name
    slash_name = name.replace("\\", "/")
    if ".." in slash_name.split("/"):
        raise ValueError(f"unsafe package path: {name}")
    normalized = posixpath.normpath(slash_name)
    parts = normalized.split("/")
    if normalized.startswith("../") or normalized == ".." or normalized.startswith("/") or ".." in parts:
        raise ValueError(f"unsafe package path: {name}")
    return normalized


def _sanitize_dtd(data: bytes) -> bytes:
    return etree.sanitize_dtd(data)


class OOXMLPackage:
    def __init__(self, file_path: str, errors=None):
        self.file_path = file_path
        self.errors = errors if errors is not None else []
        self._zip = None
        self._name_map = {}
        self._strict_parts = set()
        self._rels_roots = {}

    def __enter__(self):
        from ..utils.zip_salvage import open_document_zip

        self._zip = open_document_zip(self.file_path, self.errors, kind='ooxml')
        self._name_map = {}
        self._strict_parts = set()
        self._rels_roots = {}
        try:
            infos = self._zip.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                raise ValueError(
                    f"package has too many entries: {len(infos)} > {MAX_ARCHIVE_ENTRIES}"
                )
            total_size = sum(info.file_size for info in infos)
            if total_size > MAX_ARCHIVE_UNCOMPRESSED_SIZE:
                raise ValueError(
                    "package total uncompressed size too large: "
                    f"{total_size} > {MAX_ARCHIVE_UNCOMPRESSED_SIZE}"
                )
            for info in infos:
                normalized = _validate_part_name(info.filename)
                if normalized in self._name_map:
                    raise ValueError(f"duplicate package part name: {normalized}")
                self._name_map[normalized] = info.filename
            return self
        except Exception:
            self._zip.close()
            self._zip = None
            raise

    def __exit__(self, exc_type, exc, tb):
        if self._zip:
            self._zip.close()
        self._zip = None
        self._rels_roots = {}
        # 차트 resolver가 보관한 내장 ZIP 바이트와 희소 셀 캐시도 문서와 함께 해제한다.
        self._chart_reference_state = None

    def namelist(self) -> List[str]:
        return self._zip.namelist()

    def exists(self, name: str) -> bool:
        return _validate_part_name(name) in self._name_map

    def part_size(self, name: str) -> int:
        safe_name = _validate_part_name(name)
        stored_name = self._name_map.get(safe_name, safe_name)
        return self._zip.getinfo(stored_name).file_size

    def is_strict_part(self, name: str) -> bool:
        """Whether an XML part already read had a Strict root namespace."""
        return _validate_part_name(name) in self._strict_parts

    def open_part(self, name: str):
        safe_name = _validate_part_name(name)
        stored_name = self._name_map.get(safe_name, safe_name)
        info = self._zip.getinfo(stored_name)
        if info.file_size > MAX_PART_SIZE:
            raise ValueError(f"package part too large: {safe_name}")
        if info.compress_size > 0 and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
            raise ValueError(f"package part compression ratio too high: {safe_name}")
        return self._zip.open(stored_name)

    def read_part(self, name: str) -> bytes:
        safe_name = _validate_part_name(name)
        stored_name = self._name_map.get(safe_name, safe_name)
        info = self._zip.getinfo(stored_name)
        if info.file_size > MAX_PART_SIZE:
            raise ValueError(f"package part too large: {safe_name}")
        if info.compress_size > 0 and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
            raise ValueError(f"package part compression ratio too high: {safe_name}")
        try:
            return self._zip.read(stored_name)
        except (zlib.error, RuntimeError, NotImplementedError, EOFError) as exc:
            raise ValueError(f"package part could not be decoded: {safe_name}: {exc}") from exc

    def read_xml_part(self, name: str, recover: bool = False):
        """XML 파트의 루트. 관계 트리는 다시 돌려줄 수 있으니 고치지 않는다."""
        safe_name = _validate_part_name(name)
        root = self._rels_roots.get(safe_name)
        if root is not None:
            return root
        root = self._parse_xml_part(safe_name, recover)
        # 이름은 믿지 않는다: 차트 파트는 읽는 쪽이 트리에 값을 채우므로 나눠 쓰면 예산 검사를 건너뛴다.
        if (root is not None and not recover and safe_name.endswith(".rels")
                and self.part_size(safe_name) <= MAX_CACHED_RELS_SIZE
                and root.tag == _RELATIONSHIP_TAG + "s"
                and all(child.tag == _RELATIONSHIP_TAG and not len(child) for child in root)):
            if len(self._rels_roots) >= MAX_CACHED_RELS_PARTS:
                del self._rels_roots[next(iter(self._rels_roots))]
            self._rels_roots[safe_name] = root
        return root

    def _parse_xml_part(self, name: str, recover: bool):
        if self.part_size(name) > MAX_XML_PART_SIZE:
            raise ValueError(f"package XML part too large: {name}")
        data = _sanitize_dtd(self.read_part(name))
        if data.count(b"<") > MAX_XML_ELEMENTS:
            raise ValueError(f"package XML element limit exceeded: {name}")
        needs_scopes = (b'Requires' in data or _STRICT_BASE_BYTES in data or b'&#' in data)
        if not needs_scopes and b'\0' in data:
            compact = data.replace(b'\0', b'')
            needs_scopes = (b'Requires' in compact or _STRICT_BASE_BYTES in compact or b'&#' in compact)
        root = etree.fromstring(data, namespaces='choices' if needs_scopes else False,
                                max_namespaces=MAX_XML_NAMESPACE_BINDINGS,
                                max_depth=2048, truncate=True, recover=recover)
        if root is not None and etree.QName(root).namespace in _STRICT_NAMESPACES:
            self._strict_parts.add(name)
        # Transitional parts need no rewriting. The exact URI prefix check is
        # only a fast-path gate; structural names alone are changed below.
        strict = any(uri.startswith(_STRICT_BASE) for uri in etree.namespace_uris(root))
        if root is not None and not strict and (_STRICT_BASE_BYTES in data or b'&#' in data):
            # A Strict relationship Type or graphicData URI can occur in a
            # Transitional part without a Strict namespace declaration.
            strict = any(value.startswith(_STRICT_BASE)
                         for node in root.iter() for key, value in node.attrib.items()
                         if key in ('Type', 'uri'))
        return _normalize_strict_tree(root) if strict else root


def detect_ooxml_format(file_path: str) -> str:
    from ..utils.zip_salvage import open_document_zip

    try:
        with open_document_zip(file_path) as zf:
            if len(zf.filelist) > MAX_ARCHIVE_ENTRIES:
                return ""
            names = {_validate_part_name(name) for name in zf.namelist()}
    except (OSError, ValueError, zipfile.BadZipFile):
        return ""

    detected = []
    if "word/document.xml" in names:
        detected.append("docx")
    if "ppt/presentation.xml" in names:
        detected.append("pptx")
    if "xl/workbook.xml" in names:
        detected.append("xlsx")
    if len(detected) > 1:
        return "ambiguous"
    return detected[0] if detected else ""
