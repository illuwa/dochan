"""HWPX와 PDF의 중첩 표 내용, 병합, 부모 위치, 형제 순서를 별도로 집계한다.

python -m scripts.probe_pdf_nested corpus/press-pairs
파일명과 본문은 출력하지 않는다. 순번은 같은 부모 셀의 자식 표끼리만 센다.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import unicodedata

from dochan import Dochan
from dochan.model.table import Table


def _children(doc):
    for parent in doc.find_all("table"):
        for i, row in enumerate(parent.rows):
            for j, cell in enumerate(row):
                children = (block for block in cell.paragraphs if isinstance(block, Table))
                for order, child in enumerate(children):
                    cells = [c for r in child.rows for c in r]
                    text = tuple("".join(unicodedata.normalize("NFKC", c.text).split()) for c in cells)
                    spans = tuple((c.row_span, c.col_span) for c in cells)
                    position = parent.row_count, parent.col_count, i, j
                    yield (child.row_count, child.col_count, text), spans, position, order


def compare(answer, candidate):
    if any(e.startswith("ERR") for doc in (answer, candidate) for e in doc.errors):
        return {"excluded": 1}
    expected, actual = list(_children(answer)), list(_children(candidate))
    result = {"expected": len(expected), "actual": len(actual),
              "negative_documents": int(not expected),
              "negative_false_positives": 0 if expected else len(actual)}
    for n, key in enumerate(("content", "spans", "position", "ordered"), 1):
        # Match within one document only, consuming each occurrence once.
        matches = Counter(x[:n] for x in expected) & Counter(x[:n] for x in actual)
        result[key] = sum(matches.values())
        if key == "content":
            result["matching_cells"] = sum(len(x[0][2]) * count for x, count in matches.items())
            result["matching_nonempty"] = sum(sum(map(bool, x[0][2])) * count for x, count in matches.items())
    return result


def probe(corpus):
    totals = Counter()
    for path in sorted(corpus.glob("*.pdf")):
        source = path.with_suffix(".hwpx")
        if source.is_file():
            totals["pairs"] += 1
            totals.update(compare(Dochan(source).doc, Dochan(path).doc))
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    print(json.dumps(probe(parser.parse_args().corpus), indent=2))
