# Markdown 파일 출력과 Office·PDF 변환 검증

2026-12-16, Python 3.9.6. 기준은 `ac8e112`이며 1.23.0의 [HWP 변경 추적과 PDF 수식 수정](2026-12-17-seven-elements.md) 전 측정이다.
공개 파일 13,034개 중 JSON과 일반 텍스트가 달라진 파일은 아래 두 개다.
오류·경고 목록의 해시는 전부 같았다. 출력이 같은 파일도 원본을 정확하게 변환했다는 뜻은 아니다.

## 값과 위치 대조

| 표본 | 독립적으로 읽은 근거 | 기대와 실제 | 판정 |
|---|---|---|---|
| POI `54288.xlsx` | 시트 XML에서 행 번호와 명시 주소를 읽고, 주소가 없으면 직전 열에 1을 더했다. 빈 셀도 한 열을 차지한다. `t="s"`인 셀은 `sharedStrings.xml`의 색인으로 문자열을 찾았다. | 비어 있지 않은 공유 문자열의 주소와 값이 함께 맞는 셀이 시트 순서대로 75→149/149, 46→83/83, 11→37/37이다. 합계 132→269/269다. | 이 파일의 공유 문자열 범위에서 통과. 숫자와 수식의 표시값은 이 측정에서 제외했다. |
| pdf.js `bug766086.pdf` 1쪽 | 원본 4번 객체의 링크 액션이 `/S /GoToR`, 파일명이 `../../0021/002156/215675E.pdf`, 목적지가 문자열 `/D (15)`다. | 기존에는 본문만 나왔다. 이제 파일명과 `destination: 15`가 페이지 끝에 한 번 남는다. 로컬 쪽 링크는 만들지 않는다. | 이름 목적지 1/1 통과. 외부 파일을 열지 않았다. 배열 목적지·유니코드 파일명·중복·입력 한도는 합성 테스트 범위다. |

XLSX는 빈 셀이 연속하는 경우 마지막 명시 주소를 기억한다. 다음 셀도 주소가 있으면 건너뛴 빈칸의 좌표를 해석할 필요가 없다.
일반·대형 시트의 100셀 합성 예제에서 `Cell` 생성 횟수는 각각 200→100회다. XFD 다음의 암시적 값은 출력하지 않고 진단을 남긴다.

DOCX는 캡션 결합용 원본 요소를 본문 파싱 범위에서만 공유한다. 주석 답글 연결에는 문단 ID만 넘긴다.
공개 DOCX 1,784개에서 JSON·일반 텍스트·진단 해시 차이는 없었다.
새 프로세스의 `import dochan` 전후로 추가된 모듈을 대조해 `email.policy`, `email.parser`, `ssl`, `urllib.request`가 초기 로딩에서 빠졌음을 확인했다.
시작 시간의 단축률은 측정하지 않았다.

## Markdown 파일 쓰기

같은 문서 모델을 두 작성기에 넘기고 쓰기마다 UTF-8 인코딩 후 SHA-256만 갱신했다.
기준·변경 파일 출력과 변경 후 `to_markdown()`의 해시가 모두 일치했다.
파싱을 끝내고 가비지 수집 후 `tracemalloc.start()`를 호출해 파일 쓰기 중 추가 할당의 최대값을 측정했다.
문서 모델, 프로세스 RSS, 디스크 버퍼는 이 수치에 포함되지 않는다.

| POI 파일 | 행 × 열 | 전체 바이트 | 한 번에 쓴 최대 바이트 전 → 후 | Python 추가 할당 피크 전 → 후(바이트) |
|---|---:|---:|---:|---:|
| `bug62181.xlsx` | 19,455 × 9 | 1,226,916 | 1,226,916 → 67 | 3,694,201 → 2,670 |
| `46904.xls` | 6,087 × 21 | 1,190,457 | 1,190,457 → 294 | 4,729,130 → 3,162 |

열 수를 구하려고 먼저 모든 행의 길이를 읽는다. 본문 표의 각 행은 다음 행의 셀을 렌더하기 전에 쓴다.
한 행이 매우 크거나 각주 안에 큰 표가 있는 경우 그만큼 메모리를 쓸 수 있다.
쓰기 도중 실패하면 직접 건넨 파일 객체에는 일부 결과가 남는다. CLI의 임시 파일 교체 방식은 유지했다.

## 강조 경계와 위첨자 표식

Markdown이 바뀐 1,383개 중 위의 XLSX와 PDF를 제외한 1,381개를 같은 모델에서 두 작성기로 다시 변환했다.
각 결과의 SHA-256이 해당 버전에서 수집한 값과 일치했고 변경본 파일 출력과 문자열 출력도 일치했다.
별표, 별표 이스케이프, `strong`·`em` 태그를 제거한 문자열은 모두 같았다.

`markdown-it-py` 3.0.0의 CommonMark 모드에 표와 취소선을 켜고
`scripts.probe_markdown_run_merge.literal_stars`로 글자로 남는 별표를 셌다.
변경된 1,381개에서 30,767→12,657개였다. 문서별로 1,320개에서 줄고 52개에서 같고 9개에서 늘었다.
늘어난 9개 문서의 해당 줄 10개를 렌더링해 보니 모두 위첨자 두 개가 각각
`<sup><strong>*</strong></sup>`와 `<sup><strong>**</strong></sup>`로 표시되었다.
원문의 각주 표식도 별표로 세므로 이 개수는 서식 오류 건수가 아니다.
별표가 반복되는 독립된 구분선은 기존 출력을 유지한다.

## 비교 범위와 재현

기준 소스에는 패키지 데이터인 `dochan/pdf/korean_spacing.json`과 `dochan/config.yaml`을 포함했다.
기준은 순수 Python, 변경본은 로컬 가속 모듈을 사용할 수 있는 상태이므로 시간 비교에는 사용하지 않았다.
정책브리핑 개발 자료와 POI·LibreOffice·pdf.js 5,948개, 공개 HWP·HWPX와 Tika 7,086개를 합쳤다.
보류 자료와 내부 문서는 제외했다. 변환 중 예외·시간 초과와 변경본의 JSON 직렬화 폴백은 각각 0건이다.

```bash
# BASE는 ac8e112의 패키지 데이터 포함 소스 폴더, OUT은 저장소 밖의 기록 폴더다.
python -m scripts.probe_output_speed collect corpus/press-pairs corpus/poi-src corpus/lo-src corpus/pdfjs-src corpus/hwp-public corpus/tika-test-docs --workers 6 --source "$BASE" --output "$OUT/before.json"
python -m scripts.probe_output_speed collect corpus/press-pairs corpus/poi-src corpus/lo-src corpus/pdfjs-src corpus/hwp-public corpus/tika-test-docs --workers 7 --output "$OUT/after.json"
python -m scripts.probe_output_speed compare "$OUT/before.json" "$OUT/after.json"
```

## 최종 테스트

| Python 3.9.6 실행 | 통과 | 건너뜀 | 예상된 실패 | 그 밖의 실패 |
|---|---:|---:|---:|---:|
| `python -m pytest tests/ -q` | 7,480 | 19 | 14 | 0 |
| `DOCHAN_DISABLE_ACCEL=1 python -m pytest tests/ -q` | 7,428 | 71 | 14 | 0 |

처음에는 일반 별표 구분선까지 이스케이프해 기존 테스트 두 건이 실패했다.
위첨자에만 적용하도록 범위를 좁힌 뒤 기존 테스트를 유지하고 독립 구분선 회귀 테스트를 추가했다.
`ruff check dochan scripts tests setup.py`와 공백 검사도 통과했다.
