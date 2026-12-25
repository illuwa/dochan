"""괘선 없는 PDF 표의 텍스트 정렬 탐지."""
from dochan.pdf.content import Fragment, assemble_lines
from dochan.pdf.text_tables import detect_text_tables


def _lines(rows):
    fragments = []
    for row, values in enumerate(rows):
        for col, value in enumerate(values):
            if value:
                fragments.append(Fragment(20 + 80 * col, 700 - 14 * row,
                                          20, 10, value, 5, order=len(fragments)))
    return assemble_lines(fragments)


def test_three_aligned_rows_become_three_column_table():
    lines = _lines([("Name", "Age", "City"), ("Ada", "30", "Seoul"),
                    ("Bob", "41", "Busan")])
    table, consumed = detect_text_tables(lines, page_number=4)[0]
    assert consumed == {0, 1, 2}
    assert [[cell.text for cell in row] for row in table.rows] == [
        ["Name", "Age", "City"], ["Ada", "30", "Seoul"], ["Bob", "41", "Busan"]]
    assert table.rows[0][0].provenance.page == 4
    assert table.rows[0][0].paragraphs[0].provenance.page == 4


def test_two_rows_do_not_form_table():
    assert detect_text_tables(_lines([("A", "B"), ("C", "D")])) == []


def test_single_segment_interrupts_run():
    lines = _lines([("A", "B"), ("C", "D"), ("Body", ""),
                    ("E", "F"), ("G", "H"), ("I", "J")])
    table, consumed = detect_text_tables(lines)[0]
    assert consumed == {3, 4, 5}
    assert lines[2].text == "Body"


def test_misaligned_candidate_ends_an_existing_table():
    fragments = [Fragment(x, 700 - 14 * row, 20, 10, text, 5,
                          order=row * 3 + col)
                 for row, values in enumerate((("A", "B", "C"),
                                               ("D", "E", "F"),
                                               ("G", "H", "I"),
                                               ("J", "K", "L")))
                 for col, (x, text) in enumerate(zip(
                     (20, 100, 180) if row < 3 else (20, 300, 380), values))]
    lines = assemble_lines(fragments)
    table, consumed = detect_text_tables(lines)[0]
    assert table.row_count == 3
    assert consumed == {0, 1, 2}
    assert lines[3].text == "J K L"


def test_repeated_bullets_do_not_form_table():
    lines = _lines([("•", "First"), ("•", "Second"), ("•", "Third")])
    assert detect_text_tables(lines) == []


def test_each_row_must_hit_two_distinct_columns():
    fragments = [Fragment(x, y, 0.5, 10, text, 5, order=index)
                 for index, (x, y, text) in enumerate((
                     (20, 700, "A"), (21, 700, "B"), (80, 700, "one"),
                     (20, 686, "C"), (100, 686, "two"),
                     (20, 672, "D"), (100, 672, "three")))]
    assert detect_text_tables(assemble_lines(fragments)) == []


def test_21_segments_are_skipped():
    fragments = [Fragment(i * 30, 700, 2, 10, str(i), 5, order=i)
                 for i in range(21)]
    lines = assemble_lines(fragments)
    assert detect_text_tables(lines * 3) == []


def test_row_and_group_caps():
    lines = _lines([(str(i), str(i + 1)) for i in range(501)])
    detected = detect_text_tables(lines)
    assert detected and all(table.row_count <= 500 for table, _ in detected)
    assert detect_text_tables(lines * 10) == []


def test_character_spaced_label_cells_are_merged_not_split_into_columns():
    # 글자마다 따로 놓인 "성명 / 홍길동" (자간 벌림) 이 글자별 열이 되면 안 된다 (관문 감수)
    fragments = []
    for row, name in enumerate(("홍길동", "김철수", "이영희")):
        y = 700 - 14 * row
        x = 20
        for ch in "성명":
            fragments.append(Fragment(x, y, 10, 10, ch, 5, order=len(fragments)))
            x += 12
        x = 120
        for ch in name:
            fragments.append(Fragment(x, y, 10, 10, ch, 5, order=len(fragments)))
            x += 12
    table, consumed = detect_text_tables(assemble_lines(fragments))[0]
    assert [[cell.text for cell in row] for row in table.rows] == [
        ["성명", "홍길동"], ["성명", "김철수"], ["성명", "이영희"]]


def test_numbered_and_hangul_lists_are_not_tables():
    assert detect_text_tables(_lines([("1.", "첫째 항목"), ("2.", "둘째 항목"), ("3.", "셋째 항목")])) == []
    assert detect_text_tables(_lines([("가.", "첫째"), ("나.", "둘째"), ("다.", "셋째")])) == []
    assert detect_text_tables(_lines([("①", "첫째"), ("②", "둘째"), ("③", "셋째")])) == []


def test_text_left_of_the_first_column_is_kept_in_the_first_cell():
    lines = _lines([("A1", "B1", "C1"), ("A2", "B2", "C2"), ("A3", "B3", "C3")])
    extra = assemble_lines([Fragment(5, 700 - 14 * 3, 20, 10, "LOST", 5, order=100),
                            Fragment(100, 700 - 14 * 3, 20, 10, "A4", 5, order=101),
                            Fragment(180, 700 - 14 * 3, 20, 10, "B4", 5, order=102)])
    table, consumed = detect_text_tables(lines + extra)[0]
    assert consumed == {0, 1, 2, 3}
    assert "LOST" in " ".join(cell.text for row in table.rows for cell in row)


def test_large_table_detection_stays_fast():
    from conftest import assert_cpu_scaling

    def prepare(rows):
        lines = _lines([tuple("r%dc%d" % (r, c) for c in range(20)) for r in range(rows)])
        return lambda: detect_text_tables(lines)

    table, consumed = prepare(500)()[0]
    assert table.row_count == 500 and table.col_count == 20
    # 표 하나의 행 상한(500) 안에서 잰다. 행이 8배면 시간도 약 8배다.
    # 행마다 앞의 행 전체로 열을 다시 세면 약 64배가 된다.
    assert_cpu_scaling(prepare, 60, 480, 22.0)


def test_space_encoded_at_a_fragment_boundary_is_kept_in_the_cell():
    # "New " + "York" 처럼 조각 경계에 든 공백은 셀 텍스트에 남아야 한다 (codex P2)
    fragments = []
    for row, tail in enumerate("ABC"):
        y = 700 - 14 * row
        fragments.append(Fragment(20, y, 22, 10, "New ", 5, order=len(fragments)))
        fragments.append(Fragment(42, y, 20, 10, "York", 5, order=len(fragments)))
        fragments.append(Fragment(120, y, 10, 10, tail, 5, order=len(fragments)))
    table, _ = detect_text_tables(assemble_lines(fragments))[0]
    assert [cell.text for cell in table.rows[0]] == ["New York", "A"]


def test_prose_with_word_gaps_below_twice_the_real_space_width_is_not_a_table():
    # 조각의 실제 공백 폭(6)이 크면 10pt 간격은 단어 사이일 뿐이다 — 대용값(5) 기준으로 표가 되면 안 된다
    fragments = []
    for row, (a, b) in enumerate((("이 문장은", "표가 아니다"), ("다음 줄도", "마찬가지다"), ("세 번째", "줄이다"))):
        y = 700 - 14 * row
        fragments.append(Fragment(20, y, 40, 10, a, 6, order=len(fragments)))
        fragments.append(Fragment(70, y, 40, 10, b, 6, order=len(fragments)))
    assert detect_text_tables(assemble_lines(fragments)) == []
