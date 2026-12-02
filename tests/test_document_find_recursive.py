"""Document._find_recursive 의 재귀 호출 비용 회귀 시험."""
import builtins
import subprocess
import sys

from dochan.model.document import Document, Paragraph, Section, TextRun
from dochan.model.image import Image
from dochan.model.table import Cell, Table


def _doc_with_cells(count):
    image = Image(bin_id=1)
    cells = [Cell(paragraphs=[Paragraph(runs=[TextRun(str(index))])]) for index in range(count)]
    cells[-1].paragraphs.append(image)
    return Document(sections=[Section(elements=[Table(rows=[cells])])]), image


def _count_imports(monkeypatch):
    imported = []
    real_import = builtins.__import__

    def counting_import(name, *args, **kwargs):
        imported.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', counting_import)
    return imported


def test_find_recursive_does_not_run_imports_per_cell(monkeypatch):
    # 표 셀마다 재귀 호출이 한 번씩 일어난다. 호출마다 import 문을 실행하면
    # 셀이 많은 문서에서 순회가 몇 배 느려진다(첫 사용 뒤에는 import 가 없어야 한다).
    doc, image = _doc_with_cells(50)
    doc.find_all('image')
    imported = _count_imports(monkeypatch)
    results = []
    for section in doc.sections:
        doc._find_recursive(section.elements, Image, results, set())
    monkeypatch.undo()

    assert results == [image]
    assert imported == []


def test_find_all_does_not_run_imports_after_first_use(monkeypatch):
    # find_all 도 _find_recursive 와 같은 지연 캐시를 써서, 첫 사용 뒤에는 호출마다 import 문을 실행하지 않는다.
    doc, image = _doc_with_cells(3)
    doc.find_all('image')
    imported = _count_imports(monkeypatch)
    kinds = ('table', 'equation', 'image', 'paragraph', 'header', 'footer', 'header_footer',
             'footnote', 'endnote', 'comment', 'note')
    found = {kind: doc.find_all(kind) for kind in kinds}
    monkeypatch.undo()

    assert imported == []
    assert found['image'] == [image]
    assert len(found['table']) == 1
    assert len(found['paragraph']) == 3
    assert found['comment'] == []


def test_lazy_cache_fills_in_fresh_interpreter():
    # 지연 캐시가 비어 있는 새 프로세스에서 첫 순회가 캐시를 채우고 결과가 맞는지 본다.
    # (dochan 패키지 import 가 table 을 먼저 불러오므로 import 순서 자체를 검사하지는 않는다.)
    code = (
        "from dochan.model.document import Document, Paragraph, Section\n"
        "from dochan.model.table import Cell, Table\n"
        "doc = Document(sections=[Section(elements=[Table(rows=[[Cell(paragraphs=[Paragraph()])]])])])\n"
        "assert len(doc.find_all('table')) == 1\n"
        "assert len(doc.find_all('paragraph')) == 1\n"
    )
    completed = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        [sys.executable, '-c', code], capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
