import zipfile
import pytest

from dochan.utils import safe_xml as etree

import dochan.ooxml.xlsx as xlsx_module
from dochan import Dochan
from dochan.batch import batch_convert
from dochan.cli import _cmd_info
from dochan.ooxml.xlsx import XLSXReader
from dochan.output.markdown import to_markdown
from dochan.quality.checker import check_quality


def _write_xlsx(
    path,
    workbook_xml,
    sheet_xmls,
    shared_strings_xml=None,
    workbook_rels_xml=None,
    styles_xml=None,
    extra_parts=None,
):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            workbook_rels_xml
            or """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
            </Relationships>
            """,
        )
        if shared_strings_xml:
            zf.writestr("xl/sharedStrings.xml", shared_strings_xml)
        if styles_xml:
            zf.writestr("xl/styles.xml", styles_xml)
        for name, data in sheet_xmls.items():
            zf.writestr(name, data)
        for name, data in (extra_parts or {}).items():
            zf.writestr(name, data)


@pytest.mark.parametrize('streaming', [False, True])
def test_damaged_sheet_isolated_and_completed_rows_kept(tmp_path, monkeypatch, streaming):
    path = tmp_path / "damaged-sheets.xlsx"
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    workbook = (f'<workbook xmlns="{ns}" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Good" sheetId="1" r:id="rId1"/>'
                '<sheet name="Broken" sheetId="2" r:id="rId2"/></sheets></workbook>')
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
    good = f'<worksheet xmlns="{ns}"><sheetData><row r="1"><c r="A1"><v>7</v></c></row></sheetData></worksheet>'
    broken = (f'<worksheet xmlns="{ns}"><sheetData>'
              '<row r="1"><c r="A1"><v>11</v></c></row>'
              '<row r="2"><c r="A2"><v>12</v></c></row>')
    _write_xlsx(path, workbook, {"xl/worksheets/sheet1.xml": good,
                                 "xl/worksheets/sheet2.xml": broken},
                workbook_rels_xml=rels)
    if streaming:
        monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 1)
    doc = XLSXReader().read(str(path))
    assert [section.provenance.sheet for section in doc.sections] == ["Good", "Broken"]
    assert doc.find_all("table")[0].rows[0][0].text == "7"
    assert doc.find_all("table")[1].rows[0][0].text == "11"
    assert doc.find_all("table")[1].rows[1][0].text == "12"
    assert any(error.startswith("ERR: XLSX sheet XML parse failed: xl/worksheets/sheet2.xml:")
               for error in doc.errors)
    assert not any("package parse failed" in error for error in doc.errors)


@pytest.mark.parametrize("damaged_part", ["rels", "comments"])
def test_damaged_optional_sheet_part_keeps_cells_and_footer(tmp_path, damaged_part):
    path = tmp_path / "optional.xlsx"
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    workbook = (f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships"><sheets>'
                '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
    sheet = (f'<worksheet xmlns="{ns}"><sheetData><row r="1"><c r="A1"><v>7</v></c>'
             '</row></sheetData><headerFooter><oddFooter>Footer</oddFooter></headerFooter></worksheet>')
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/comments" Target="../comments1.xml"/></Relationships>')
    parts = {"xl/worksheets/_rels/sheet1.xml.rels": rels,
             "xl/comments1.xml": f'<comments xmlns="{ns}"/>'}
    parts["xl/worksheets/_rels/sheet1.xml.rels" if damaged_part == "rels" else "xl/comments1.xml"] = "<broken"
    _write_xlsx(path, workbook, {"xl/worksheets/sheet1.xml": sheet}, extra_parts=parts)
    doc = XLSXReader().read(str(path))
    assert doc.find_all("table")[0].rows[0][0].text == "7"
    assert "Footer" in to_markdown(doc)
    assert any("parse failed" in error for error in doc.errors)


def test_crc_damaged_sheet_relationships_keep_cells(tmp_path):
    path = tmp_path / "crc-relationships.xlsx"
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    workbook = (f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships"><sheets>'
                '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
    sheet = (f'<worksheet xmlns="{ns}"><sheetData><row r="1">'
             '<c r="A1"><v>7</v></c></row></sheetData></worksheet>')
    marker = b'crc_target_marker'
    rels = (b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="rId2" Target="' + marker + b'"/></Relationships>')
    _write_xlsx(path, workbook, {"xl/worksheets/sheet1.xml": sheet},
                extra_parts={"xl/worksheets/_rels/sheet1.xml.rels": rels})
    data = path.read_bytes()
    assert data.count(marker) == 1
    path.write_bytes(data.replace(marker, b'crc_target_markeR'))
    doc = XLSXReader().read(str(path))
    assert doc.find_all("table")[0].rows[0][0].text == "7"
    assert any("sheet relationships XML parse failed" in error and "CRC" in error
               for error in doc.errors)


def test_oversized_streaming_sheet_does_not_discard_other_sheet(tmp_path, monkeypatch):
    path = tmp_path / "oversized.xlsx"
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    workbook = (f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships"><sheets>'
                '<sheet name="Good" sheetId="1" r:id="rId1"/>'
                '<sheet name="Large" sheetId="2" r:id="rId2"/></sheets></workbook>')
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
    good = f'<worksheet xmlns="{ns}"><sheetData><row r="1"><c r="A1"><v>7</v></c></row></sheetData></worksheet>'
    large = good + ' ' * 600
    _write_xlsx(path, workbook, {"xl/worksheets/sheet1.xml": good,
                                 "xl/worksheets/sheet2.xml": large}, workbook_rels_xml=rels)
    monkeypatch.setattr(xlsx_module, 'MAX_XML_PART_SIZE', 1)
    monkeypatch.setattr('dochan.ooxml.package.MAX_PART_SIZE', 500)
    doc = XLSXReader().read(str(path))
    assert doc.find_all("table")[0].rows[0][0].text == "7"
    assert [section.provenance.sheet for section in doc.sections] == ["Good", "Large"]
    assert any("ERR: XLSX sheet XML parse failed: xl/worksheets/sheet2.xml:" in error
               for error in doc.errors)


def test_reads_xlsx_shared_strings_as_table(tmp_path):
    path = tmp_path / "simple.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="s"><v>0</v></c>
                  <c r="B1" t="s"><v>1</v></c>
                </row>
                <row r="2">
                  <c r="A2" t="s"><v>2</v></c>
                  <c r="B2"><v>10</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        """
        <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <si><t>Name</t></si>
          <si><t>Value</t></si>
          <si><t>A</t></si>
        </sst>
        """,
    )

    doc = XLSXReader().read(str(path))
    table = doc.sections[0].elements[0]

    assert doc.source_format == "xlsx"
    assert doc.sections[0].provenance.sheet == "Sheet1"
    assert table.row_count == 2
    assert table.col_count == 2
    assert table.rows[0][0].text == "Name"
    assert table.rows[0][1].text == "Value"
    assert table.rows[1][0].text == "A"
    assert table.rows[1][1].text == "10"
    assert table.rows[1][1].provenance.cell == "B2"
    assert table.rows[1][1].paragraphs[0].runs[0].provenance.cell == "B2"


def test_reads_cell_values_when_xml_comments_are_present(tmp_path, monkeypatch):
    path = tmp_path / "commented-cell.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1"><!-- valid OOXML comment --><v>1</v></c></row>
              </sheetData>
            </worksheet>
            """
        },
    )

    document = XLSXReader().read(str(path))
    assert document.find_all("table")[0].rows[0][0].text == "1"

    monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 1)
    streamed_document = XLSXReader().read(str(path))
    assert streamed_document.find_all("table")[0].rows[0][0].text == "1"


def test_reads_large_xlsx_sheet_with_streaming_preview(tmp_path, monkeypatch):
    path = tmp_path / "large-sheet.xlsx"
    rows = "\n".join(
        f"""
        <row r="{row_index}">
          <c r="A{row_index}" t="inlineStr"><is><t>Large row {row_index}</t></is></c>
          <c r="B{row_index}"><v>{row_index}</v></c>
        </row>
        """
        for row_index in range(1, 202)
    )
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Huge" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": f"""
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>{rows}</sheetData>
            </worksheet>
            """
        },
    )
    monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 128)
    monkeypatch.setattr(xlsx_module, "STREAMING_ROW_LIMIT", 200)

    document = XLSXReader().read(str(path))
    markdown = to_markdown(document)

    assert "Large row 1" in markdown
    assert "Large row 200" in markdown
    assert "Large row 201" not in markdown
    assert document.errors == [
        "WARN: XLSX large-sheet preview omits merges, hyperlinks, comments, "
        "headers, footers, drawings, and embedded assets: xl/worksheets/sheet1.xml",
        "ERR: XLSX streaming row limit exceeded: more than 200 rows",
    ]


def test_large_xlsx_streaming_preview_exact_row_limit_is_not_truncated(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "exact-row-limit.xlsx"
    rows = "".join(
        f'<row r="{index}"><c r="A{index}"><v>{index}</v></c></row>'
        for index in range(1, 201)
    )
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Huge" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": f"""
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>{rows}</sheetData>
            </worksheet>
            """,
        },
    )
    monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 1)
    monkeypatch.setattr(xlsx_module, "STREAMING_ROW_LIMIT", 200)

    document = XLSXReader().read(str(path))

    rows = document.find_all("table")[0].rows
    assert len(rows) == 200
    assert rows[0][0].text == "1"
    assert rows[-1][0].text == "200"
    assert not [error for error in document.errors if error.startswith("ERR:")]


def test_large_xlsx_streaming_preview_reports_omitted_cell(tmp_path, monkeypatch):
    path = tmp_path / "cell-limit-exceeded.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Huge" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1">
                <c r="A1"><v>1</v></c>
                <c r="B1"><v>2</v></c>
                <c r="C1"><v>3</v></c>
              </row></sheetData>
            </worksheet>
            """,
        },
    )
    monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 1)
    monkeypatch.setattr(xlsx_module, "STREAMING_CELL_LIMIT", 2)

    document = XLSXReader().read(str(path))
    table = document.find_all("table")[0]

    assert [cell.text for cell in table.rows[0]] == ["1", "2"]
    assert document.errors[-1] == (
        "ERR: XLSX streaming cell limit exceeded: more than 2 cells"
    )


def test_large_xlsx_streaming_preview_exact_cell_limit_is_not_truncated(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "exact-cell-limit.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Huge" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1">
                <c r="A1"><v>1</v></c>
                <c r="B1"><v>2</v></c>
              </row></sheetData>
            </worksheet>
            """,
        },
    )
    monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 1)
    monkeypatch.setattr(xlsx_module, "STREAMING_CELL_LIMIT", 2)

    document = XLSXReader().read(str(path))

    assert [cell.text for cell in document.find_all("table")[0].rows[0]] == [
        "1",
        "2",
    ]
    assert not [error for error in document.errors if error.startswith("ERR:")]


def test_reads_xlsx_shared_strings_with_dtd_entity_bomb_neutralized(tmp_path):
    path = tmp_path / "entity-bomb.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="s"><v>0</v></c></row>
              </sheetData>
            </worksheet>
            """
        },
        """<?xml version="1.0"?>
        <!DOCTYPE lolz [
          <!ENTITY lol "lol">
          <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
          <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
        ]>
        <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <si><t>Test &lol2; Spreadsheet</t></si>
        </sst>
        """,
    )

    doc = XLSXReader().read(str(path))
    table = doc.sections[0].elements[0]

    assert table.rows[0][0].text == "Test  Spreadsheet"


def test_reads_xlsx_package_absolute_sheet_relationship(tmp_path):
    path = tmp_path / "absolute-sheet.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Absolute sheet</t></is></c></row>
              </sheetData>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="/xl/worksheets/sheet1.xml"/>
        </Relationships>
        """,
    )

    doc = XLSXReader().read(str(path))

    assert doc.sections[0].elements[0].rows[0][0].text == "Absolute sheet"


def test_reads_xlsx_backslash_package_entries(tmp_path):
    path = tmp_path / "backslash-entries.xlsx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(
            "xl\\workbook.xml",
            """
            <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheets>
                <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
              </sheets>
            </workbook>
            """,
        )
        zf.writestr(
            "xl\\_rels\\workbook.xml.rels",
            """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Target="/xl/worksheets/sheet1.xml"/>
            </Relationships>
            """,
        )
        zf.writestr(
            "xl\\worksheets\\sheet1.xml",
            """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Backslash package</t></is></c></row>
              </sheetData>
            </worksheet>
            """,
        )

    doc = XLSXReader().read(str(path))

    assert doc.sections[0].elements[0].rows[0][0].text == "Backslash package"


def test_reads_xlsx_workbook_defined_names_as_metadata(tmp_path):
    path = tmp_path / "defined-names.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Data" sheetId="1" r:id="rId1"/>
          </sheets>
          <definedNames>
            <definedName name="SalesRange">Data!$A$1:$B$2</definedName>
            <definedName name="_xlnm.Print_Area" localSheetId="0">Data!$A$1:$B$2</definedName>
          </definedNames>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Revenue</t></is></c></row>
              </sheetData>
            </worksheet>
            """
        },
    )

    doc = XLSXReader().read(str(path))
    markdown = to_markdown(doc)

    assert doc.sections[0].elements[0].text == "Defined name: SalesRange = Data!$A$1:$B$2"
    assert doc.sections[0].elements[1].text == "Defined name: Print_Area = Data!$A$1:$B$2"
    assert "Revenue" in markdown


def test_reads_xlsx_sheet_headers_and_footers(tmp_path):
    path = tmp_path / "headers-footers.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Body</t></is></c></row>
              </sheetData>
              <headerFooter>
                <oddHeader>&amp;L&amp;"Calibri,Regular"&amp;K000000top left&amp;Ctop center&amp;Rtop right</oddHeader>
                <oddFooter>&amp;Lbottom left&amp;Cbottom center&amp;Rbottom right</oddFooter>
              </headerFooter>
            </worksheet>
            """
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "<!-- header: top left | top center | top right -->" in markdown
    assert "| Body |" in markdown
    assert "<!-- footer: bottom left | bottom center | bottom right -->" in markdown


def test_decodes_xlsx_header_footer_literal_ampersands(tmp_path):
    path = tmp_path / "ampersand-header.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData/>
              <headerFooter>
                <oddHeader>&amp;Cone &amp;&amp; two &amp;&amp;&amp;&amp;</oddHeader>
              </headerFooter>
            </worksheet>
            """
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "<!-- header: one & two && -->" in markdown


def test_decodes_xlsx_header_footer_text_after_color_codes(tmp_path):
    path = tmp_path / "color-header.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Sheet1" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData/>
              <headerFooter>
                <oddHeader>&amp;L&amp;K000000bottom left&amp;C&amp;K03+000ArialBlue</oddHeader>
              </headerFooter>
            </worksheet>
            """
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "<!-- header: bottom left | ArialBlue -->" in markdown


def test_reads_strict_xlsx_namespace_shared_strings_as_table(tmp_path):
    path = tmp_path / "strict.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main"
          xmlns:r="http://purl.oclc.org/ooxml/officeDocument/relationships">
          <sheets>
            <sheet name="Strict" sheetId="1" r:id="rId1"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="s"><v>0</v></c>
                  <c r="B1"><v>42</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        """
        <sst xmlns="http://purl.oclc.org/ooxml/spreadsheetml/main">
          <si><t>Strict Label</t></si>
        </sst>
        """,
    )

    doc = XLSXReader().read(str(path))
    table = doc.sections[0].elements[0]

    assert doc.sections[0].provenance.sheet == "Strict"
    assert table.rows[0][0].text == "Strict Label"
    assert table.rows[0][1].text == "42"


def test_reads_xlsx_core_properties_as_markdown_metadata(tmp_path):
    path = tmp_path / "core-props.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Revenue</t></is></c></row></sheetData>
            </worksheet>
            """,
        },
        extra_parts={
            "docProps/core.xml": """
            <cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
              xmlns:dc="http://purl.org/dc/elements/1.1/">
              <dc:title>Financial Workbook</dc:title>
              <dc:creator>Finance Team</dc:creator>
            </cp:coreProperties>
            """,
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert markdown.startswith("# Financial Workbook\n\nAuthor: Finance Team\n\n## Data\n\n| Revenue |")


def test_reads_xlsx_rich_text_shared_and_inline_strings(tmp_path):
    path = tmp_path / "rich-text.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Rich" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="s"><v>0</v></c>
                  <c r="B1" t="inlineStr">
                    <is>
                      <r><t>Inline </t></r>
                      <r><t>Rich</t></r>
                    </is>
                  </c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        """
        <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <si>
            <r><t>Shared </t></r>
            <r><t>Rich</t></r>
          </si>
        </sst>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Shared Rich"
    assert table.rows[0][1].text == "Inline Rich"


def test_reads_multiple_xlsx_sheets_in_order(tmp_path):
    path = tmp_path / "multi.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="First" sheetId="1" r:id="rId1"/>
            <sheet name="Second" sheetId="2" r:id="rId2"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData>
            </worksheet>
            """,
            "xl/worksheets/sheet2.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1"><v>2</v></c></row></sheetData>
            </worksheet>
            """,
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
          <Relationship Id="rId2" Target="worksheets/sheet2.xml"/>
        </Relationships>
        """,
    )

    doc = XLSXReader().read(str(path))

    assert [section.provenance.sheet for section in doc.sections] == ["First", "Second"]
    assert doc.sections[0].elements[0].rows[0][0].text == "1"
    assert doc.sections[1].elements[0].rows[0][0].text == "2"


def test_xlsx_markdown_preserves_multiple_sheet_names(tmp_path):
    path = tmp_path / "multi-sheet-markdown.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            <sheet name="Revenue" sheetId="1" r:id="rId1"/>
            <sheet name="Costs" sheetId="2" r:id="rId2"/>
          </sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>ARR</t></is></c></row></sheetData>
            </worksheet>
            """,
            "xl/worksheets/sheet2.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>COGS</t></is></c></row></sheetData>
            </worksheet>
            """,
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
          <Relationship Id="rId2" Target="worksheets/sheet2.xml"/>
        </Relationships>
        """,
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert markdown == (
        "## Revenue\n\n"
        "| ARR |\n"
        "| --- |\n\n"
        "## Costs\n\n"
        "| COGS |\n"
        "| --- |"
    )


def test_reads_xlsx_drawing_textboxes_and_image_references(tmp_path):
    path = tmp_path / "drawing.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Drawing" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <drawing r:id="rIdDrawing"/>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdDrawing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <xdr:twoCellAnchor>
                <xdr:from><xdr:col>1</xdr:col><xdr:row>2</xdr:row></xdr:from>
                <xdr:sp>
                  <xdr:nvSpPr><xdr:cNvPr id="2" name="TextBox 1"/><xdr:cNvSpPr txBox="1"/></xdr:nvSpPr>
                  <xdr:txBody>
                    <a:bodyPr/><a:lstStyle/>
                    <a:p><a:r><a:t>Line 1</a:t></a:r></a:p>
                    <a:p><a:r><a:t>Line </a:t></a:r><a:r><a:t>2</a:t></a:r></a:p>
                  </xdr:txBody>
                </xdr:sp>
                <xdr:clientData/>
              </xdr:twoCellAnchor>
              <xdr:oneCellAnchor>
                <xdr:from><xdr:col>3</xdr:col><xdr:row>5</xdr:row></xdr:from>
                <xdr:pic>
                  <xdr:nvPicPr><xdr:cNvPr id="3" name="Picture 2" descr="Revenue chart"/></xdr:nvPicPr>
                  <xdr:blipFill><a:blip r:embed="rIdImage"/></xdr:blipFill>
                </xdr:pic>
                <xdr:clientData/>
              </xdr:oneCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdImage" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/>
            </Relationships>
            """,
            "xl/media/image1.png": b"fake-png",
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "Line 1\nLine 2" in markdown
    assert "![Revenue chart Picture 2](xl/media/image1.png)" in markdown


def test_records_xlsx_drawing_image_relationship_as_asset(tmp_path):
    path = tmp_path / "drawing-asset.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Drawing" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <drawing r:id="rIdDrawing"/>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdDrawing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <xdr:oneCellAnchor>
                <xdr:from><xdr:col>3</xdr:col><xdr:row>5</xdr:row></xdr:from>
                <xdr:pic>
                  <xdr:nvPicPr><xdr:cNvPr id="3" name="Picture 2" descr="Revenue chart"/></xdr:nvPicPr>
                  <xdr:blipFill><a:blip r:embed="rIdImage"/></xdr:blipFill>
                </xdr:pic>
                <xdr:clientData/>
              </xdr:oneCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdImage" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/>
            </Relationships>
            """,
            "xl/media/image1.png": b"PNG",
        },
    )

    doc = XLSXReader().read(str(path))

    assert len(doc.assets) == 1
    asset = doc.assets[0]
    assert asset.id == "rIdImage"
    assert asset.source_path == "xl/media/image1.png"
    assert asset.filename == "image1.png"
    assert asset.content_type == "image/png"
    assert asset.metadata["label"] == "Revenue chart Picture 2"
    assert asset.metadata["source_format"] == "xlsx"
    assert asset.metadata["sheet"] == "Drawing"
    assert asset.metadata["missing"] is False


def test_records_missing_xlsx_image_part_once_for_quality(tmp_path):
    path = tmp_path / "missing-drawing-image.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Drawing" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/><drawing r:id="rIdDrawing"/>
            </worksheet>
            """
        },
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdDrawing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <xdr:oneCellAnchor><xdr:from><xdr:col>0</xdr:col><xdr:row>0</xdr:row></xdr:from>
                <xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="Missing"/></xdr:nvPicPr>
                  <xdr:blipFill><a:blip r:embed="rIdMissing"/></xdr:blipFill></xdr:pic></xdr:oneCellAnchor>
              <xdr:oneCellAnchor><xdr:from><xdr:col>1</xdr:col><xdr:row>0</xdr:row></xdr:from>
                <xdr:pic><xdr:nvPicPr><xdr:cNvPr id="3" name="Duplicate"/></xdr:nvPicPr>
                  <xdr:blipFill><a:blip r:embed="rIdMissing"/></xdr:blipFill></xdr:pic></xdr:oneCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdMissing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/missing.png"/>
            </Relationships>
            """,
        },
    )

    doc = XLSXReader().read(str(path))
    report = check_quality(doc)

    assert len(doc.assets) == 1
    assert doc.assets[0].source_path == "xl/media/missing.png"
    assert doc.assets[0].metadata["missing"] is True
    assert doc.errors == [
        "WARN: XLSX image part not found: xl/media/missing.png"
    ]
    assert report.total_images == 1
    assert report.missing_images == 1
    assert report.parse_errors == 0


def test_reads_xlsx_vml_ole_preview_image_and_records_asset(tmp_path):
    path = tmp_path / "vml-ole-preview.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
              xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
              xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing">
              <sheetData/>
              <legacyDrawing r:id="rIdVML"/>
              <oleObjects>
                <mc:AlternateContent>
                  <mc:Choice Requires="x14">
                    <oleObject progId="Acrobat Document" shapeId="1025" r:id="rIdOle">
                      <objectPr r:id="rIdPreview"/>
                    </oleObject>
                  </mc:Choice>
                  <mc:Fallback>
                    <oleObject progId="Acrobat Document" shapeId="1025" r:id="rIdOle"/>
                  </mc:Fallback>
                </mc:AlternateContent>
              </oleObjects>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdVML" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/vmlDrawing" Target="../drawings/vmlDrawing1.vml"/>
              <Relationship Id="rIdPreview" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.emf"/>
              <Relationship Id="rIdOle" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject" Target="../embeddings/oleObject1.bin"/>
            </Relationships>
            """,
            "xl/drawings/vmlDrawing1.vml": """
            <xml xmlns:v="urn:schemas-microsoft-com:vml"
              xmlns:o="urn:schemas-microsoft-com:office:office">
              <v:shape id="_x0000_s1025">
                <v:imagedata o:relid="rIdImage" o:title="Embedded PDF preview"/>
              </v:shape>
            </xml>
            """,
            "xl/drawings/_rels/vmlDrawing1.vml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdImage" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.emf"/>
            </Relationships>
            """,
            "xl/media/image1.emf": b"EMF",
            "xl/embeddings/oleObject1.bin": b"OLE",
        },
    )

    doc = XLSXReader().read(str(path))
    markdown = to_markdown(doc)

    assert "![Embedded PDF preview](xl/media/image1.emf)" in markdown
    assert len(doc.assets) == 2
    assert {asset.source_path for asset in doc.assets} == {
        "xl/media/image1.emf",
        "xl/embeddings/oleObject1.bin",
    }
    preview = next(asset for asset in doc.assets if asset.source_path == "xl/media/image1.emf")
    assert preview.content_type == "image/x-emf"
    assert preview.metadata["label"] == "Embedded PDF preview"
    embedded = next(asset for asset in doc.assets if asset.source_path == "xl/embeddings/oleObject1.bin")
    assert embedded.content_type == "application/vnd.openxmlformats-officedocument.oleObject"
    assert embedded.metadata["relationship_type"] == "oleObject"


def test_reads_xlsx_with_malformed_vml_button_markup(tmp_path):
    path = tmp_path / "malformed-vml-button.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <legacyDrawing r:id="rIdVML"/>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdVML" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/vmlDrawing" Target="../drawings/vmlDrawing1.vml"/>
            </Relationships>
            """,
            "xl/drawings/vmlDrawing1.vml": """
            <xml xmlns:v="urn:schemas-microsoft-com:vml"
              xmlns:o="urn:schemas-microsoft-com:office:office"
              xmlns:x="urn:schemas-microsoft-com:office:excel">
              <v:shape id="_x0000_s1025">
                <v:textbox><div><font><b>Multi<br>
                  Line<br>
                  Text</b></font></div></v:textbox>
                <x:ClientData ObjectType="Button"/>
              </v:shape>
            </xml>
            """,
        },
    )

    doc = XLSXReader().read(str(path))

    assert doc.source_format == "xlsx"
    assert doc.sections[0].provenance.sheet == "Sheet1"


def test_reads_xlsx_chart_title_and_cached_series_data(tmp_path):
    path = tmp_path / "chart.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="ChartData" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <drawing r:id="rIdDrawing"/>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdDrawing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
              xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
              <xdr:twoCellAnchor>
                <xdr:from><xdr:col>1</xdr:col><xdr:row>2</xdr:row></xdr:from>
                <xdr:graphicFrame>
                  <a:graphic><a:graphicData><c:chart r:id="rIdChart"/></a:graphicData></a:graphic>
                </xdr:graphicFrame>
              </xdr:twoCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdChart" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/>
            </Relationships>
            """,
            "xl/charts/chart1.xml": """
            <c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <c:chart>
                <c:title><c:tx><c:rich><a:p><a:r><a:t>Revenue Chart</a:t></a:r></a:p></c:rich></c:tx></c:title>
                <c:plotArea>
                  <c:lineChart>
                    <c:ser>
                      <c:tx><c:v>ARR</c:v></c:tx>
                      <c:cat><c:strRef><c:strCache>
                        <c:pt idx="0"><c:v>Q1</c:v></c:pt>
                        <c:pt idx="1"><c:v>Q2</c:v></c:pt>
                      </c:strCache></c:strRef></c:cat>
                      <c:val><c:numRef><c:numCache>
                        <c:pt idx="0"><c:v>10</c:v></c:pt>
                        <c:pt idx="1"><c:v>20</c:v></c:pt>
                      </c:numCache></c:numRef></c:val>
                    </c:ser>
                  </c:lineChart>
                </c:plotArea>
              </c:chart>
            </c:chartSpace>
            """,
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "### Revenue Chart" in markdown
    assert "| Category | ARR |" in markdown
    assert "| Q1 | 10 |" in markdown
    assert "| Q2 | 20 |" in markdown


def test_reads_xlsx_multi_series_chart_as_single_table(tmp_path):
    path = tmp_path / "multi-series-chart.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="ChartData" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <drawing r:id="rIdDrawing"/>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdDrawing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
              xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
              <xdr:twoCellAnchor>
                <xdr:from><xdr:col>1</xdr:col><xdr:row>2</xdr:row></xdr:from>
                <xdr:graphicFrame>
                  <a:graphic><a:graphicData><c:chart r:id="rIdChart"/></a:graphicData></a:graphic>
                </xdr:graphicFrame>
              </xdr:twoCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdChart" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/>
            </Relationships>
            """,
            "xl/charts/chart1.xml": """
            <c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
              <c:chart><c:plotArea><c:lineChart>
                <c:ser>
                  <c:tx><c:v>ARR</c:v></c:tx>
                  <c:cat><c:strRef><c:strCache>
                    <c:pt idx="0"><c:v>Q1</c:v></c:pt>
                    <c:pt idx="1"><c:v>Q2</c:v></c:pt>
                  </c:strCache></c:strRef></c:cat>
                  <c:val><c:numRef><c:numCache>
                    <c:pt idx="0"><c:v>10</c:v></c:pt>
                    <c:pt idx="1"><c:v>20</c:v></c:pt>
                  </c:numCache></c:numRef></c:val>
                </c:ser>
                <c:ser>
                  <c:tx><c:v>Profit</c:v></c:tx>
                  <c:cat><c:strRef><c:strCache>
                    <c:pt idx="0"><c:v>Q1</c:v></c:pt>
                    <c:pt idx="1"><c:v>Q2</c:v></c:pt>
                  </c:strCache></c:strRef></c:cat>
                  <c:val><c:numRef><c:numCache>
                    <c:pt idx="0"><c:v>3</c:v></c:pt>
                    <c:pt idx="1"><c:v>8</c:v></c:pt>
                  </c:numCache></c:numRef></c:val>
                </c:ser>
              </c:lineChart></c:plotArea></c:chart>
            </c:chartSpace>
            """,
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "| Category | ARR | Profit |" in markdown
    assert "| Q1 | 10 | 3 |" in markdown
    assert "| Q2 | 20 | 8 |" in markdown


def test_xlsx_chart_output_budget_is_document_wide(monkeypatch):
    chart_root = etree.fromstring(
        b"""
        <c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
          <c:chart><c:plotArea><c:lineChart>
            <c:ser><c:tx><c:v>A</c:v></c:tx><c:val><c:numRef><c:numCache>
              <c:pt idx="0"><c:v>1</c:v></c:pt>
            </c:numCache></c:numRef></c:val></c:ser>
          </c:lineChart></c:plotArea></c:chart>
        </c:chartSpace>
        """
    )
    monkeypatch.setattr(xlsx_module, "MAX_CHART_OUTPUT_CELLS", 7)
    reader = XLSXReader()
    reader._errors = []

    first = reader._chart_series_table(chart_root)
    second = reader._chart_series_table(chart_root)

    assert first.row_count == 2
    assert first.col_count == 2
    assert second.rows == []
    assert reader._errors == [
        "ERR: XLSX chart output cell budget exceeded: 4 > 3 remaining"
    ]


def test_xlsx_chart_rejects_series_and_point_budgets_before_cell_allocation(
    monkeypatch,
):
    chart_root = etree.fromstring(
        b"""
        <c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
          <c:chart><c:plotArea><c:lineChart>
            <c:ser><c:val><c:numRef><c:numCache>
              <c:pt idx="0"><c:v>1</c:v></c:pt>
              <c:pt idx="1"><c:v>2</c:v></c:pt>
            </c:numCache></c:numRef></c:val></c:ser>
            <c:ser><c:val><c:numRef><c:numCache>
              <c:pt idx="2"><c:v>3</c:v></c:pt>
            </c:numCache></c:numRef></c:val></c:ser>
          </c:lineChart></c:plotArea></c:chart>
        </c:chartSpace>
        """
    )

    monkeypatch.setattr(xlsx_module, "MAX_CHART_SERIES", 1)
    reader = XLSXReader()
    reader._errors = []
    assert reader._chart_series_table(chart_root).rows == []
    assert reader._errors == ["ERR: XLSX chart series budget exceeded: 2 > 1 remaining"]

    monkeypatch.setattr(xlsx_module, "MAX_CHART_SERIES", 2)
    monkeypatch.setattr(xlsx_module, "MAX_CHART_POINTS", 2)
    reader = XLSXReader()
    reader._errors = []
    assert reader._chart_series_table(chart_root).rows == []
    assert reader._errors == ["ERR: XLSX chart point budget exceeded: 3 > 2 remaining"]


def test_xlsx_chart_rejects_unbounded_or_invalid_point_indexes_before_int_conversion():
    # Stay below the XML start-tag byte budget while exceeding Python's int limit.
    huge_index = "9" * 5_000
    series = etree.fromstring(
        f"""
        <c:ser xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
          <c:val><c:numRef><c:numCache>
            <c:pt idx="{huge_index}"><c:v>huge</c:v></c:pt>
            <c:pt idx="4294967296"><c:v>overflow</c:v></c:pt>
            <c:pt idx="-1"><c:v>negative</c:v></c:pt>
            <c:pt idx="１２"><c:v>non-ascii</c:v></c:pt>
            <c:pt><c:v>missing</c:v></c:pt>
            <c:pt idx="4294967295"><c:v>valid</c:v></c:pt>
          </c:numCache></c:numRef></c:val>
        </c:ser>
        """.encode()
    )
    reader = XLSXReader()
    reader._errors = []

    points = reader._chart_points(series, "c:val")

    assert points == {4294967295: "valid"}
    assert reader._errors == ["ERR: XLSX chart point index is invalid"]


def test_xlsx_honors_1900_and_1904_date_systems(tmp_path):
    styles = """
    <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
      <cellXfs count="1"><xf numFmtId="14"/></cellXfs>
    </styleSheet>
    """
    sheet = """
    <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
      <sheetData><row r="1"><c r="A1" s="0"><v>{serial}</v></c></row></sheetData>
    </worksheet>
    """

    path_1900 = tmp_path / "dates-1900.xlsx"
    _write_xlsx(
        path_1900,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <workbookPr date1904="0"/>
          <sheets><sheet name="Dates" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {"xl/worksheets/sheet1.xml": sheet.format(serial=1)},
        styles_xml=styles,
    )
    assert XLSXReader().read(str(path_1900)).find_all("table")[0].rows[0][0].text == (
        "1900-01-01"
    )

    path_1904 = tmp_path / "dates-1904.xlsx"
    _write_xlsx(
        path_1904,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <workbookPr date1904="true"/>
          <sheets><sheet name="Dates" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {"xl/worksheets/sheet1.xml": sheet.format(serial=0)},
        styles_xml=styles,
    )
    assert XLSXReader().read(str(path_1904)).find_all("table")[0].rows[0][0].text == (
        "1904-01-01"
    )


def test_xlsx_preserves_excel_visible_fictitious_1900_leap_day():
    reader = XLSXReader()
    reader._errors = []
    reader._date_1904 = False

    assert reader._format_cell_value("59", "m/d/yy") == "1900-02-28"
    assert reader._format_cell_value("60", "m/d/yy") == "1900-02-29"
    assert reader._format_cell_value("60.5", "m/d/yy") == "1900-02-29"
    assert reader._format_cell_value("61", "m/d/yy") == "1900-03-01"


def test_xlsx_out_of_range_date_falls_back_to_raw_value(tmp_path):
    path = tmp_path / "extreme-date.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Dates" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1" s="0"><v>1e308</v></c></row></sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <cellXfs count="1"><xf numFmtId="14"/></cellXfs>
        </styleSheet>
        """,
    )

    document = XLSXReader().read(str(path))

    assert document.find_all("table")[0].rows[0][0].text == "1e308"
    assert document.errors == [
        "WARN: XLSX formatted numeric value is out of range: 1e308"
    ]


def test_dochan_routes_ooxml_by_package_content_before_extension(tmp_path):
    path = tmp_path / "workbook.docx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Actual XLSX</t></is></c></row></sheetData>
            </worksheet>
            """
        },
    )

    document = Dochan(str(path)).doc

    assert document.source_format == "xlsx"
    assert document.find_all("table")[0].rows[0][0].text == "Actual XLSX"
    assert document.errors == []


def test_dochan_rejects_ooxml_polyglot_with_multiple_main_parts(tmp_path):
    path = tmp_path / "polyglot.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", "<document/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")

    document = Dochan(str(path)).doc

    assert document.sections == []
    assert document.errors == ["ERR: 모호한 OOXML 파일 형식"]


def test_dochan_rejects_hwpx_ooxml_polyglot(tmp_path):
    path = tmp_path / "polyglot.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("word/document.xml", "<document/>")
        archive.writestr("Contents/section0.xml", "<section/>")

    document = Dochan(str(path)).doc

    assert document.sections == []
    assert document.errors == ["ERR: 모호한 ZIP 문서 형식"]


def test_malformed_known_ooxml_extension_uses_its_reader_error_contract(tmp_path):
    path = tmp_path / "malformed.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("junk.txt", "not a workbook")

    document = Dochan(str(path)).doc

    assert document.source_format == "xlsx"
    assert document.sections == []
    assert document.errors
    assert all("HWPX" not in error for error in document.errors)


def test_extensionless_hwpx_routes_only_with_standard_mimetype(tmp_path):
    path = tmp_path / "document"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr(
            "Contents/section0.xml",
            "<section><p><run><t>HWPX</t></run></p></section>",
        )

    document = Dochan(str(path)).doc

    assert document.source_format == "hwpx"
    assert document.sections[0].elements[0].text == "HWPX"


def test_reads_xlsx_sparse_rows_and_columns_by_cell_references(tmp_path):
    path = tmp_path / "sparse-grid.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Sparse" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr"><is><t>Top Left</t></is></c>
                  <c r="C1" t="inlineStr"><is><t>Top Right</t></is></c>
                </row>
                <row r="3">
                  <c r="A3" t="inlineStr"><is><t>Bottom Left</t></is></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.row_count == 3
    assert table.col_count == 3
    assert table.rows[0][0].text == "Top Left"
    assert table.rows[0][1].text == ""
    assert table.rows[0][2].text == "Top Right"
    assert [cell.text for cell in table.rows[1]] == ["", "", ""]
    assert table.rows[2][0].text == "Bottom Left"


def test_reads_xlsx_implicit_rows_and_columns_without_cell_references(tmp_path):
    path = tmp_path / "implicit-grid.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Implicit" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row>
                  <c t="inlineStr"><is><t>Description</t></is></c>
                  <c t="inlineStr"><is><t>Rate</t></is></c>
                </row>
                <row>
                  <c t="inlineStr"><is><t>Prime</t></is></c>
                  <c t="inlineStr"><is><t>0.032500</t></is></c>
                </row>
                <row>
                  <c t="inlineStr"><is><t>10 Year Treasury</t></is></c>
                  <c t="inlineStr"><is><t>0.026480</t></is></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    markdown = to_markdown(XLSXReader().read(str(path)))

    assert "| Description | Rate |" in markdown
    assert "| Prime | 0.032500 |" in markdown
    assert "| 10 Year Treasury | 0.026480 |" in markdown


def test_ignores_blank_styled_cells_when_calculating_xlsx_table_width(tmp_path):
    path = tmp_path / "blank-styled-cells.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr"><is><t>Only value</t></is></c>
                  <c r="Z1" s="1"/>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.col_count == 1
    assert table.rows[0][0].text == "Only value"


def test_skips_blank_styled_xlsx_cells_before_value_parsing(tmp_path, monkeypatch):
    path = tmp_path / "skip-blank-styled-cells.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr"><is><t>Only value</t></is></c>
                  <c r="Z1" s="1"/>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )
    reader = XLSXReader()
    original_cell_text = reader._cell_text
    calls = []

    def counting_cell_text(cell_elem, shared_strings, styles, shared_formulas, cell_children=None):
        calls.append(cell_elem.get("r"))
        return original_cell_text(cell_elem, shared_strings, styles, shared_formulas, cell_children)

    monkeypatch.setattr(reader, "_cell_text", counting_cell_text)

    table = reader.read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Only value"
    assert calls == ["A1"]


@pytest.mark.parametrize('streaming', [False, True])
@pytest.mark.parametrize('blank,ref', [('C1', 'D1'), ('XFD1', None)])
def test_implicit_column_follows_blank_cell_with_explicit_address(
        tmp_path, monkeypatch, streaming, blank, ref):
    path = tmp_path / 'implicit.xlsx'
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    workbook = (f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships"><sheets>'
                '<sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>')
    sheet = (f'<worksheet xmlns="{ns}"><sheetData><row r="1">'
             f'<c r="A1"><v>1</v></c><c r="{blank}" s="1"/><c><v>7</v></c>'
             '</row></sheetData></worksheet>')
    _write_xlsx(path, workbook, {'xl/worksheets/sheet1.xml': sheet})
    if streaming:
        monkeypatch.setattr(xlsx_module, 'MAX_XML_PART_SIZE', 1)
    doc = XLSXReader().read(str(path))
    row = doc.find_all('table')[0].rows[0]
    if ref:
        assert [cell.text for cell in row] == ['1', '', '', '7']
        assert row[-1].provenance.cell == ref
    else:
        assert len(row) == 1 and row[0].text == '1'
        assert any('out of bounds' in e for e in doc.errors)


@pytest.mark.parametrize('streaming', [False, True])
def test_dense_sheet_allocates_each_cell_only_once(tmp_path, monkeypatch, streaming):
    from scripts.probe_stream_output import synthetic_xlsx

    path = tmp_path / 'dense.xlsx'
    synthetic_xlsx(path, 5)
    if streaming:
        monkeypatch.setattr(xlsx_module, 'MAX_XML_PART_SIZE', 1)
    original = xlsx_module.Cell
    created = []

    def counted(*args, **kwargs):
        cell = original(*args, **kwargs)
        created.append(cell)
        return cell

    monkeypatch.setattr(xlsx_module, 'Cell', counted)
    rows = XLSXReader().read(str(path)).find_all('table')[0].rows
    assert len(created) == sum(map(len, rows)) == 100


def test_skips_unreferenced_empty_xlsx_cells_before_child_scanning(tmp_path, monkeypatch):
    import dochan.ooxml.xlsx as xlsx_module

    path = tmp_path / "skip-empty-before-child-scan.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <mergeCells count="1"><mergeCell ref="A2:B2"/></mergeCells>
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr"><is><t>Only value</t></is></c>
                  <c r="Z1" s="1"/>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )
    reader = XLSXReader()
    original_cell_children = reader._cell_children
    original_column_index = xlsx_module._column_index

    def guarded_cell_children(cell_elem):
        if cell_elem.get("r") == "Z1":
            raise AssertionError("empty unreferenced cells should be skipped before child scanning")
        return original_cell_children(cell_elem)

    def guarded_column_index(cell_ref):
        if cell_ref == "Z1":
            raise AssertionError("empty unreferenced cells should be skipped before column parsing")
        return original_column_index(cell_ref)

    monkeypatch.setattr(reader, "_cell_children", guarded_cell_children)
    monkeypatch.setattr(xlsx_module, "_column_index", guarded_column_index)

    table = reader.read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Only value"


def test_ignores_trailing_blank_styled_xlsx_rows(tmp_path):
    path = tmp_path / "trailing-blank-styled-row.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr"><is><t>Only value</t></is></c>
                </row>
                <row r="10">
                  <c r="A10" s="1"/>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.row_count == 1
    assert table.rows[0][0].text == "Only value"


def test_reads_xlsx_booleans_and_cached_formula_values(tmp_path):
    path = tmp_path / "typed.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="b"><v>1</v></c>
                  <c r="B1"><f>SUM(1,2)</f><v>3</v></c>
                </row>
                <row r="2">
                  <c r="A2" t="b"><v>0</v></c>
                  <c r="B2" t="str"><f>CONCAT(&quot;A&quot;,&quot;B&quot;)</f><v>AB</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "TRUE"
    assert table.rows[0][1].text == "3 (=SUM(1,2))"
    assert table.rows[1][0].text == "FALSE"
    assert table.rows[1][1].text == 'AB (=CONCAT("A","B"))'


def test_reads_xlsx_formula_metadata_with_cached_values(tmp_path):
    path = tmp_path / "formula-metadata.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Formulas" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1"><f>SUM(1,2)</f><v>3</v></c>
                  <c r="B1" t="str"><f>CONCAT(&quot;A&quot;,&quot;B&quot;)</f><v>AB</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "3 (=SUM(1,2))"
    assert table.rows[0][1].text == 'AB (=CONCAT("A","B"))'


def test_xlsx_cell_text_uses_single_child_scan_for_value_and_formula():
    class FakeChild:
        def __init__(self, tag, text=None, attrs=None):
            self.tag = tag
            self.text = text
            self._attrs = attrs or {}

        def get(self, name, default=None):
            return self._attrs.get(name, default)

        def __iter__(self):  # lxml 요소처럼 자식 순회가 가능하다(값·수식 요소에는 자식이 없다)
            return iter(())

    class FakeCell:
        tag = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c"

        def __init__(self):
            self.children = [
                FakeChild("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}f", "SUM(1,2)"),
                FakeChild("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v", "3"),
            ]

        def __iter__(self):
            return iter(self.children)

        def get(self, name, default=None):
            return default

        def find(self, *args, **kwargs):
            raise AssertionError("cell child lookup should use one scan, not repeated find()")

    text = XLSXReader()._cell_text(FakeCell(), [], [], {})

    assert text == "3 (=SUM(1,2))"


def test_reads_xlsx_error_cells_and_formula_errors(tmp_path):
    path = tmp_path / "error-cells.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Errors" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="e"><v>#N/A</v></c>
                  <c r="B1" t="e"><f>1/0</f><v>#DIV/0!</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "#N/A"
    assert table.rows[0][1].text == "#DIV/0! (=1/0)"


def test_reads_xlsx_shared_formula_metadata(tmp_path):
    path = tmp_path / "shared-formula.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Formulas" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1"><v>1</v></c>
                  <c r="B1"><f t="shared" si="0" ref="B1:B2">A1*2</f><v>2</v></c>
                </row>
                <row r="2">
                  <c r="A2"><v>2</v></c>
                  <c r="B2"><f t="shared" si="0"/><v>4</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][1].text == "2 (=A1*2)"
    assert table.rows[1][1].text == "4 (=A2*2)"


def test_reads_xlsx_shared_formula_whole_column_and_row_ranges(tmp_path):
    path = tmp_path / "shared-formula-ranges.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Formulas" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1"><v>1</v></c>
                  <c r="B1"><f t="shared" si="0" ref="B1:C2">SUM(A:A)+SUM(1:1)</f><v>10</v></c>
                </row>
                <row r="2">
                  <c r="A2"><v>2</v></c>
                  <c r="C2"><f t="shared" si="0"/><v>20</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][1].text == "10 (=SUM(A:A)+SUM(1:1))"
    assert table.rows[1][2].text == "20 (=SUM(B:B)+SUM(2:2))"


def test_reads_xlsx_shared_formula_without_prescanning_sheet_cells(tmp_path, monkeypatch):
    path = tmp_path / "shared-formula-single-pass.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Formulas" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1"><v>1</v></c>
                  <c r="B1"><f t="shared" si="0" ref="B1:B2">A1*2</f><v>2</v></c>
                </row>
                <row r="2">
                  <c r="A2"><v>2</v></c>
                  <c r="B2"><f t="shared" si="0"/><v>4</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
    )
    reader = XLSXReader()

    def fail_prescan(root):
        raise AssertionError("shared formulas should be collected while reading cells")

    monkeypatch.setattr(reader, "_read_shared_formulas", fail_prescan)

    table = reader.read(str(path)).sections[0].elements[0]

    assert table.rows[0][1].text == "2 (=A1*2)"
    assert table.rows[1][1].text == "4 (=A2*2)"


def test_reads_xlsx_merged_cells_as_spans(tmp_path):
    path = tmp_path / "merged.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <mergeCells count="1"><mergeCell ref="A1:B1"/></mergeCells>
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Merged Header</t></is></c></row>
                <row r="2"><c r="A2"><v>1</v></c><c r="B2"><v>2</v></c></row>
              </sheetData>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Merged Header"
    assert table.rows[0][0].col_span == 2
    assert table.rows[0][1].is_merged_away
    assert table.rows[1][0].text == "1"
    assert table.rows[1][1].text == "2"


def test_reads_xlsx_dates_percentages_and_decimals_from_styles(tmp_path):
    path = tmp_path / "styled.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>45292</v></c>
                  <c r="B1" s="2"><v>0.125</v></c>
                  <c r="C1" s="3"><v>12.345</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="1">
            <numFmt numFmtId="165" formatCode="0.00%"/>
          </numFmts>
          <cellXfs count="4">
            <xf numFmtId="0"/>
            <xf numFmtId="14"/>
            <xf numFmtId="165"/>
            <xf numFmtId="2"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "2024-01-01"
    assert table.rows[0][1].text == "12.50%"
    assert table.rows[0][2].text == "12.35"


def test_reads_xlsx_time_and_duration_number_formats(tmp_path):
    path = tmp_path / "time-duration.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Times" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/styles.xml": """
            <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <numFmts count="2">
                <numFmt numFmtId="165" formatCode="h:mm"/>
                <numFmt numFmtId="166" formatCode="[h]:mm:ss"/>
              </numFmts>
              <cellXfs count="2">
                <xf numFmtId="165"/>
                <xf numFmtId="166"/>
              </cellXfs>
            </styleSheet>
            """,
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="0"><v>0.5</v></c>
                  <c r="B1" s="1"><v>1.5</v></c>
                </row>
              </sheetData>
            </worksheet>
            """,
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "12:00"
    # Elapsed hours include whole days instead of wrapping at midnight.
    assert table.rows[0][1].text == "36:00:00"


def test_reads_xlsx_currency_and_thousands_number_formats(tmp_path):
    path = tmp_path / "number-formats.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>1234.5</v></c>
                  <c r="B1" s="2"><v>1234</v></c>
                  <c r="C1" s="3"><v>1234.56</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="3">
            <numFmt numFmtId="165" formatCode="$#,##0.00"/>
            <numFmt numFmtId="166" formatCode="#,##0"/>
            <numFmt numFmtId="167" formatCode="#,##0.0"/>
          </numFmts>
          <cellXfs count="4">
            <xf numFmtId="0"/>
            <xf numFmtId="165"/>
            <xf numFmtId="166"/>
            <xf numFmtId="167"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "$1,234.50"
    assert table.rows[0][1].text == "1,234"
    assert table.rows[0][2].text == "1,234.6"


def test_reads_xlsx_negative_accounting_number_formats(tmp_path):
    path = tmp_path / "negative-accounting.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>-1234.5</v></c>
                  <c r="B1" s="2"><v>-1234</v></c>
                  <c r="C1" s="3"><v>-0.125</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="3">
            <numFmt numFmtId="165" formatCode="$#,##0.00;[Red]($#,##0.00)"/>
            <numFmt numFmtId="166" formatCode="#,##0;(#,##0)"/>
            <numFmt numFmtId="167" formatCode="0.0%;[Red](0.0%)"/>
          </numFmts>
          <cellXfs count="4">
            <xf numFmtId="0"/>
            <xf numFmtId="165"/>
            <xf numFmtId="166"/>
            <xf numFmtId="167"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "($1,234.50)"
    assert table.rows[0][1].text == "(1,234)"
    assert table.rows[0][2].text == "(12.5%)"


def test_reads_xlsx_zero_padded_identifier_number_formats(tmp_path):
    path = tmp_path / "zero-padded-identifiers.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>123</v></c>
                  <c r="B1" s="2"><v>1234567</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="2">
            <numFmt numFmtId="165" formatCode="00000"/>
            <numFmt numFmtId="166" formatCode="000-0000"/>
          </numFmts>
          <cellXfs count="3">
            <xf numFmtId="0"/>
            <xf numFmtId="165"/>
            <xf numFmtId="166"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "00123"
    assert table.rows[0][1].text == "123-4567"


def test_reads_xlsx_literal_prefix_and_suffix_number_formats(tmp_path):
    path = tmp_path / "literal-number-formats.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>12</v></c>
                  <c r="B1" s="2"><v>3.5</v></c>
                  <c r="C1" s="3"><v>42</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="3">
            <numFmt numFmtId="165" formatCode="0 &quot;kg&quot;"/>
            <numFmt numFmtId="166" formatCode="0.0&quot;x&quot;"/>
            <numFmt numFmtId="167" formatCode="&quot;SKU-&quot;0000"/>
          </numFmts>
          <cellXfs count="4">
            <xf numFmtId="0"/>
            <xf numFmtId="165"/>
            <xf numFmtId="166"/>
            <xf numFmtId="167"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "12 kg"
    assert table.rows[0][1].text == "3.5x"
    assert table.rows[0][2].text == "SKU-0042"


def test_reads_xlsx_fraction_number_formats(tmp_path):
    path = tmp_path / "fraction-number-formats.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>0.5</v></c>
                  <c r="B1" s="2"><v>3.25</v></c>
                  <c r="C1" s="2"><v>-1.125</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <cellXfs count="3">
            <xf numFmtId="0"/>
            <xf numFmtId="12"/>
            <xf numFmtId="13"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "1/2"
    assert table.rows[0][1].text == "3 1/4"
    assert table.rows[0][2].text == "-1 1/8"


def test_reads_xlsx_scientific_number_formats(tmp_path):
    path = tmp_path / "scientific-number-formats.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" s="1"><v>12345</v></c>
                  <c r="B1" s="1"><v>0.0012</v></c>
                  <c r="C1" s="2"><v>-9876</v></c>
                </row>
              </sheetData>
            </worksheet>
            """
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <numFmts count="1">
            <numFmt numFmtId="165" formatCode="0.0E+00"/>
          </numFmts>
          <cellXfs count="3">
            <xf numFmtId="0"/>
            <xf numFmtId="11"/>
            <xf numFmtId="165"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "1.23E+04"
    assert table.rows[0][1].text == "1.20E-03"
    assert table.rows[0][2].text == "-9.9E+03"


def test_xlsx_unterminated_scientific_quote_keeps_workbook_cells(tmp_path):
    path = tmp_path / "unterminated-scientific.xlsx"
    namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    _write_xlsx(
        path,
        f'<workbook xmlns="{namespace}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>',
        {"xl/worksheets/sheet1.xml": f'<worksheet xmlns="{namespace}"><sheetData><row r="1">'
         '<c r="A1" s="1"><v>1234</v></c><c r="B1"><v>5</v></c>'
         '</row></sheetData></worksheet>'},
        styles_xml=f'<styleSheet xmlns="{namespace}"><numFmts count="1">'
        '<numFmt numFmtId="165" formatCode="&quot;x0.00E+00"/></numFmts>'
        '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="165"/></cellXfs></styleSheet>',
    )
    document = XLSXReader().read(str(path))
    table = document.sections[0].elements[0]
    assert [cell.text for cell in table.rows[0]] == ["1234", "5"]
    assert not any("문서 파싱 실패" in error for error in document.errors)


def test_xlsx_iso_date_ignores_oversized_number_format(monkeypatch):
    reader = XLSXReader()

    def unexpected_metadata(_fmt):
        raise AssertionError("oversized format must not be classified")

    monkeypatch.setattr(reader, "_format_metadata", unexpected_metadata)
    assert reader._format_iso_date("2026-10-03", '"E+"' * 30000) == "2026-10-03"


def test_caches_xlsx_number_format_metadata(monkeypatch):
    reader = XLSXReader()
    original_decimal_places = reader._decimal_places
    calls = []

    def counting_decimal_places(fmt):
        calls.append(fmt)
        return original_decimal_places(fmt)

    monkeypatch.setattr(reader, "_decimal_places", counting_decimal_places)

    assert reader._format_cell_value("12.345", "0.00") == "12.35"
    assert reader._format_cell_value("67.891", "0.00") == "67.89"

    assert calls == ["0.00"]


def test_reads_xlsx_external_hyperlinks_with_targets(tmp_path):
    path = tmp_path / "hyperlink.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Links" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Example</t></is></c></row>
              </sheetData>
              <hyperlinks><hyperlink ref="A1" r:id="rIdLink"/></hyperlinks>
            </worksheet>
            """
        },
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdLink" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com/report" TargetMode="External"/>
            </Relationships>
            """,
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Example <https://example.com/report>"


def test_reads_xlsx_range_hyperlinks_with_targets(tmp_path):
    path = tmp_path / "range-hyperlink.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Links" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr"><is><t>First</t></is></c>
                  <c r="B1" t="inlineStr"><is><t>Second</t></is></c>
                </row>
              </sheetData>
              <hyperlinks><hyperlink ref="A1:B1" r:id="rIdRangeLink"/></hyperlinks>
            </worksheet>
            """
        },
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdRangeLink" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com/range" TargetMode="External"/>
            </Relationships>
            """,
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "First <https://example.com/range>"
    assert table.rows[0][1].text == "Second <https://example.com/range>"


def test_reads_xlsx_internal_hyperlinks_with_display_and_location(tmp_path):
    path = tmp_path / "internal-hyperlink.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Links" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1"/></row>
              </sheetData>
              <hyperlinks><hyperlink ref="A1" location="Data!A1" display="Jump to Data"/></hyperlinks>
            </worksheet>
            """
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Jump to Data <#Data!A1>"


def test_reads_xlsx_cell_comments_from_comment_relationship(tmp_path):
    path = tmp_path / "comments.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Comments" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Revenue</t></is></c></row>
              </sheetData>
            </worksheet>
            """
        },
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdComments" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="../comments1.xml"/>
            </Relationships>
            """,
            "xl/comments1.xml": """
            <comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <authors><author>Analyst</author></authors>
              <commentList>
                <comment ref="A1" authorId="0">
                  <text>
                    <r><t>Check source</t></r>
                    <r><t> before release</t></r>
                  </text>
                </comment>
              </commentList>
            </comments>
            """,
        },
    )

    table = XLSXReader().read(str(path)).sections[0].elements[0]

    assert table.rows[0][0].text == "Revenue [comment: Analyst: Check source before release]"


def test_dochan_routes_xlsx_to_native_reader(tmp_path):
    path = tmp_path / "integrated.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Hello</t></is></c></row>
              </sheetData>
            </worksheet>
            """
        },
    )

    doc = Dochan(str(path))

    assert doc.metadata["source_format"] == "xlsx"
    assert doc.to_markdown() == "## Data\n\n| Hello |\n| --- |"


def test_xlsx_markdown_preserves_single_meaningful_sheet_name(tmp_path):
    path = tmp_path / "single-named-sheet.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Report" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>Hello</t></is></c></row>
              </sheetData>
            </worksheet>
            """
        },
    )

    assert to_markdown(XLSXReader().read(str(path))) == "## Report\n\n| Hello |\n| --- |"


def test_batch_convert_includes_xlsx_by_default(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    path = input_dir / "book.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1"><v>42</v></c></row></sheetData>
            </worksheet>
            """
        },
    )

    summary = batch_convert(str(input_dir), str(output_dir), output_format="markdown", max_workers=1)

    assert summary.total == 1
    assert summary.success == 1
    assert (output_dir / "book.md").read_text(encoding="utf-8") == "## Data\n\n| 42 |\n| --- |"


def test_cli_info_reports_xlsx_format(tmp_path, capsys):
    class Args:
        pass

    path = tmp_path / "info.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData>
            </worksheet>
            """
        },
    )
    args = Args()
    args.file = str(path)

    _cmd_info(args)
    out = capsys.readouterr().out

    assert '"format": "xlsx"' in out


def test_reads_cell_font_bold_italic_from_styles(tmp_path):
    path = tmp_path / "font-style.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1">
                  <c r="A1" t="inlineStr" s="1"><is><t>BoldCell</t></is></c>
                  <c r="B1" t="inlineStr" s="2"><is><t>ItalicCell</t></is></c>
                  <c r="C1" t="inlineStr" s="0"><is><t>PlainCell</t></is></c>
                </row>
              </sheetData>
            </worksheet>
            """,
        },
        styles_xml="""
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <fonts count="3">
            <font/>
            <font><b/></font>
            <font><i/><u/></font>
          </fonts>
          <cellXfs count="3">
            <xf numFmtId="0" fontId="0"/>
            <xf numFmtId="0" fontId="1"/>
            <xf numFmtId="0" fontId="2"/>
          </cellXfs>
        </styleSheet>
        """,
    )

    doc = XLSXReader().read(str(path))
    table = doc.sections[0].elements[0]
    runs = {}
    for row in table.rows:
        for cell in row:
            for para in cell.paragraphs:
                for run in para.runs:
                    runs[run.text] = run

    assert runs["BoldCell"].bold and not runs["BoldCell"].italic
    assert runs["ItalicCell"].italic and runs["ItalicCell"].underline
    assert not (runs["PlainCell"].bold or runs["PlainCell"].italic)


def test_xlsx_embedded_image_bytes_extracted_for_ocr(tmp_path):
    import base64
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAPAAAABQCAIAAACoK28rAAAD4ElEQVR4nO3dP0gyYQDHca03JZciyMD2isJFh4gT9dRcgqAIGpuClrbALWhubirKloiIQIiwf/reYEWEiBBJjUXQkg2ZeabPOxwcR0WivPDy/vx9prvn7nxUvniPLpqFECYiFC3/+gkQ/U0MmqAwaILCoAkKgyYoDJqgMGiCwqAJCoMmKAyaoDBogsKgCQqDJigMmqAwaILCoAkKgyYoDJqgMGiCwqAJCoMmKAyaoDBogsKgCQqDJigMmqAwaILCoAkKgyYoDJqgMGhqsqBtNpvf75dlWZKkaDSqDW5sbLjd7pGREbfbvbm5qQ2urq66XC6fzzc2NnZ/f68NdnZ2Gh/NuLu2tma1Wp+enrTd9vZ2WZa/PbOuGbUn7PP5XC6XoigNvS303xK1dHR0aBuvr6+BQGBnZycej0uSlM/nhRD5fF6SpOPj46OjI1mW397ehBAHBweBQODT5V93x8fHFxYW1tfX9UMejyeZTH49s7EZs9ms0+ms+QIJSR1BCyGurq4kSQoGg2dnZ/pgKpUKhULhcPj8/FwfnJ2dVVX1h6ALhUIwGMzlcpOTk/qh09NTr9f7dd7GZqxWq11dXfW8G9RkQauq2tPT43A4isWiPlgsFh0OR29v7/v7+8+XG3f39vaWl5eFEC6Xq1Qq6Ye8Xm8ikfh0YWMzxuPxqampmi+QkPyqa33y8fHR1tZWrVY/LVrMZnOlUvn2ElVV/X6/cVfbiMVimUxmd3f38fFRUZTR0VFtfGlpaXFx0biY/naZVHPGcrmcy+Wur6/reoHUXL9yXF5eOp3OwcHBdDqtD6bT6aGhob6+vkwmo40IIWZmZrRti8Xy28BisZhMpkqlcnt7m8lkLi4uotHo/v6+/mh+v7+1tTWRSBjnbWDGVCoViUT0b7HULGp+hut38Ofn5+Hh4WQyeXh4KEnSy8uL/hXt5ORke3s7FAppa4Ctra3p6elPlxt3FUWZm5vTRgqFwsDAgPFMRVE8Ho/xwsZmTKfTExMTf+M+RkBLDu0Objaby+VyJBLR1g8PDw+yLFutVlVV5+fng8GgyWS6u7tzu93d3d12u31lZeWHx4zFYoFAQNu22Wx2u/3m5kY/6vV6LRZLqVTSR8LhcAMz9vf3Z7PZarXa0sKf25uFmf9TSEj40UVQGDRBYdAEhUETFAZNUBg0QWHQBIVBExQGTVAYNEFh0ASFQRMUBk1QGDRBYdAEhUETFAZNUBg0QWHQBIVBExQGTVAYNEFh0ASFQRMUBk1QGDRBYdAEhUETFAZNUBg0QWHQBIVBExQGTVAYNEFh0ASFQRMUBk1QGDRBYdBkQvIH10Y3pAcNfMkAAAAASUVORK5CYII=")
    path = tmp_path / "img.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <drawing r:id="rIdD"/>
            </worksheet>
            """,
        },
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdD" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <xdr:oneCellAnchor>
                <xdr:pic><xdr:blipFill><a:blip r:embed="rIdImg"/></xdr:blipFill></xdr:pic>
              </xdr:oneCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdImg" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/>
            </Relationships>
            """,
            "xl/media/image1.png": png,
        },
    )
    doc = XLSXReader().read(str(path))
    images = doc.find_all("image")
    assert images and images[0].has_data
    assert images[0].image_data[:8] == b"\x89PNG\r\n\x1a\n"


def _write_chart_part_xlsx(path, chart_children_xml):
    """시트 하나에 차트 하나. chart_children_xml 은 <c:chart> 의 자식 XML."""
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="ChartData" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <sheetData/>
              <drawing r:id="rIdDrawing"/>
            </worksheet>
            """
        },
        workbook_rels_xml="""
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
        </Relationships>
        """,
        extra_parts={
            "xl/worksheets/_rels/sheet1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdDrawing" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>
            </Relationships>
            """,
            "xl/drawings/drawing1.xml": """
            <xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
              xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
              <xdr:twoCellAnchor>
                <xdr:from><xdr:col>1</xdr:col><xdr:row>2</xdr:row></xdr:from>
                <xdr:graphicFrame>
                  <a:graphic><a:graphicData><c:chart r:id="rIdChart"/></a:graphicData></a:graphic>
                </xdr:graphicFrame>
              </xdr:twoCellAnchor>
            </xdr:wsDr>
            """,
            "xl/drawings/_rels/drawing1.xml.rels": """
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rIdChart" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/>
            </Relationships>
            """,
            "xl/charts/chart1.xml": f"""
            <c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <c:chart>{chart_children_xml}</c:chart>
            </c:chartSpace>
            """,
        },
    )


_XLSX_CHART_SERIES_XML = """
<c:ser>
  <c:tx><c:v>ARR</c:v></c:tx>
  <c:cat><c:strRef><c:strCache>
    <c:pt idx="0"><c:v>Q1</c:v></c:pt>
    <c:pt idx="1"><c:v>Q2</c:v></c:pt>
  </c:strCache></c:strRef></c:cat>
  <c:val><c:numRef><c:numCache>
    <c:pt idx="0"><c:v>10</c:v></c:pt>
    <c:pt idx="1"><c:v>20</c:v></c:pt>
  </c:numCache></c:numRef></c:val>
</c:ser>
"""


def _xlsx_chart_rich_title(text):
    return f"<c:title><c:tx><c:rich><a:p><a:r><a:t>{text}</a:t></a:r></a:p></c:rich></c:tx></c:title>"


def _xlsx_chart_tables(document):
    return [
        element
        for section in document.sections
        for element in section.elements
        if hasattr(element, "rows") and element.rows and element.rows[0][0].text == "Category"
    ]


def test_xlsx_chart_table_carries_chart_type_and_axis_titles_as_top_caption(tmp_path):
    path = tmp_path / "chart-type.xlsx"
    _write_chart_part_xlsx(
        path,
        _xlsx_chart_rich_title("Revenue Chart")
        + f"<c:plotArea><c:lineChart>{_XLSX_CHART_SERIES_XML}</c:lineChart>"
        + f"<c:catAx>{_xlsx_chart_rich_title('Quarter')}</c:catAx>"
        + f"<c:valAx>{_xlsx_chart_rich_title('KRW')}</c:valAx>"
        + "</c:plotArea>",
    )

    document = XLSXReader().read(str(path))
    (table,) = _xlsx_chart_tables(document)

    assert table.caption_text == "Chart type: line; Category axis: Quarter; Value axis: KRW"
    assert table.caption_side == "TOP"
    assert table.caption[0].provenance.path == "xl/charts/chart1.xml"
    markdown = to_markdown(document)
    assert (
        "### Revenue Chart\n\n"
        "*Chart type: line; Category axis: Quarter; Value axis: KRW*\n\n"
        "| Category | ARR |"
    ) in markdown


def test_xlsx_axis_title_alone_is_not_promoted_to_chart_heading(tmp_path):
    path = tmp_path / "axis-only.xlsx"
    _write_chart_part_xlsx(
        path,
        f"<c:plotArea><c:barChart>{_XLSX_CHART_SERIES_XML}</c:barChart>"
        + f"<c:catAx>{_xlsx_chart_rich_title('Quarter')}</c:catAx></c:plotArea>",
    )

    document = XLSXReader().read(str(path))
    (table,) = _xlsx_chart_tables(document)

    assert table.caption_text == "Chart type: column; Category axis: Quarter"
    assert "### Quarter" not in to_markdown(document)
    assert not [
        element
        for section in document.sections
        for element in section.elements
        if getattr(element, "heading_level", 0) == 3
    ]


def test_xlsx_combo_chart_caption_lists_both_types(tmp_path):
    path = tmp_path / "combo-chart.xlsx"
    line_series = _XLSX_CHART_SERIES_XML.replace("ARR", "Margin")
    _write_chart_part_xlsx(
        path,
        f"<c:plotArea><c:barChart><c:barDir val=\"bar\"/>{_XLSX_CHART_SERIES_XML}</c:barChart>"
        f"<c:lineChart>{line_series}</c:lineChart></c:plotArea>",
    )

    (table,) = _xlsx_chart_tables(XLSXReader().read(str(path)))

    assert table.caption_text == "Chart type: bar + line"
    assert [cell.text for cell in table.rows[0]] == ["Category", "ARR", "Margin"]


def test_xlsx_chart_without_data_keeps_axis_titles_as_plain_paragraph(tmp_path):
    path = tmp_path / "axis-without-data.xlsx"
    _write_chart_part_xlsx(
        path,
        "<c:plotArea><c:barChart/>"
        + f"<c:catAx>{_xlsx_chart_rich_title('Quarter')}</c:catAx>"
        + "</c:plotArea>",
    )

    document = XLSXReader().read(str(path))
    paragraphs = [
        element
        for section in document.sections
        for element in section.elements
        if getattr(element, "text", "") == "Chart type: column; Category axis: Quarter"
    ]

    assert len(paragraphs) == 1
    assert paragraphs[0].heading_level == 0
    assert "### Quarter" not in to_markdown(document)


def _xlsx_xy_series(name, points):
    xs = "".join(f'<c:pt idx="{index}"><c:v>{x}</c:v></c:pt>' for index, (x, _) in enumerate(points))
    ys = "".join(f'<c:pt idx="{index}"><c:v>{y}</c:v></c:pt>' for index, (_, y) in enumerate(points))
    return (
        f"<c:ser><c:tx><c:v>{name}</c:v></c:tx>"
        f"<c:xVal><c:numRef><c:numCache>{xs}</c:numCache></c:numRef></c:xVal>"
        f"<c:yVal><c:numRef><c:numCache>{ys}</c:numCache></c:numRef></c:yVal></c:ser>"
    )


def test_xlsx_scatter_series_with_different_x_values_keep_their_own_x(tmp_path):
    path = tmp_path / "scatter-different-x.xlsx"
    _write_chart_part_xlsx(
        path,
        "<c:plotArea><c:scatterChart>"
        + _xlsx_xy_series("A", [("1", "10"), ("2", "11")])
        + _xlsx_xy_series("B", [("100", "20")])
        + "</c:scatterChart></c:plotArea>",
    )

    tables = [
        element
        for section in XLSXReader().read(str(path)).sections
        for element in section.elements
        if hasattr(element, "rows") and element.rows
    ]

    assert [[[cell.text for cell in row] for row in table.rows] for table in tables] == [[
        ["Series", "X", "Y"],
        ["A", "1", "10"],
        ["A", "2", "11"],
        ["B", "100", "20"],
    ]]


def test_xlsx_long_scatter_table_counts_against_output_cell_budget(tmp_path, monkeypatch):
    path = tmp_path / "scatter-cell-limit.xlsx"
    monkeypatch.setattr(xlsx_module, "MAX_CHART_OUTPUT_CELLS", 11)
    _write_chart_part_xlsx(
        path,
        "<c:plotArea><c:scatterChart>"
        + _xlsx_xy_series("A", [("1", "10"), ("2", "11")])
        + _xlsx_xy_series("B", [("100", "20")])
        + "</c:scatterChart></c:plotArea>",
    )

    doc = XLSXReader().read(str(path))

    assert any("XLSX chart output cell budget exceeded" in error for error in doc.errors)
    assert not any(
        hasattr(element, "rows") and element.rows and element.rows[0][0].text == "Series"
        for section in doc.sections
        for element in section.elements
    )


def test_xlsx_chart_series_in_both_alternate_content_branches_are_read_once(tmp_path, monkeypatch):
    path = tmp_path / "alternate-series.xlsx"
    # 점 예산도 고른 갈래만 센다: 두 갈래를 다 세면 4점이 되어 한도 2를 넘는다.
    monkeypatch.setattr(xlsx_module, "MAX_CHART_POINTS", 4)
    _write_chart_part_xlsx(
        path,
        '<c:plotArea><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        f'<mc:Choice Requires="c14"><c:lineChart>{_XLSX_CHART_SERIES_XML}</c:lineChart></mc:Choice>'
        f"<mc:Fallback><c:lineChart>{_XLSX_CHART_SERIES_XML}</c:lineChart></mc:Fallback>"
        "</mc:AlternateContent></c:plotArea>",
    )

    document = XLSXReader().read(str(path))
    (table,) = _xlsx_chart_tables(document)

    assert [[cell.text for cell in row] for row in table.rows] == [
        ["Category", "ARR"],
        ["Q1", "10"],
        ["Q2", "20"],
    ]
    assert document.errors == []


def test_large_xlsx_streaming_does_not_expand_dtd_entities(tmp_path, monkeypatch):
    # 32MiB 를 넘는 시트의 스트리밍 경로도 일반 경로와 같이 엔티티를 확장하지 않아야 한다.
    path = tmp_path / "entity-stream.xlsx"
    _write_xlsx(
        path,
        """
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>
        </workbook>
        """,
        {
            "xl/worksheets/sheet1.xml": """<?xml version="1.0"?>
            <!DOCTYPE worksheet [
              <!ENTITY inner "ENTITY_EXPANDED">
              <!ENTITY outside SYSTEM "file:///etc/hosts">
            ]>
            <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
              <sheetData>
                <row r="1"><c r="A1" t="inlineStr"><is><t>safe &inner; &outside; &amp;</t></is></c></row>
              </sheetData>
            </worksheet>
            """
        },
    )
    monkeypatch.setattr(xlsx_module, "MAX_XML_PART_SIZE", 1)
    document = XLSXReader().read(str(path))
    markdown = to_markdown(document)
    assert "ENTITY_EXPANDED" not in markdown
    assert "localhost" not in markdown
    assert "safe" in markdown and "&" in markdown


def test_large_sheet_uses_guarded_pull_parser(tmp_path, monkeypatch):
    path = tmp_path / 'pull.xlsx'
    _write_xlsx(path,
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        {'xl/worksheets/sheet1.xml':
         '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
         '<sheetData><row r="1"><c r="A1"><v>42</v></c></row></sheetData></worksheet>'})
    original = xlsx_module.etree.iterparse
    calls = []

    def watched(*args, **kwargs):
        calls.append(kwargs)
        yield from original(*args, **kwargs)

    monkeypatch.setattr(xlsx_module.etree, 'iterparse', watched)
    monkeypatch.setattr(xlsx_module, 'MAX_XML_PART_SIZE', 1)
    doc = XLSXReader().read(str(path))
    assert '42' in to_markdown(doc)
    assert calls and calls[0]['clear'] is True
