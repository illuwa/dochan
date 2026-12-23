# XLS 서식 잔여 항목과 차트 실물 스캔

2026-12-23. 공개 코퍼스만 조사했다. 표시값의 정답은 별도 Excel 저장값이며, 서식 문자열이나 차트 XML의 존재만으로 Excel 화면 동작을 판정하지 않는다. 이번 작업에는 출력 코드 변경이 없다.

## 기존 XLS 서식기 확인

`dochan/spreadsheet_format.py`의 `_currency_symbol`, `_format_code_tokens`, `_scientific_literal`은 지역 코드만 있는 `[$-412]`를 통화 기호로 내지 않는다. 백분율은 15 유효자리의 `Decimal`을 100배한 뒤 `ROUND_HALF_UP`과 천 단위 구분을 적용한다. 날짜 분기의 `has_time`은 시각을 함께 출력한다. XLS의 `FORMAT` 0x041E, XF 0x00E0, BIFF5 코드페이지 문자열은 `_format_number_with_format`을 거쳐 공용 서식기를 쓴다.

`tests/test_xls_format.py`의 XLS 배선 테스트와 `tests/test_xls_format_review.py`의 BIFF5 테스트, `tests/test_chart_format_revision.py`의 백분율 반올림 테스트가 있다. 공용 서식기 확인값은 `[$-412]#,##0.00`의 1234.5 → `1,234.50`, `#,##0.00%`의 1234.56789 → `123,456.79%`, `yyyy-mm-dd hh:mm:ss`의 45292.5 → `2024-01-01 12:00:00`이다. 따라서 백로그의 해당 구현 항목은 완료로 정리했다. 이는 이 조합 모두의 Excel 화면 실측을 뜻하지 않는다.

## 분수 표시값

`corpus/poi-src/test-data/spreadsheet/54686_fraction_formats.xls`의 각 열 354개 셀의 XF → FORMAT 매핑을 같은 이름 `.txt`의 열 제목과 대조했다. 아래 역슬래시는 XLS에 저장된 공백 이스케이프다. D·E는 사용자 FORMAT 레코드가 아닌 내장 서식 12·13이다.

| 열 | 캐시 제목 | 실제 서식 |
|---|---|---|
| D | 1Digit | `# ?/?` |
| E | 2Digit | `# ??/??` |
| F | 3Digit | `#\ ???/???` |
| G | Half | `#\ ?/2` |
| H | Quarter | `#\ ?/4` |
| I | Eight | `#\ ?/8` |
| J | Sixteenth | `#\ ??/16` |
| K | Tenth | `#\ ?/10` |
| L | 100th | `#\ ??/100` |
| M | Tika-1132 | `#\ ??/?????????` |

`scripts.probe_xls_fraction_excel`로 XLS 숫자·서식과 Excel 저장 텍스트를 비교하면 공백 정규화 후 3,540/3,540셀이 일치했다. 이 표에는 정수부 없는 `#/#`·`##/##`가 없다. 9개 공개 서식 테스트 파일에서 참조 셀과 공유 수식을 해석하는 `scripts.probe_chart_review_text_cache snapshot`의 Excel `TEXT()` 캐시 832행 중에도 정확히 이 두 서식은 0행이다. `NumberFormatTests.xlsx`의 `|#\:#/#|` 등은 정수부와 리터럴이 있는 별도 서식이므로 해당 정답으로 세지 않는다.

추가로 네 코퍼스의 XLS 721개에서 BIFF FORMAT과 OOXML 스프레드시트의 `xl/styles.xml` 사용자 numFmt를 전수 조사한 결과 정확히 `#/#` 또는 `##/##`인 서식은 발견되지 않았다. XLS 39개는 CFB 판독 실패로 제외됐다. 코퍼스에 없는 서식, 수식의 동적 생성이나 다른 형식의 정답까지 없다는 뜻은 아니다. 공개 파일에서 지정 서식과 그 Excel 저장 표시값이 연결된 표본을 찾지 못했으므로 두 표시값은 미검증으로 유지한다.

## 차트

`scripts.probe_chart_details`로 `corpus/poi-src`, `corpus/lo-src`, `corpus/generated`, `corpus/tika-test-docs`의 DOCX·PPTX·XLSX 및 해당 매크로·템플릿 확장자 2,725개를 조사했다. 54개는 ZIP 손상 또는 ZIP으로 열리지 않아 확인하지 못했다. 나머지에서 차트가 있는 파일 91개, 차트 파트 140개를 찾았다. 이는 OOXML 차트 파트를 대상으로 한 스캔이며 레거시 바이너리 차트를 OOXML chartEx 판정에 포함하지 않는다. `corpus/generated`는 비어 있었다.

| 대상 | 관찰과 판정 |
|---|---|
| chartEx 군집 막대·파레토·제목 `txData` | 해당 실물 0개. chartEx 3파트는 `chartex.docx`의 sunburst·boxWhisker, `forum-mso-de-138303.pptx`의 waterfall이다. OOXML 실물 판독 가능 범위에서 미발견이며 전체 규칙은 미검증. |
| `c:title`과 `autoTitleDeleted` 둘 다 없음 | 실제 15파트가 있다. dochan의 정규화 차트 제목 출력은 15개 모두 빈 문자열이다. 11개는 다중 계열, 4개는 단일 계열이지만 저장된 계열 제목이 없다. 독립적인 Excel 화면 제목 정답이 없어 자동 제목 규칙의 일치 여부는 판정할 수 없다. 구조상 후보가 없다는 뜻이 아니다. |
| 제목 삭제 | `chartTitle_noTitle.xlsx`의 `autoTitleDeleted val="1"`은 위 생략 사례에 넣지 않는다. |

스캔은 차트 파트의 네임스페이스·요소와 속성을 검사하고, 제목은 `scripts.probe_chart_details`의 `normalize_chart` 및 `chart_title` 결과로 확인했다. 15개 중 예를 들면 POI `WithChart.xlsx`의 `xl/charts/chart1.xml`은 두 계열이며, `65016.xlsx`의 같은 파트는 이름 없는 단일 계열이다. 차트 표시의 독립 화면 정답은 검사하지 않았다. 손상된 ZIP, OOXML 외 형식, 내장 패키지 및 비표준 확장자의 누락 가능성이 남는다.

## 남은 결정과 검증

기본 `# ?/?`의 Markdown 출력은 정렬 공백을 생략하지만, 리터럴 등을 포함한 토큰 경로는 Excel `TEXT()` 캐시의 공백을 보존한다. 어느 쪽을 바꿔 통일할지는 사용자 결정 사항으로 유지했다.

- `/usr/bin/python3 -m pytest tests/ -q`: 7,516 passed, 19 skipped, 14 xfailed.
- `.venv/bin/python -m ruff check dochan scripts tests`: 통과.
- 구현과 출력은 변경하지 않았으므로 전후 공개 코퍼스 출력 해시 대조는 해당하지 않는다.
