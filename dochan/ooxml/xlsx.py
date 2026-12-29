"""Native XLSX reader."""
from datetime import datetime
import posixpath
from io import BytesIO
import re
import zipfile
from typing import Dict, List, Optional, Tuple

from ..utils import safe_xml as etree

from ..spreadsheet_format import BUILTIN_NUM_FORMATS, SpreadsheetNumberFormatter
from ..conversion import AssetRef, Provenance
from ..model.header_footer import HeaderFooter
from ..model.document import Document, Paragraph, Section, TextRun
from ..model.table import Cell, Table
from .charts import (chart_elements, chart_series, text_table, xy_series_rows,
                     bubble_series_rows, mixed_series_rows, is_xy_series, chart_point_formatter, hydrate_chart_references,
                     normalize_chart, workbook_chart_resolver, chart_drawing_references)
from .core import core_property_elements, read_core_properties
from .package import MAX_XML_PART_SIZE, OOXMLPackage

S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
STRICT_S_NS = "http://purl.oclc.org/ooxml/spreadsheetml/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
STRICT_R_NS = "http://purl.oclc.org/ooxml/officeDocument/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
XDR_NS = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
V_NS = "urn:schemas-microsoft-com:vml"
O_NS = "urn:schemas-microsoft-com:office:office"
NS = {"s": S_NS, "r": R_NS, "rel": REL_NS, "xdr": XDR_NS, "a": A_NS, "c": C_NS, "v": V_NS, "o": O_NS}
STREAMING_ROW_LIMIT = 200
STREAMING_CELL_LIMIT = 5000
MAX_EXCEL_ROWS = 1048576
MAX_EXCEL_COLUMNS = 16384
MAX_RANGE_CELLS = 200000
MAX_DENSE_TABLE_CELLS = 200000
MAX_CHART_SERIES = 1000
MAX_CHART_POINTS = 200000
MAX_CHART_OUTPUT_CELLS = 200000
MAX_OOXML_UNSIGNED_INT = 4_294_967_295
MAX_IMAGE_ASSET_REFS = 10000
MAX_DIAGNOSTIC_PATH_CHARS = 256
# A cell can repeat one shared string, so a small package could otherwise
# render billions of characters. Bound total cell text by the parsed sheet and
# shared-string XML size: distinct text cannot exceed its input, while public
# workbooks peak near 2.3 million cell characters (2026-10-04, 1,097 files).
MIN_CELL_TEXT_CHARS = 8 * 1024 * 1024
CELL_TEXT_CHARS_PER_INPUT_BYTE = 4
_CELL_REFERENCE = re.compile(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})")


def _attr(elem, namespace: str, name: str) -> str:
    return elem.get(f"{{{namespace}}}{name}", "")


def _namespaces(elem) -> Dict[str, str]:
    namespace = S_NS
    if elem is not None and elem.tag.startswith("{"):
        namespace = elem.tag[1:].split("}", 1)[0]
    return {"s": namespace, "r": R_NS, "rel": REL_NS}


def _rel_attr(elem, name: str) -> str:
    return _attr(elem, R_NS, name) or _attr(elem, STRICT_R_NS, name)


def _bounded_diagnostic_path(path: str) -> str:
    value = str(path).replace("\r", "\\r").replace("\n", "\\n")
    if len(value) <= MAX_DIAGNOSTIC_PATH_CHARS:
        return value
    return value[:MAX_DIAGNOSTIC_PATH_CHARS - 3] + "..."


def _local_name(elem) -> str:
    tag = getattr(elem, "tag", None)
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _node_text(node) -> str:
    """요소의 글자. 스트리밍 경로에서 확장하지 않은 엔티티 참조는 빈 문자열로 두고 그 뒤 글자는 잇는다.

    일반 경로는 package 가 사용자 정의 엔티티 참조를 미리 지우므로 같은 결과가 된다.
    """
    if node is None:
        return ""
    return node.text or ""



def _sheet_rows(stream, errors=None, sheet_path=""):
    options = dict(events=("end",), tag=(f"{{{S_NS}}}row", f"{{{STRICT_S_NS}}}row"),
                   max_depth=2048, clear=True)
    try:
        try:
            yield from etree.iterparse(stream, **options)
        except etree.ForbiddenDTD:
            # A DTD is rejected in the prolog, before any completed row is emitted.
            stream.seek(0)
            data = stream.read(etree.MAX_BYTES + 1)
            if len(data) > etree.MAX_BYTES:
                raise ValueError("XML size limit exceeded")
            yield from etree.iterparse(BytesIO(etree.sanitize_dtd(data)), **options)
    except (etree.XMLSyntaxError, ValueError) as exc:
        if errors is None:
            raise
        errors.append(f"ERR: XLSX sheet XML parse failed: {sheet_path}: {exc}")

def _column_index(cell_ref: str) -> int:
    value = 0
    for char in cell_ref.upper():
        if not ("A" <= char <= "Z"):
            break
        value = value * 26 + (ord(char) - ord("A") + 1)
    if value == 0:
        return 0
    return value - 1


def _column_name(index: int) -> str:
    index = max(index, 0)
    name = ""
    value = index + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        name = chr(ord("A") + remainder) + name
    return name


def _row_index(cell_ref: str) -> int:
    match = re.search(r"(\d+)", cell_ref)
    if not match:
        return 0
    return max(int(match.group(1)) - 1, 0)


def _resolve_target(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/")).replace("\\", "/")
    return posixpath.normpath(posixpath.join(base_dir, target)).replace("\\", "/")


class XLSXReader(SpreadsheetNumberFormatter):
    format_name = "xlsx"
    extensions = (".xlsx",)

    def read(self, file_path: str) -> Document:
        try:
            return self._read_document(file_path)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile, etree.XMLSyntaxError) as exc:
            from ..utils.zip_salvage import ZipSalvageError

            return Document(
                source_format=self.format_name,
                errors=exc.diagnostics if isinstance(exc, ZipSalvageError) else
                [error for error in getattr(self, '_errors', [])
                 if error.startswith('WARN: ZIP 중앙 디렉터리')] +
                [f"ERR: XLSX package parse failed: {exc}"],
            )

    def _read_document(self, file_path: str) -> Document:
        doc = Document(source_format="xlsx")
        self._errors = doc.errors
        self._format_warning_source = "XLSX"
        self._image_asset_ids = set()
        self._image_bytes_total = 0
        self._pending_images = []
        self._image_asset_count = 0
        self._image_asset_limit_reported = False
        self._assets = []
        self._xf_fonts = []
        self._chart_series_remaining = MAX_CHART_SERIES
        self._chart_points_remaining = MAX_CHART_POINTS
        self._chart_output_cells_remaining = MAX_CHART_OUTPUT_CELLS
        self._document_range_cells_used = 0
        self._document_range_budget_exhausted = False
        self._text_format_cache = {}
        self._format_metadata_cache = {}
        with OOXMLPackage(file_path, doc.errors) as package:
            self._package = package
            core_elements = core_property_elements(read_core_properties(package), "xlsx")
            shared_strings = self._read_shared_strings(package)
            styles = self._read_styles(package)
            relationships = self._read_workbook_relationships(package)
            workbook = package.read_xml_part("xl/workbook.xml")
            workbook_properties = workbook.find(
                "s:workbookPr",
                namespaces=_namespaces(workbook),
            )
            self._date_1904 = (
                workbook_properties is not None
                and workbook_properties.get("date1904", "").strip().lower()
                in {"1", "true", "on"}
            )
            defined_name_elements = self._defined_name_elements(workbook)
            sheets = self._read_sheets(workbook, relationships)
            self._start_cell_text_budget(package, sheets)
            self._chart_resolver = workbook_chart_resolver(package, doc.errors)
            sheet_states = {node.get("name"): {"hidden": 1, "veryHidden": 2}.get(node.get("state"), 0)
                            for node in workbook.findall("s:sheets/s:sheet", namespaces=_namespaces(workbook))}
            for index, (sheet_name, sheet_path) in enumerate(sheets, start=1):
                self._strict_iso_dates = False
                self._sheet_range_cells_used = 0
                self._sheet_range_budget_exhausted = False
                section = Section(
                    provenance=Provenance(
                        source_format="xlsx",
                        sheet=sheet_name,
                        path=sheet_path,
                        visibility=sheet_states.get(sheet_name, 0),
                        hidden=sheet_states.get(sheet_name, 0) != 0,
                    )
                )
                if package.exists(sheet_path):
                    if package.part_size(sheet_path) > MAX_XML_PART_SIZE:
                        doc.errors.append(
                            "WARN: XLSX large-sheet preview omits merges, hyperlinks, comments, "
                            "headers, footers, drawings, and embedded assets: "
                            f"{sheet_path}"
                        )
                        try:
                            table = self._read_large_sheet_table(package, sheet_path, sheet_name, shared_strings, styles)
                            if table.rows:
                                section.elements.append(table)
                        except (etree.XMLSyntaxError, ValueError) as exc:
                            doc.errors.append(f"ERR: XLSX sheet XML parse failed: {sheet_path}: {exc}")
                    else:
                        try:
                            sheet_root = package.read_xml_part(sheet_path)
                            self._strict_iso_dates = package.is_strict_part(sheet_path)
                            headers, footers = self._read_sheet_headers_footers(sheet_root)
                            section.elements.extend(headers)
                            table = self._read_sheet_table(package, sheet_root, sheet_path, sheet_name, shared_strings, styles)
                            if table.rows:
                                section.elements.append(table)
                            section.elements.extend(self._read_sheet_drawings(package, sheet_root, sheet_path, sheet_name))
                            section.elements.extend(footers)
                        except (etree.XMLSyntaxError, ValueError) as exc:
                            # The completed row events are useful even when the
                            # trailing XML is malformed. The streaming path
                            # records the sheet error and keeps those rows.
                            try:
                                table = self._read_large_sheet_table(package, sheet_path, sheet_name,
                                                                     shared_strings, styles)
                                if table.rows:
                                    section.elements.append(table)
                            except (etree.XMLSyntaxError, ValueError):
                                pass
                            if not any(error.startswith(f"ERR: XLSX sheet XML parse failed: {sheet_path}:")
                                       for error in doc.errors):
                                doc.errors.append(f"ERR: XLSX sheet XML parse failed: {sheet_path}: {exc}")
                else:
                    doc.errors.append(f"ERR: XLSX sheet part not found: {sheet_path}")
                if index == 1 and core_elements:
                    section.elements = core_elements + section.elements
                if index == 1 and defined_name_elements:
                    insert_at = len(core_elements) if core_elements else 0
                    section.elements[insert_at:insert_at] = defined_name_elements
                doc.sections.append(section)
            if not sheets and core_elements:
                doc.sections.append(
                    Section(
                        elements=core_elements,
                        provenance=Provenance(source_format="xlsx", path="docProps/core.xml"),
                    )
                )
            doc.assets = getattr(self, "_assets", [])
            self._package = None
        return doc

    def _defined_name_elements(self, workbook) -> List[Paragraph]:
        elements = []
        for defined_name in workbook.findall("s:definedNames/s:definedName", namespaces=_namespaces(workbook)):
            name = self._defined_name_label(defined_name.get("name", ""))
            target = (defined_name.text or "").strip()
            if not name or not target:
                continue
            elements.append(
                Paragraph(
                    runs=[TextRun(text=f"Defined name: {name} = {target}")],
                    provenance=Provenance(source_format="xlsx", path="xl/workbook.xml"),
                )
            )
        return elements

    def _defined_name_label(self, name: str) -> str:
        if name.startswith("_xlnm."):
            return name.split(".", 1)[1]
        return name

    def _read_shared_strings(self, package: OOXMLPackage) -> List[str]:
        if not package.exists("xl/sharedStrings.xml"):
            return []
        root = package.read_xml_part("xl/sharedStrings.xml")
        values = []
        for si in root.findall("s:si", namespaces=_namespaces(root)):
            values.append(self._text_runs(si))
        return values

    def _read_styles(self, package: OOXMLPackage) -> List[str]:
        if not package.exists("xl/styles.xml"):
            return []
        root = package.read_xml_part("xl/styles.xml")
        custom_formats: Dict[int, str] = {}
        for num_fmt in root.findall("s:numFmts/s:numFmt", namespaces=_namespaces(root)):
            try:
                num_fmt_id = int(num_fmt.get("numFmtId", ""))
            except ValueError:
                continue
            custom_formats[num_fmt_id] = num_fmt.get("formatCode", "")

        # fonts: (bold, italic, underline, strikeout) — cellXfs fontId 로 셀 서식 결정
        fonts = []
        for font in root.findall("s:fonts/s:font", namespaces=_namespaces(root)):
            ns = _namespaces(root)
            fonts.append((
                font.find("s:b", namespaces=ns) is not None,
                font.find("s:i", namespaces=ns) is not None,
                font.find("s:u", namespaces=ns) is not None,
                font.find("s:strike", namespaces=ns) is not None,
            ))

        styles = []
        self._xf_fonts = []
        for xf in root.findall("s:cellXfs/s:xf", namespaces=_namespaces(root)):
            try:
                num_fmt_id = int(xf.get("numFmtId", "0"))
            except ValueError:
                num_fmt_id = 0
            styles.append(custom_formats.get(num_fmt_id, BUILTIN_NUM_FORMATS.get(num_fmt_id, "")))
            try:
                font_id = int(xf.get("fontId", "0"))
            except ValueError:
                font_id = 0
            self._xf_fonts.append(
                fonts[font_id] if 0 <= font_id < len(fonts) else (False, False, False, False)
            )
        return styles

    def _cell_run(self, cell_elem, text: str, provenance) -> TextRun:
        """셀 텍스트 런 생성 — cellXfs fontId 기반 bold/italic 서식 적용."""
        run = TextRun(text=text, provenance=provenance)
        raw_style = cell_elem.get("s", "")
        if not raw_style:
            return run
        try:
            style_index = int(raw_style)
        except ValueError:
            return run
        xf_fonts = getattr(self, "_xf_fonts", [])
        if 0 <= style_index < len(xf_fonts):
            run.bold, run.italic, run.underline, run.strikeout = xf_fonts[style_index]
        return run

    def _read_workbook_relationships(self, package: OOXMLPackage) -> Dict[str, str]:
        if not package.exists("xl/_rels/workbook.xml.rels"):
            return {}
        root = package.read_xml_part("xl/_rels/workbook.xml.rels")
        relationships = {}
        for rel in root.findall("rel:Relationship", namespaces=NS):
            rel_id = rel.get("Id", "")
            target = rel.get("Target", "")
            if rel_id and target:
                relationships[rel_id] = _resolve_target("xl", target)
        return relationships

    def _read_sheets(self, workbook, relationships: Dict[str, str]) -> List[Tuple[str, str]]:
        sheets = []
        for sheet in workbook.findall("s:sheets/s:sheet", namespaces=_namespaces(workbook)):
            name = sheet.get("name", "")
            rel_id = _rel_attr(sheet, "id")
            path = relationships.get(rel_id, "")
            if name and path:
                sheets.append((name, path))
        return sheets

    def _read_sheet_headers_footers(self, root) -> Tuple[List[HeaderFooter], List[HeaderFooter]]:
        header_footer = root.find("s:headerFooter", namespaces=_namespaces(root))
        if header_footer is None:
            return [], []

        headers = []
        footers = []
        for tag_name, target, hf_type in (
            ("oddHeader", headers, "header"),
            ("evenHeader", headers, "header"),
            ("firstHeader", headers, "header"),
            ("oddFooter", footers, "footer"),
            ("evenFooter", footers, "footer"),
            ("firstFooter", footers, "footer"),
        ):
            elem = header_footer.find(f"s:{tag_name}", namespaces=_namespaces(root))
            text = self._header_footer_text((elem.text or "") if elem is not None else "")
            if text:
                target.append(HeaderFooter(type=hf_type, paragraphs=[Paragraph(runs=[TextRun(text=text)])]))
        return headers, footers

    def _header_footer_text(self, raw: str) -> str:
        sections = {"L": [], "C": [], "R": []}
        current = "C"
        index = 0
        while index < len(raw):
            char = raw[index]
            if char != "&":
                sections[current].append(char)
                index += 1
                continue
            if index + 1 >= len(raw):
                sections[current].append("&")
                index += 1
                continue

            code = raw[index + 1]
            if code == "&":
                sections[current].append("&")
                index += 2
            elif code in sections:
                current = code
                index += 2
            elif code == '"':
                index = self._skip_quoted_header_footer_code(raw, index + 2)
            elif code == "K":
                index = self._skip_header_footer_color(raw, index + 2)
            else:
                index += 2

        return " | ".join(
            text
            for text in ("".join(sections[key]).strip() for key in ("L", "C", "R"))
            if text
        )

    def _skip_quoted_header_footer_code(self, raw: str, index: int) -> int:
        while index < len(raw):
            if raw[index] == '"':
                return index + 1
            index += 1
        return index

    def _skip_header_footer_color(self, raw: str, index: int) -> int:
        end = min(index + 6, len(raw))
        while index < end and re.match(r"[0-9A-Fa-f+\-]", raw[index]):
            index += 1
        return index

    def _read_sheet_table(
        self,
        package: OOXMLPackage,
        root,
        sheet_path: str,
        sheet_name: str,
        shared_strings: List[str],
        styles: List[str],
    ) -> Table:
        merges = self._read_merges(root)
        merge_refs = self._merge_refs(merges)
        hyperlinks = self._read_hyperlinks(package, root, sheet_path)
        comments = self._read_comments(package, sheet_path)
        shared_formulas = {}
        row_maps = {}
        max_row = -1
        max_col = -1
        for fallback_row_idx, row_elem in enumerate(root.findall("s:sheetData/s:row", namespaces=_namespaces(root))):
            row_idx = self._sheet_row_index(row_elem, fallback_row_idx)
            if row_idx is None:
                continue
            by_col = {}
            next_col_idx = 0
            skipped_ref = ""
            for cell_elem in row_elem.findall("s:c", namespaces=_namespaces(row_elem)):
                explicit_cell_ref = cell_elem.get("r", "")
                if explicit_cell_ref and self._is_fast_blank_unreferenced_cell(cell_elem, explicit_cell_ref, hyperlinks, comments, merge_refs):
                    # 뒤 셀의 열 주소가 생략된 경우에만 빈 셀의 좌표가 필요하다.
                    skipped_ref = explicit_cell_ref
                    continue
                if explicit_cell_ref:
                    coordinates = self._validated_cell_coordinates(explicit_cell_ref)
                    if coordinates is None:
                        continue
                    explicit_row_idx, col_idx = coordinates
                    if explicit_row_idx != row_idx:
                        self._errors.append(
                            "ERR: XLSX cell reference row does not match its row: "
                            f"{explicit_cell_ref}"
                        )
                        continue
                else:
                    if skipped_ref:
                        previous = self._validated_cell_coordinates(skipped_ref)
                        if previous is not None and previous[0] == row_idx:
                            next_col_idx = previous[1] + 1
                    col_idx = next_col_idx
                skipped_ref = ""
                next_col_idx = col_idx + 1
                if col_idx >= MAX_EXCEL_COLUMNS:
                    if col_idx == MAX_EXCEL_COLUMNS:
                        self._errors.append(f"ERR: XLSX implicit column out of bounds: row {row_idx + 1}")
                    continue
                cell_ref = explicit_cell_ref or f"{_column_name(col_idx)}{row_idx + 1}"
                if not explicit_cell_ref and self._is_fast_blank_unreferenced_cell(cell_elem, cell_ref, hyperlinks, comments, merge_refs):
                    continue
                merge_span = merges.get((row_idx, col_idx))
                if self._is_empty_unreferenced_cell(cell_elem, cell_ref, hyperlinks, comments, merge_span):
                    continue
                cell_children = self._cell_children(cell_elem)
                if self._is_blank_unreferenced_cell(cell_children, cell_ref, hyperlinks, comments, merge_span):
                    continue
                self._capture_shared_formula(cell_elem, shared_formulas, cell_children)
                cell_text = self._commented_cell_text(
                    self._linked_cell_text(
                        self._cell_text(cell_elem, shared_strings, styles, shared_formulas, cell_children),
                        hyperlinks.get(cell_ref),
                    ),
                    comments.get(cell_ref),
                )
                if not cell_text and not merge_span:
                    continue
                if not cell_text and merge_span == (0, 0):
                    continue
                max_col = max(max_col, col_idx)
                provenance = Provenance(
                    source_format="xlsx",
                    sheet=sheet_name,
                    cell=cell_ref,
                    path=sheet_path,
                )
                cell = Cell(
                    paragraphs=[
                        Paragraph(
                            runs=[self._cell_run(cell_elem, cell_text, provenance)],
                            provenance=provenance,
                        )
                    ],
                    provenance=provenance,
                )
                if merge_span:
                    row_span, col_span = merge_span
                    cell.row_span = row_span
                    cell.col_span = col_span
                    max_col = max(max_col, col_idx + max(col_span, 1) - 1)
                by_col[col_idx] = cell
            if by_col:
                max_row = max(max_row, row_idx)
                row_maps[row_idx] = by_col

        # Comments are related sheet content, even when sheetData has neither
        # a <c> nor a <row> for their coordinates. Existing cells already carry
        # their annotation; fill only the missing ones, preserving merge spans.
        comment_cells = []
        for cell_ref, comment in comments.items():
            coordinates = self._validated_cell_coordinates(_bounded_diagnostic_path(cell_ref))
            if coordinates is None:
                continue
            row_idx, col_idx = coordinates
            if col_idx in row_maps.get(row_idx, {}):
                continue
            comment_cells.append((row_idx, col_idx, cell_ref, comment))
            max_row = max(max_row, row_idx)
            merge_span = merges.get((row_idx, col_idx), (1, 1))
            max_col = max(max_col, col_idx + max(merge_span[1], 1) - 1)

        rows = []
        if max_row >= 0 and max_col >= 0 and (max_row + 1) * (max_col + 1) > MAX_DENSE_TABLE_CELLS:
            self._errors.append(
                "ERR: XLSX dense cell limit exceeded: "
                f"{(max_row + 1) * (max_col + 1)} > {MAX_DENSE_TABLE_CELLS}"
            )
            return Table()
        # Check the dense grid before allocating the missing cells or rows.
        for row_idx, col_idx, cell_ref, comment in comment_cells:
            provenance = Provenance(
                source_format="xlsx", sheet=sheet_name, cell=cell_ref, path=sheet_path,
            )
            cell = self._empty_or_merged_cell(merges, row_idx, col_idx)
            cell_text = self._commented_cell_text(
                self._linked_cell_text("", hyperlinks.get(cell_ref)), comment,
            )
            cell.paragraphs = [Paragraph(
                runs=[TextRun(text=cell_text, provenance=provenance)],
                provenance=provenance,
            )]
            cell.provenance = provenance
            row_maps.setdefault(row_idx, {})[col_idx] = cell
        for row_idx in range(max_row + 1):
            by_col = row_maps.get(row_idx, {})
            cells = [
                by_col[col_idx] if col_idx in by_col else self._empty_or_merged_cell(merges, row_idx, col_idx)
                for col_idx in range(max_col + 1)
            ]
            if cells:
                rows.append(cells)
        return Table(rows=rows)

    def _read_large_sheet_table(
        self,
        package: OOXMLPackage,
        sheet_path: str,
        sheet_name: str,
        shared_strings: List[str],
        styles: List[str],
    ) -> Table:
        rows = []
        max_col = -1
        cell_count = 0
        shared_formulas = {}
        truncation_error = ""
        with package.open_part(sheet_path) as stream:
            context = _sheet_rows(stream, self._errors, sheet_path)
            for _, row_elem in context:
                row_cells = {}
                next_col_idx = 0
                row_index = self._sheet_row_index(row_elem, len(rows))
                if row_index is None:
                    row_elem.clear()
                    continue
                for cell_elem in row_elem:
                    if _local_name(cell_elem) != "c":
                        continue
                    explicit_cell_ref = cell_elem.get("r", "")
                    if explicit_cell_ref:
                        coordinates = self._validated_cell_coordinates(explicit_cell_ref)
                        if coordinates is None:
                            continue
                        explicit_row_idx, col_idx = coordinates
                        if explicit_row_idx != row_index:
                            self._errors.append(
                                "ERR: XLSX cell reference row does not match its row: "
                                f"{explicit_cell_ref}"
                            )
                            continue
                    else:
                        col_idx = next_col_idx
                    next_col_idx = col_idx + 1
                    if col_idx >= MAX_EXCEL_COLUMNS:
                        if col_idx == MAX_EXCEL_COLUMNS:
                            self._errors.append(f"ERR: XLSX implicit column out of bounds: row {row_index + 1}")
                        continue
                    cell_children = self._cell_children(cell_elem)
                    if "v" not in cell_children and "f" not in cell_children and "is" not in cell_children:
                        continue
                    self._capture_shared_formula(cell_elem, shared_formulas, cell_children)
                    cell_text = self._cell_text(cell_elem, shared_strings, styles, shared_formulas, cell_children)
                    if not cell_text:
                        continue
                    if len(rows) >= STREAMING_ROW_LIMIT:
                        truncation_error = (
                            "ERR: XLSX streaming row limit exceeded: "
                            f"more than {STREAMING_ROW_LIMIT} rows"
                        )
                        break
                    if cell_count >= STREAMING_CELL_LIMIT:
                        truncation_error = (
                            "ERR: XLSX streaming cell limit exceeded: "
                            f"more than {STREAMING_CELL_LIMIT} cells"
                        )
                        break
                    cell_ref = explicit_cell_ref or f"{_column_name(col_idx)}{row_index + 1}"
                    provenance = Provenance(
                        source_format="xlsx",
                        sheet=sheet_name,
                        cell=cell_ref,
                        path=sheet_path,
                    )
                    row_cells[col_idx] = Cell(
                        paragraphs=[
                            Paragraph(
                                runs=[self._cell_run(cell_elem, cell_text, provenance)],
                                provenance=provenance,
                            )
                        ],
                        provenance=provenance,
                    )
                    max_col = max(max_col, col_idx)
                    cell_count += 1
                if truncation_error:
                    if row_cells:
                        rows.append(row_cells)
                        dense_area = len(rows) * (max_col + 1)
                        if dense_area > MAX_DENSE_TABLE_CELLS:
                            self._errors.append(
                                "ERR: XLSX streaming dense cell limit exceeded: "
                                f"{dense_area} > {MAX_DENSE_TABLE_CELLS}"
                            )
                            return Table()
                    row_elem.clear()
                    break
                if row_cells:
                    rows.append(row_cells)
                    dense_area = len(rows) * (max_col + 1)
                    if dense_area > MAX_DENSE_TABLE_CELLS:
                        self._errors.append(
                            "ERR: XLSX streaming dense cell limit exceeded: "
                            f"{dense_area} > {MAX_DENSE_TABLE_CELLS}"
                        )
                        return Table()
                row_elem.clear()

        if truncation_error and truncation_error not in self._errors:
            self._errors.append(truncation_error)

        if max_col < 0:
            return Table()
        dense_area = len(rows) * (max_col + 1)
        if dense_area > MAX_DENSE_TABLE_CELLS:
            self._errors.append(
                "ERR: XLSX streaming dense cell limit exceeded: "
                f"{dense_area} > {MAX_DENSE_TABLE_CELLS}"
            )
            return Table()
        return Table(
            rows=[
                [row_map[col_idx] if col_idx in row_map else Cell() for col_idx in range(max_col + 1)]
                for row_map in rows
            ]
        )

    def _read_sheet_drawings(self, package: OOXMLPackage, sheet_root, sheet_path: str, sheet_name: str) -> List[object]:
        relationships = self._read_sheet_relationships(package, sheet_path, resolve_internal=True)
        elements = []
        seen = set()
        for drawing in sheet_root.findall("s:drawing", namespaces=_namespaces(sheet_root)):
            drawing_path = relationships.get(_rel_attr(drawing, "id"), "")
            if not drawing_path or drawing_path in seen or not package.exists(drawing_path):
                continue
            seen.add(drawing_path)
            try:
                elements.extend(self._read_drawing_part(package, drawing_path, sheet_name))
            except (etree.XMLSyntaxError, ValueError) as exc:
                self._errors.append(f"ERR: XLSX drawing XML parse failed: {drawing_path}: {exc}")
        for legacy_drawing in sheet_root.findall("s:legacyDrawing", namespaces=_namespaces(sheet_root)):
            vml_path = relationships.get(_rel_attr(legacy_drawing, "id"), "")
            if not vml_path or vml_path in seen or not package.exists(vml_path):
                continue
            seen.add(vml_path)
            try:
                elements.extend(self._read_vml_drawing_part(package, vml_path, sheet_name))
            except (etree.XMLSyntaxError, ValueError) as exc:
                self._errors.append(f"ERR: XLSX VML XML parse failed: {vml_path}: {exc}")
        self._record_sheet_embedded_assets(package, sheet_root, sheet_path, sheet_name)
        pending = getattr(self, "_pending_images", None)
        if pending:
            elements.extend(pending)
            self._pending_images = []
        return elements

    def _read_vml_drawing_part(self, package: OOXMLPackage, vml_path: str, sheet_name: str) -> List[Paragraph]:
        try:
            root = package.read_xml_part(vml_path)
        except etree.XMLSyntaxError:
            root = etree.vml_fromstring(etree.sanitize_dtd(package.read_part(vml_path)))
        relationships = self._read_part_relationships(package, vml_path)
        paragraphs = []
        for image_data in root.findall(".//v:imagedata", namespaces=NS):
            rel_id = _attr(image_data, O_NS, "relid")
            target = relationships.get(rel_id, "")
            if not target:
                continue
            label = _attr(image_data, O_NS, "title") or image_data.get("title", "") or "image"
            self._record_image_asset(rel_id, target, label, sheet_name)
            paragraphs.append(self._drawing_paragraph(f"![{label}]({target})", sheet_name, vml_path))
        return paragraphs

    def _record_sheet_embedded_assets(self, package: OOXMLPackage, sheet_root, sheet_path: str, sheet_name: str):
        rels_path = self._relationships_path(sheet_path)
        if not package.exists(rels_path):
            return
        embedded_rel_ids = {
            _rel_attr(ole_object, "id")
            for ole_object in sheet_root.findall(".//s:oleObject", namespaces=_namespaces(sheet_root))
            if _rel_attr(ole_object, "id")
        }
        if not embedded_rel_ids:
            return
        try:
            root = package.read_xml_part(rels_path)
        except (etree.XMLSyntaxError, ValueError, zipfile.BadZipFile) as exc:
            warning = f"ERR: XLSX sheet relationships XML parse failed: {rels_path}: {exc}"
            if warning not in self._errors:
                self._errors.append(warning)
            return {}
        sheet_dir = posixpath.dirname(sheet_path)
        for rel in root.findall("rel:Relationship", namespaces=NS):
            rel_id = rel.get("Id", "")
            rel_type = rel.get("Type", "")
            target = rel.get("Target", "")
            if rel_id not in embedded_rel_ids or not rel_type.endswith("/oleObject") or not target:
                continue
            self._record_embedded_asset(rel_id, _resolve_target(sheet_dir, target), rel_type, sheet_name)

    def _read_drawing_part(self, package: OOXMLPackage, drawing_path: str, sheet_name: str) -> List[object]:
        root = package.read_xml_part(drawing_path)
        relationships = self._read_part_relationships(package, drawing_path)
        positioned = []
        ordinal = 0
        for anchor in root:
            if anchor.tag not in {"{%s}%s" % (XDR_NS, kind) for kind in ("twoCellAnchor", "oneCellAnchor", "absoluteAnchor")}:
                continue
            row, col = self._anchor_position(anchor)
            for text in self._drawing_texts(anchor):
                positioned.append((row, col, ordinal, self._drawing_paragraph(text, sheet_name, drawing_path)))
                ordinal += 1
            image_reference = self._drawing_image_reference(anchor, relationships, sheet_name)
            if image_reference:
                positioned.append((row, col, ordinal, self._drawing_paragraph(image_reference, sheet_name, drawing_path)))
                ordinal += 1
            for chart_elem in chart_drawing_references(anchor):
                for element in self._parse_chart(chart_elem, package, relationships, sheet_name):
                    positioned.append((row, col, ordinal, element))
                    ordinal += 1
        return [item[-1] for item in sorted(positioned, key=lambda item: item[:3])]

    def _read_part_relationships(self, package: OOXMLPackage, part_path: str) -> Dict[str, str]:
        part_dir = posixpath.dirname(part_path)
        rels_path = self._relationships_path(part_path)
        if not package.exists(rels_path):
            return {}
        root = package.read_xml_part(rels_path)
        relationships = {}
        for rel in root.findall("rel:Relationship", namespaces=NS):
            rel_id = rel.get("Id", "")
            target = rel.get("Target", "")
            if rel_id and target:
                relationships[rel_id] = _resolve_target(part_dir, target)
        return relationships

    def _relationships_path(self, part_path: str) -> str:
        part_dir = posixpath.dirname(part_path)
        return f"{part_dir}/_rels/{posixpath.basename(part_path)}.rels"

    def _anchor_position(self, anchor) -> Tuple[int, int]:
        marker = anchor.find("xdr:from", namespaces=NS)
        if marker is None:
            return (0, 0)
        return (
            self._int_child(marker, "xdr:row"),
            self._int_child(marker, "xdr:col"),
        )

    def _int_child(self, elem, path: str) -> int:
        child = elem.find(path, namespaces=NS)
        try:
            return int(child.text or "0") if child is not None else 0
        except ValueError:
            return 0

    def _drawing_texts(self, anchor) -> List[str]:
        texts = []
        parents = etree.parent_map(anchor)
        for tx_body in anchor.findall(".//xdr:txBody", namespaces=NS):
            if not self._selected_chart_branch(tx_body, parents):
                continue
            paragraph_texts = []
            for p_elem in tx_body.findall("a:p", namespaces=NS):
                text = "".join(node.text or "" for node in p_elem.findall(".//a:t", namespaces=NS)).strip()
                if text:
                    paragraph_texts.append(text)
            if paragraph_texts:
                texts.append("\n".join(paragraph_texts))
        return texts

    @staticmethod
    def _selected_chart_branch(node, parents) -> bool:
        """차트를 지원하는 AlternateContent의 비선택 갈래는 설명에도 넣지 않는다."""
        from .charts import MC_NS, _alternate_branch
        branch = node
        while parents.get(branch) is not None:
            parent = parents[branch]
            if parent.tag == "{%s}AlternateContent" % MC_NS:
                selected = _alternate_branch(
                    parent, lambda item: next(chart_drawing_references(item), None) is not None,
                )
                if selected is not None and selected is not branch:
                    return False
            branch = parent
        return True

    def _drawing_image_reference(self, anchor, relationships: Dict[str, str], sheet_name: str) -> str:
        parents = etree.parent_map(anchor)
        blip = next((item for item in anchor.iterfind(".//a:blip", namespaces=NS)
                     if self._selected_chart_branch(item, parents)), None)
        if blip is None:
            return ""
        rel_id = _rel_attr(blip, "embed")
        target = relationships.get(rel_id, "")
        if not target:
            return ""
        label = self._drawing_label(anchor)
        self._record_image_asset(rel_id, target, label, sheet_name)
        return f"![{label or 'image'}]({target})"

    def _record_image_asset(self, rel_id: str, target: str, label: str, sheet_name: str):
        if not rel_id or not target:
            return
        key = ("image", target)
        if key in getattr(self, "_image_asset_ids", set()):
            return
        if getattr(self, "_image_asset_count", 0) >= MAX_IMAGE_ASSET_REFS:
            if not getattr(self, "_image_asset_limit_reported", False):
                self._errors.append(
                    "WARN: XLSX image asset reference limit exceeded "
                    f"({MAX_IMAGE_ASSET_REFS})"
                )
                self._image_asset_limit_reported = True
            return
        package = getattr(self, "_package", None)
        missing = package is not None and not package.exists(target)
        self._image_asset_ids.add(key)
        self._image_asset_count = getattr(self, "_image_asset_count", 0) + 1
        assets = getattr(self, "_assets", None)
        if assets is None:
            assets = []
            self._assets = assets
        assets.append(
            AssetRef(
                id=rel_id,
                source_path=target,
                filename=posixpath.basename(target),
                content_type=self._image_content_type(target),
                metadata={
                    "kind": "image",
                    "label": label,
                    "missing": missing,
                    "source_format": "xlsx",
                    "sheet": sheet_name,
                },
            )
        )
        if missing:
            warning = (
                "WARN: XLSX image part not found: "
                f"{_bounded_diagnostic_path(target)}"
            )
            if warning not in self._errors:
                self._errors.append(warning)
        else:
            self._extract_image_element(target, label, sheet_name)

    def _extract_image_element(self, target: str, label: str, sheet_name: str):
        """임베드 이미지 바이트를 읽어 Image 요소로 대기열에 넣는다 (OCR 용)."""
        from ..model.image import Image
        max_total = 100 * 1024 * 1024
        if getattr(self, "_image_bytes_total", 0) >= max_total:
            return
        package = getattr(self, "_package", None)
        if package is None:
            return
        try:
            data = package.read_part(target)
        except Exception:
            return
        if not data:
            return
        self._image_bytes_total = getattr(self, "_image_bytes_total", 0) + len(data)
        ext = posixpath.splitext(target)[1].lstrip(".").lower()
        if not hasattr(self, "_pending_images"):
            self._pending_images = []
        self._pending_images.append(
            Image(
                filename=posixpath.basename(target),
                image_data=data,
                alt_text=label,
                image_format=ext,
                provenance=Provenance(source_format="xlsx", sheet=sheet_name, path=target),
            )
        )

    def _record_embedded_asset(self, rel_id: str, target: str, rel_type: str, sheet_name: str):
        if not rel_id or not target:
            return
        key = ("embedded", rel_id, target)
        if key in getattr(self, "_image_asset_ids", set()):
            return
        package = getattr(self, "_package", None)
        if package is not None and not package.exists(target):
            return
        self._image_asset_ids.add(key)
        assets = getattr(self, "_assets", None)
        if assets is None:
            assets = []
            self._assets = assets
        assets.append(
            AssetRef(
                id=rel_id,
                source_path=target,
                filename=posixpath.basename(target),
                content_type=self._embedded_content_type(target, rel_type),
                metadata={
                    "kind": "embedded",
                    "relationship_type": rel_type.rsplit("/", 1)[-1],
                    "source_format": "xlsx",
                    "sheet": sheet_name,
                },
            )
        )

    def _image_content_type(self, target: str) -> str:
        extension = posixpath.splitext(target.lower())[1]
        return {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
            ".tif": "image/tiff",
            ".tiff": "image/tiff",
            ".emf": "image/x-emf",
            ".wmf": "image/x-wmf",
        }.get(extension, "application/octet-stream")

    def _embedded_content_type(self, target: str, rel_type: str) -> str:
        if rel_type.endswith("/oleObject"):
            return "application/vnd.openxmlformats-officedocument.oleObject"
        extension = posixpath.splitext(target.lower())[1]
        return {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".doc": "application/msword",
            ".ppt": "application/vnd.ms-powerpoint",
            ".xls": "application/vnd.ms-excel",
        }.get(extension, "application/octet-stream")

    def _drawing_label(self, anchor) -> str:
        c_nv_pr = anchor.find(".//xdr:cNvPr", namespaces=NS)
        if c_nv_pr is None:
            return ""
        return " ".join(
            part
            for part in (c_nv_pr.get("descr", ""), c_nv_pr.get("name", ""))
            if part
        ).strip()

    def _drawing_paragraph(self, text: str, sheet_name: str, drawing_path: str) -> Paragraph:
        return Paragraph(
            runs=[TextRun(text=text)],
            provenance=Provenance(source_format="xlsx", sheet=sheet_name, path=drawing_path),
        )

    def _parse_chart(self, chart_elem, package: OOXMLPackage, relationships: Dict[str, str], sheet_name: str) -> List[object]:
        chart_path = relationships.get(_rel_attr(chart_elem, "id"), "")
        if not chart_path or not package.exists(chart_path):
            return []
        try:
            chart_root = normalize_chart(package.read_xml_part(chart_path), self._errors)
            hydrate_chart_references(chart_root, package, chart_path, self._errors, self._chart_resolver)
            table = self._chart_series_table(chart_root)
            table.provenance = Provenance(source_format="xlsx", sheet=sheet_name, path=chart_path)
            return chart_elements(
                chart_root,
                table,
                lambda text: self._drawing_paragraph(text, sheet_name, chart_path),
            )
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, etree.XMLSyntaxError) as exc:
            self._errors.append("WARN: XLSX chart could not be read: " + str(exc)[:256])
            return []

    def _chart_series_table(self, chart_root) -> Table:
        parents = etree.parent_map(chart_root)
        if not hasattr(self, "_chart_series_remaining"):
            self._chart_series_remaining = MAX_CHART_SERIES
            self._chart_points_remaining = MAX_CHART_POINTS
            self._chart_output_cells_remaining = MAX_CHART_OUTPUT_CELLS

        if self._chart_output_cells_remaining <= 0:
            self._record_chart_limit_error("output cell", 1, 0)
            return Table()

        series_elements = chart_series(chart_root)
        series_count = len(series_elements)
        if series_count > self._chart_series_remaining:
            self._record_chart_limit_error(
                "series",
                series_count,
                self._chart_series_remaining,
            )
            self._chart_series_remaining = 0
            return Table()

        point_count = sum(
            1
            for series in series_elements
            for _ in series.iterfind(".//c:pt", namespaces=NS)
        )
        if point_count > self._chart_points_remaining:
            self._record_chart_limit_error(
                "point",
                point_count,
                self._chart_points_remaining,
            )
            self._chart_points_remaining = 0
            return Table()

        self._chart_series_remaining -= series_count
        self._chart_points_remaining -= point_count

        series_items = []
        implicit_x = []
        sizes = []
        xy_flags = []
        xy = False
        for series in series_elements:
            has_x_values = series.find("c:xVal", namespaces=NS) is not None
            xy_flags.append(is_xy_series(series, parents))
            xy = xy or xy_flags[-1]
            implicit_x.append(not has_x_values and series.find("c:cat", namespaces=NS) is None)
            series_name = self._chart_series_name(series)
            categories = self._chart_points(series, "c:cat", chart_root) or self._chart_points(series, "c:xVal", chart_root)
            values = self._chart_points(series, "c:val", chart_root) or self._chart_points(series, "c:yVal", chart_root)
            series_items.append((series_name, categories, values))
            sizes.append(self._chart_points(series, "c:bubbleSize", chart_root))
        if not series_items or not any(values for _, _, values in series_items):
            return Table()

        long_rows = mixed_series_rows(series_items, xy_flags, sizes, implicit_x)
        if long_rows is None:
            long_rows = bubble_series_rows(series_items, sizes, implicit_x)
        if long_rows is None:
            long_rows = xy_series_rows(series_items, xy, implicit_x)
        if long_rows is not None:
            if not self._reserve_chart_output_cells(len(long_rows[0]) * len(long_rows)):
                return Table()
            return text_table(long_rows)

        category_labels = {}
        indexes = set()
        for _, categories, values in series_items:
            indexes.update(categories)
            indexes.update(values)
            for index, category in categories.items():
                category_labels.setdefault(index, category)

        if not indexes or not any(values for _, _, values in series_items):
            return Table()

        if not self._reserve_chart_output_cells((len(series_items) + 1) * (len(indexes) + 1)):
            return Table()

        rows = [
            [
                Cell(paragraphs=[Paragraph(runs=[TextRun(text="Category")])]),
                *[
                    Cell(paragraphs=[Paragraph(runs=[TextRun(text=series_name or f"Series {index + 1}")])])
                    for index, (series_name, _, _) in enumerate(series_items)
                ],
            ]
        ]
        for point_index in sorted(indexes):
            rows.append(
                [
                    Cell(paragraphs=[Paragraph(runs=[TextRun(text=category_labels.get(point_index, str(point_index)))] )]),
                    *[
                        Cell(paragraphs=[Paragraph(runs=[TextRun(text=values.get(point_index, ""))])])
                        for _, _, values in series_items
                    ],
                ]
            )
        return Table(rows=rows)

    def _reserve_chart_output_cells(self, count: int) -> bool:
        if count > self._chart_output_cells_remaining:
            self._record_chart_limit_error(
                "output cell",
                count,
                self._chart_output_cells_remaining,
            )
            self._chart_output_cells_remaining = 0
            return False
        self._chart_output_cells_remaining -= count
        return True

    def _record_chart_limit_error(self, kind: str, actual: int, remaining: int) -> None:
        error = (
            f"ERR: XLSX chart {kind} budget exceeded: "
            f"{actual} > {remaining} remaining"
        )
        if error not in self._errors:
            self._errors.append(error)

    def _chart_series_name(self, series) -> str:
        tx = series.find("c:tx", namespaces=NS)
        return self._chart_text(tx) if tx is not None else ""

    def _chart_text(self, elem) -> str:
        text = " ".join(
            node.text or ""
            for node in elem.findall(".//a:t", namespaces=NS)
            if node.text
        ).strip()
        if text:
            return text
        return " ".join(
            node.text or ""
            for node in elem.findall(".//c:v", namespaces=NS)
            if node.text
        ).strip()

    def _chart_points(self, series, parent_path: str, chart_root=None) -> Dict[int, str]:
        points = {}
        parent = series.find(parent_path, namespaces=NS)
        if parent is None:
            return points
        levels = parent.findall(".//c:multiLvlStrCache/c:lvl", namespaces=NS)
        if levels:
            level_points = [self._chart_points(level, ".") for level in levels]
            for index in sorted(set(index for mapping in level_points for index in mapping)):
                points[index] = " / ".join(mapping[index] for mapping in reversed(level_points) if mapping.get(index))
            return points
        format_point = chart_point_formatter(parent, chart_root)
        for point in parent.findall(".//c:pt", namespaces=NS):
            raw_index = point.get("idx")
            if (
                raw_index is None
                or not raw_index.isascii()
                or not raw_index.isdigit()
                or len(raw_index) > 10
            ):
                self._record_invalid_chart_point_index()
                continue
            index = int(raw_index)
            if index > MAX_OOXML_UNSIGNED_INT:
                self._record_invalid_chart_point_index()
                continue
            value = "".join(node.text or "" for node in point.findall("c:v", namespaces=NS)).strip()
            if value:
                points[index] = format_point(point, value)
        return points

    def _record_invalid_chart_point_index(self) -> None:
        error = "ERR: XLSX chart point index is invalid"
        if error not in self._errors:
            self._errors.append(error)

    def _cell_children(self, cell_elem) -> Dict[str, object]:
        children = {}
        for child in cell_elem:
            children.setdefault(_local_name(child), child)
        return children

    def _merge_refs(self, merges: Dict[Tuple[int, int], Tuple[int, int]]) -> set:
        return {f"{_column_name(col_idx)}{row_idx + 1}" for row_idx, col_idx in merges}

    def _is_fast_blank_unreferenced_cell(self, cell_elem, cell_ref: str, hyperlinks, comments, merge_refs) -> bool:
        if len(cell_elem) != 0:
            return False
        return not hyperlinks.get(cell_ref) and not comments.get(cell_ref) and cell_ref not in merge_refs

    def _is_empty_unreferenced_cell(self, cell_elem, cell_ref: str, hyperlinks, comments, merge_span) -> bool:
        if len(cell_elem) != 0:
            return False
        if hyperlinks.get(cell_ref) or comments.get(cell_ref):
            return False
        return not merge_span or merge_span == (0, 0)

    def _capture_shared_formula(self, cell_elem, shared_formulas: Dict[str, Tuple[str, str]], cell_children=None):
        formula = (cell_children or self._cell_children(cell_elem)).get("f")
        if formula is None or formula.get("t", "") != "shared":
            return
        shared_index = formula.get("si", "")
        if shared_index and formula.text:
            shared_formulas[shared_index] = (formula.text, cell_elem.get("r", ""))

    def _is_blank_unreferenced_cell(self, cell_children, cell_ref: str, hyperlinks, comments, merge_span) -> bool:
        if "v" in cell_children or "f" in cell_children or "is" in cell_children:
            return False
        if hyperlinks.get(cell_ref) or comments.get(cell_ref):
            return False
        if merge_span and merge_span != (0, 0):
            return False
        return True

    def _sheet_row_index(self, row_elem, fallback: int = 0):
        try:
            row_ref = row_elem.get("r", "")
            if row_ref:
                row_idx = int(row_ref) - 1
                if not 0 <= row_idx < MAX_EXCEL_ROWS:
                    self._errors.append(f"ERR: XLSX row reference out of bounds: {row_ref}")
                    return None
                return row_idx
        except ValueError:
            self._errors.append(f"ERR: XLSX invalid row reference: {row_elem.get('r', '')}")
            return None
        first_cell = row_elem.find("s:c", namespaces=_namespaces(row_elem))
        first_cell_ref = first_cell.get("r", "") if first_cell is not None else ""
        if first_cell_ref:
            coordinates = self._validated_cell_coordinates(first_cell_ref)
            return coordinates[0] if coordinates is not None else None
        if not 0 <= fallback < MAX_EXCEL_ROWS:
            self._errors.append(f"ERR: XLSX inferred row reference out of bounds: {fallback + 1}")
            return None
        return fallback

    def _read_hyperlinks(self, package: OOXMLPackage, root, sheet_path: str) -> Dict[str, Tuple[str, str]]:
        rels = self._read_sheet_relationships(package, sheet_path)
        hyperlinks = {}
        for hyperlink in root.findall("s:hyperlinks/s:hyperlink", namespaces=_namespaces(root)):
            cell_ref = hyperlink.get("ref", "")
            rel_id = _rel_attr(hyperlink, "id")
            display = hyperlink.get("display", "")
            location = hyperlink.get("location", "")
            target = rels.get(rel_id, "")
            if not target and location:
                target = f"#{location}"
            if cell_ref and target:
                refs = self._cell_refs_in_range(cell_ref, "hyperlink")
                if refs is None:
                    break
                for ref in refs:
                    hyperlinks[ref] = (display, target)
        return hyperlinks

    def _cell_refs_in_range(self, cell_ref: str, context: str = "range") -> Optional[List[str]]:
        if ":" not in cell_ref:
            if self._validated_cell_coordinates(cell_ref) is None:
                return []
            if not self._reserve_range_cells(1, context, cell_ref):
                return None
            return [cell_ref]
        start_ref, end_ref = cell_ref.split(":", 1)
        start = self._validated_cell_coordinates(start_ref)
        end = self._validated_cell_coordinates(end_ref)
        if start is None or end is None:
            return []
        start_row, start_col = start
        end_row, end_col = end
        row_start, row_end = sorted((start_row, end_row))
        col_start, col_end = sorted((start_col, end_col))
        area = (row_end - row_start + 1) * (col_end - col_start + 1)
        if area > MAX_RANGE_CELLS:
            self._errors.append(
                f"ERR: XLSX range limit exceeded for {cell_ref}: {area} > {MAX_RANGE_CELLS}"
            )
            return None
        if not self._reserve_range_cells(area, context, cell_ref):
            return None
        refs = []
        for row_idx in range(row_start, row_end + 1):
            for col_idx in range(col_start, col_end + 1):
                refs.append(f"{_column_name(col_idx)}{row_idx + 1}")
        return refs

    def _reserve_range_cells(self, area: int, context: str, cell_ref: str) -> bool:
        if getattr(self, "_sheet_range_budget_exhausted", False):
            return False
        if getattr(self, "_document_range_budget_exhausted", False):
            return False

        sheet_used = getattr(self, "_sheet_range_cells_used", 0)
        document_used = getattr(self, "_document_range_cells_used", 0)
        if sheet_used + area > MAX_RANGE_CELLS:
            self._errors.append(
                "ERR: XLSX cumulative sheet range limit exceeded for "
                f"{context} {cell_ref}: {sheet_used + area} > {MAX_RANGE_CELLS}"
            )
            self._sheet_range_budget_exhausted = True
            return False
        if document_used + area > MAX_RANGE_CELLS:
            self._errors.append(
                "ERR: XLSX cumulative document range limit exceeded for "
                f"{context} {cell_ref}: {document_used + area} > {MAX_RANGE_CELLS}"
            )
            self._document_range_budget_exhausted = True
            return False

        self._sheet_range_cells_used = sheet_used + area
        self._document_range_cells_used = document_used + area
        return True

    def _validated_cell_coordinates(self, cell_ref: str):
        match = _CELL_REFERENCE.fullmatch(cell_ref or "")
        if not match:
            self._errors.append(f"ERR: XLSX invalid cell reference: {cell_ref}")
            return None
        col_idx = _column_index(match.group(1))
        row_idx = int(match.group(2)) - 1
        if row_idx >= MAX_EXCEL_ROWS or col_idx >= MAX_EXCEL_COLUMNS:
            self._errors.append(f"ERR: XLSX cell reference out of bounds: {cell_ref}")
            return None
        return row_idx, col_idx

    def _read_sheet_relationships(self, package: OOXMLPackage, sheet_path: str, resolve_internal: bool = False) -> Dict[str, str]:
        sheet_dir = posixpath.dirname(sheet_path)
        rels_path = f"{sheet_dir}/_rels/{posixpath.basename(sheet_path)}.rels"
        if not package.exists(rels_path):
            return {}
        try:
            root = package.read_xml_part(rels_path)
        except (etree.XMLSyntaxError, ValueError, zipfile.BadZipFile) as exc:
            warning = f"ERR: XLSX sheet relationships XML parse failed: {rels_path}: {exc}"
            if warning not in self._errors:
                self._errors.append(warning)
            return {}
        relationships = {}
        for rel in root.findall("rel:Relationship", namespaces=NS):
            rel_id = rel.get("Id", "")
            target = rel.get("Target", "")
            if rel_id and target:
                relationships[rel_id] = _resolve_target(sheet_dir, target) if resolve_internal else target
        return relationships

    def _read_comments(self, package: OOXMLPackage, sheet_path: str) -> Dict[str, str]:
        sheet_dir = posixpath.dirname(sheet_path)
        rels_path = f"{sheet_dir}/_rels/{posixpath.basename(sheet_path)}.rels"
        if not package.exists(rels_path):
            return {}
        try:
            rels_root = package.read_xml_part(rels_path)
        except (etree.XMLSyntaxError, ValueError, zipfile.BadZipFile) as exc:
            warning = f"ERR: XLSX sheet relationships XML parse failed: {rels_path}: {exc}"
            if warning not in self._errors:
                self._errors.append(warning)
            return {}
        comments_path = ""
        for rel in rels_root.findall("rel:Relationship", namespaces=NS):
            if rel.get("Type", "").endswith("/comments") and rel.get("Target"):
                comments_path = _resolve_target(sheet_dir, rel.get("Target", ""))
                break
        if not comments_path or not package.exists(comments_path):
            return {}

        try:
            root = package.read_xml_part(comments_path)
        except (etree.XMLSyntaxError, ValueError, zipfile.BadZipFile) as exc:
            self._errors.append(f"ERR: XLSX comments XML parse failed: {comments_path}: {exc}")
            return {}
        authors = [
            author.text or ""
            for author in root.findall("s:authors/s:author", namespaces=_namespaces(root))
        ]
        comments = {}
        for comment in root.findall("s:commentList/s:comment", namespaces=_namespaces(root)):
            cell_ref = comment.get("ref", "")
            text = self._text_runs(comment.find("s:text", namespaces=_namespaces(comment))).strip()
            if not cell_ref or not text:
                continue
            author = self._comment_author(comment, authors)
            comments[cell_ref] = f"{author}: {text}" if author else text
        return comments

    def _comment_author(self, comment, authors: List[str]) -> str:
        try:
            author_index = int(comment.get("authorId", ""))
        except ValueError:
            return ""
        if 0 <= author_index < len(authors):
            return authors[author_index]
        return ""

    def _linked_cell_text(self, text: str, hyperlink) -> str:
        if not hyperlink:
            return text
        display, target = hyperlink
        label = text or display
        return f"{label} <{target}>" if label else target

    def _commented_cell_text(self, text: str, comment: str) -> str:
        if not comment:
            return text
        return f"{text} [comment: {comment}]" if text else f"[comment: {comment}]"

    def _empty_or_merged_cell(self, merges: Dict[Tuple[int, int], Tuple[int, int]], row_idx: int, col_idx: int) -> Cell:
        if (row_idx, col_idx) in merges:
            row_span, col_span = merges[(row_idx, col_idx)]
            return Cell(row_span=row_span, col_span=col_span)
        return Cell()

    def _read_merges(self, root) -> Dict[Tuple[int, int], Tuple[int, int]]:
        merges: Dict[Tuple[int, int], Tuple[int, int]] = {}
        for merge_cell in root.findall("s:mergeCells/s:mergeCell", namespaces=_namespaces(root)):
            ref = merge_cell.get("ref", "")
            if ":" not in ref:
                continue
            start_ref, end_ref = ref.split(":", 1)
            start = self._validated_cell_coordinates(start_ref)
            end = self._validated_cell_coordinates(end_ref)
            if start is None or end is None:
                continue
            start_row, start_col = start
            end_row, end_col = end
            if end_row < start_row or end_col < start_col:
                self._errors.append(f"ERR: XLSX invalid merge range: {ref}")
                continue
            row_span = max(end_row - start_row + 1, 1)
            col_span = max(end_col - start_col + 1, 1)
            area = row_span * col_span
            if area > MAX_RANGE_CELLS:
                self._errors.append(
                    f"ERR: XLSX range limit exceeded for {ref}: {area} > {MAX_RANGE_CELLS}"
                )
                break
            if not self._reserve_range_cells(area, "merged cells", ref):
                break
            merges[(start_row, start_col)] = (row_span, col_span)
            for row_idx in range(start_row, end_row + 1):
                for col_idx in range(start_col, end_col + 1):
                    if (row_idx, col_idx) != (start_row, start_col):
                        merges[(row_idx, col_idx)] = (0, 0)
        return merges

    def _read_shared_formulas(self, root) -> Dict[str, Tuple[str, str]]:
        formulas = {}
        for cell_elem in root.findall(".//s:c", namespaces=_namespaces(root)):
            formula = cell_elem.find("s:f", namespaces=_namespaces(cell_elem))
            if formula is None:
                continue
            if formula.get("t", "") != "shared":
                continue
            shared_index = formula.get("si", "")
            if shared_index and formula.text:
                formulas[shared_index] = (formula.text, cell_elem.get("r", ""))
        return formulas

    def _start_cell_text_budget(self, package: OOXMLPackage, sheets) -> None:
        input_bytes = 0
        for part in [path for _, path in sheets] + ["xl/sharedStrings.xml"]:
            try:
                input_bytes += package.part_size(part)
            except (KeyError, ValueError):
                continue
        self._cell_text_remaining = max(MIN_CELL_TEXT_CHARS, CELL_TEXT_CHARS_PER_INPUT_BYTE * input_bytes)
        self._cell_text_limit = self._cell_text_remaining
        self._cell_text_limit_reported = False

    def _cell_text(
        self,
        cell_elem,
        shared_strings: List[str],
        styles: List[str],
        shared_formulas: Dict[str, Tuple[str, str]],
        cell_children=None,
    ) -> str:
        remaining = getattr(self, "_cell_text_remaining", None)
        if remaining == 0 and self._cell_text_limit_reported:
            return ""
        text = self._cell_value_text(cell_elem, shared_strings, styles, shared_formulas, cell_children)
        if remaining is None:
            return text
        if len(text) > remaining:
            text = text[:remaining]
            if not self._cell_text_limit_reported:
                self._cell_text_limit_reported = True
                self._errors.append(
                    "WARN: XLSX cell text limit exceeded "
                    f"({self._cell_text_limit} characters, repeated shared strings); later cell text omitted")
        self._cell_text_remaining = remaining - len(text)
        return text

    def _cell_value_text(
        self,
        cell_elem,
        shared_strings: List[str],
        styles: List[str],
        shared_formulas: Dict[str, Tuple[str, str]],
        cell_children=None,
    ) -> str:
        cell_children = cell_children or self._cell_children(cell_elem)
        cell_type = cell_elem.get("t", "")
        fmt = self._cell_format(cell_elem, styles)
        if cell_type == "s":
            value = self._value_text(cell_elem, cell_children)
            try:
                index = int(value)
                source = shared_strings[index]
                if len(source) > 32767:
                    shown = self._format_text_cell_value(source, fmt)
                else:
                    key = (index, fmt)
                    cache = getattr(self, "_text_format_cache", None)
                    if cache is None:
                        cache = self._text_format_cache = {}
                    if key not in cache:
                        if len(cache) >= 128:
                            cache.clear()
                        cache[key] = self._format_text_cell_value(source, fmt)
                    shown = cache[key]
                return self._with_formula(shown, cell_elem, shared_formulas, cell_children.get("f"))
            except (ValueError, IndexError):
                return ""
        if cell_type == "inlineStr":
            shown = self._format_text_cell_value(self._text_runs(cell_children.get("is")), fmt)
            return self._with_formula(shown, cell_elem, shared_formulas, cell_children.get("f"))
        if cell_type == "b":
            value = self._value_text(cell_elem, cell_children)
            shown = self._format_text_cell_value("TRUE" if value == "1" else "FALSE", fmt)
            return self._with_formula(shown, cell_elem, shared_formulas, cell_children.get("f"))
        if cell_type == "str":
            shown = self._format_text_cell_value(self._value_text(cell_elem, cell_children), fmt)
            return self._with_formula(shown, cell_elem, shared_formulas, cell_children.get("f"))
        if cell_type == "d" and (getattr(self, "_strict_iso_dates", False)
                                 or cell_elem.tag == f"{{{STRICT_S_NS}}}c"):
            return self._with_formula(
                self._format_iso_date(self._value_text(cell_elem, cell_children), fmt),
                cell_elem, shared_formulas, cell_children.get("f"),
            )
        return self._with_formula(
            self._format_cell_value(self._value_text(cell_elem, cell_children), fmt),
            cell_elem,
            shared_formulas,
            cell_children.get("f"),
        )

    def _format_iso_date(self, value: str, fmt: str) -> str:
        # SpreadsheetML t="d" stores an ISO 8601 date, not an Excel serial.
        # Keep the lexical value for General and non-date formats. Date/time
        # formats follow the same display contract as numeric date cells.
        try:
            if len(value) > 64 or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?", value
            ):
                raise ValueError("invalid ISO date")
            # Python 3.9 only accepts 3 or 6 fractional digits. Parse whole
            # seconds separately and keep the fraction for existing rounding.
            fraction = re.search(r"\.([0-9]+)", value)
            fraction_seconds = float("0." + fraction.group(1)) if fraction else 0.0
            whole = value[:fraction.start()] + value[fraction.end():] if fraction else value
            date = datetime.fromisoformat(whole[:-1] + "+00:00" if whole.endswith("Z") else whole)
        except ValueError:
            warning = "WARN: XLSX invalid ISO date: " + value[:80]
            if warning not in self._errors:
                self._errors.append(warning)
            return value
        kind = self._format_metadata(fmt).kind if fmt and len(fmt) <= 255 else ""
        if kind == "date":
            return date.strftime("%Y-%m-%d")
        if kind == "time":
            seconds = date.hour * 3600 + date.minute * 60 + date.second + fraction_seconds
            return self._excel_time(seconds / 86400, include_seconds="ss" in fmt.lower())
        return value

    def _text_runs(self, elem) -> str:
        if elem is None:
            return ""
        return "".join(_node_text(t) for t in elem.findall(".//s:t", namespaces=_namespaces(elem)))

    def _with_formula(self, text: str, cell_elem, shared_formulas: Dict[str, Tuple[str, str]], formula=None) -> str:
        formula_text = _node_text(formula)
        if not formula_text and formula is not None and formula.get("t", "") == "dataTable":
            deleted_first = formula.get('del1') in ('1', 'true')
            deleted_second = formula.get('del2') in ('1', 'true')
            def input_ref(attribute):
                match = re.fullmatch(r'\$?([A-Z]{1,3})\$?([1-9][0-9]{0,6})',
                                     formula.get(attribute, ''))
                if match is None:
                    return ''
                column = 0
                for char in match.group(1):
                    column = column * 26 + ord(char) - 64
                if column > 16384 or int(match.group(2)) > 1048576:
                    return ''
                return '$%s$%s' % match.groups()

            first = input_ref('r1')
            if first and not deleted_first:
                if formula.get('dt2D') in ('1', 'true'):
                    second = input_ref('r2')
                    formula_text = ('TABLE(%s,%s)' % (first, second)
                                    if second and not deleted_second else '')
                elif formula.get('dtr') in ('1', 'true'):
                    formula_text = 'TABLE(%s,)' % first
                else:
                    formula_text = 'TABLE(,%s)' % first
        if not formula_text and formula is not None and formula.get("t", "") == "shared":
            shared_formula = shared_formulas.get(formula.get("si", ""), ("", ""))
            formula_text = self._translate_shared_formula(
                shared_formula[0],
                shared_formula[1],
                cell_elem.get("r", ""),
            )
        if not formula_text:
            return text
        return f"{text} (={formula_text})" if text else f"={formula_text}"

    def _translate_shared_formula(self, formula_text: str, origin_ref: str, cell_ref: str) -> str:
        if not formula_text or not origin_ref or not cell_ref:
            return formula_text
        row_offset = _row_index(cell_ref) - _row_index(origin_ref)
        col_offset = _column_index(cell_ref) - _column_index(origin_ref)

        formula_text = self._translate_whole_column_ranges(formula_text, col_offset)
        formula_text = self._translate_whole_row_ranges(formula_text, row_offset)

        def replace_ref(match) -> str:
            col_absolute, col_name, row_absolute, row_text = match.groups()
            col_idx = _column_index(col_name)
            row_idx = int(row_text) - 1
            if not col_absolute:
                col_idx += col_offset
            if not row_absolute:
                row_idx += row_offset
            return f"{col_absolute}{_column_name(col_idx)}{row_absolute}{max(row_idx + 1, 1)}"

        return re.sub(r"(?<![A-Za-z0-9_])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_])", replace_ref, formula_text)

    def _translate_whole_column_ranges(self, formula_text: str, col_offset: int) -> str:
        if not col_offset:
            return formula_text

        def replace_range(match) -> str:
            start_absolute, start_col, end_absolute, end_col = match.groups()
            start_idx = _column_index(start_col)
            end_idx = _column_index(end_col)
            if not start_absolute:
                start_idx += col_offset
            if not end_absolute:
                end_idx += col_offset
            return f"{start_absolute}{_column_name(start_idx)}:{end_absolute}{_column_name(end_idx)}"

        return re.sub(
            r"(?<![A-Za-z0-9_:$])(\$?)([A-Z]{1,3}):(\$?)([A-Z]{1,3})(?![A-Za-z0-9_:])",
            replace_range,
            formula_text,
        )

    def _translate_whole_row_ranges(self, formula_text: str, row_offset: int) -> str:
        if not row_offset:
            return formula_text

        def replace_range(match) -> str:
            start_absolute, start_row, end_absolute, end_row = match.groups()
            start_idx = int(start_row)
            end_idx = int(end_row)
            if not start_absolute:
                start_idx += row_offset
            if not end_absolute:
                end_idx += row_offset
            return f"{start_absolute}{max(start_idx, 1)}:{end_absolute}{max(end_idx, 1)}"

        return re.sub(
            r"(?<![A-Za-z0-9_:$])(\$?)(\d+):(\$?)(\d+)(?![A-Za-z0-9_:])",
            replace_range,
            formula_text,
        )

    def _cell_format(self, cell_elem, styles: List[str]) -> str:
        raw_style = cell_elem.get("s", "")
        if not raw_style:
            return ""
        try:
            style_index = int(raw_style)
        except ValueError:
            return ""
        if 0 <= style_index < len(styles):
            return styles[style_index]
        return ""

    def _value_text(self, cell_elem, cell_children=None) -> str:
        return _node_text((cell_children or self._cell_children(cell_elem)).get("v"))
