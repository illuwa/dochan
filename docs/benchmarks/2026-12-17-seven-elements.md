# 1.23.0에서 검증한 지원표 7칸

2026-12-17, Python 3.9.6. 공개 실물에서 확인한 부분만 [지원표](../../README.md#supported-elements)에 반영했다.
문서 원본은 저장소에 넣지 않았다. 정책브리핑 표본은 공공누리 제1유형 보도자료의 newsId로 식별한다.

| 항목 | 독립 정답과 대조한 결과 | 판정 |
|---|---|---|
| HWP 변경 추적 | 변경 문단 19개의 최종 바이트 일치, 비공백 문단의 세 가지 보기 51/51 | ✅ 문단 안 삽입·삭제 |
| HWPX 변경 추적 | 변경 문단의 원문과 순서 97/97, PDF 최종본 대조 29/29 | ✅ 삽입·삭제 텍스트 |
| DOC 차트 | 종류와 제목 유무 2/2, 계열 3/3, 범주 9/9, 값 14/14 | ✅ 내장 Excel 차트 |
| PDF 수식 | 기존 별행 수식 8/8, 같은 논문 두 표현에서 각각 3/3 | ✅ 태그와 MathML이 있는 별행 수식 |
| PDF 본문 링크 | 678개 중 608개 연결, 연결한 문자열은 PDFium과 608/608 일치 | ✅ 위치를 확정할 수 있는 링크 |
| PDF 중첩 표 | 21개 중 6개 복원, 부모 위치까지 일치한 표는 5개 | ⬜ 누락과 순서 차이 |
| PDF 각주·미주 | 새 각주 0/3, 페이지 중간 미주 예시 0/2 | ⬜ 일반 텍스트로 남음 |

## 변경 추적

### HWP

공개 HWP 중 고용노동부의 2019년 3월 소규모 사업장 안전점검 자료, `korea-mid-30-7_…(축산원).hwp`,
[156784212](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156784212)의 변경 문단은 각각 8·6·5개다.
압축 해제한 ViewText와 BodyText에서 레코드 66·67·70을 직접 순회했다. 70의 12바이트 범위에서 상위 바이트 0x10은 삽입,
0x11은 삭제로 읽었다. 시작을 포함하고 끝은 제외하는 WCHAR 위치를 뒤에서부터 적용했다.
삭제만 뺀 67의 바이트가 19개 모두 저장된 BodyText와 같았다. 양쪽에 67이 없는 경우는 빈 값으로 비교했다.
끝 CR과 필드 제어를 제거하고 공백 문단을 제외한 17개에서 전체·최종·원본의 텍스트와 순서가 모두 맞았다.

156784212의 공백 문단은 67이 `20 00 0d 00`, 70이 `(0, 2, 0x10000001)`이다. HWPX에도 공백 뒤에
`insertEnd paraend="1"`이 있다. 원래 전체 보기에서 범위 경고, 원본 보기에서 오류가 발생했다.
공백만 있는 문단 전체를 삽입하고 실제 CR까지 포함한 이 경우에만 끝 위치를 보정했다. 세 모드 모두 진단이 사라졌다.
같은 묶음의 HWP 111개 중 변경 추적 문서의 ViewText 최종 투영 대조가 0/1에서 1/1이 됐다.
공개 HWP 탐색기에서 읽은 5,363개 중 변경 추적 3개도 모두 저장 본문과 일치했다.
내부 HWP·HWPX 76쌍의 수정 전후 비교 결과 파일은 동일했다.

### HWPX

제품의 변경 추적 처리기를 사용하지 않고 `Contents/section*.xml`에서 종류·Id별 활성 구간을 추적했다.
`hp:t`의 텍스트와 자식 뒤 문자열을 전체 보기에는 모두 넣고 최종에서는 삭제, 원본에서는 삽입을 뺐다.
표 안 문단을 먼저 비교하도록 `hp:p` 종료 순서로 공백뿐인 문단을 제외하고 모델과 대조했다.

| newsId | 전체·최종·원본의 비공백 문단 수 | 그중 변경 표식이 직접 있는 문단의 원문 일치 |
|---|---|---|
| [156782881](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156782881) | 55·55·54 | 14·14·13 |
| [156782882](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156782882) | 60·42·48 | 21·15·11 |
| 156784212 | 190·190·190 | 3·3·3 |

세 모드의 전체 문단은 원문 878/884, 공백 제거 후 884/884가 같았다. 차이는 변경 표식이 없는 두 문단의 공백이다.
앞 두 문서에서 서식 변경 10건과 27건은 진단으로 남았다. 두 PDF를 `pdftotext -layout`으로 읽어 NFKC 정규화와 공백 제거 후
최종 변경 문단 29개가 모두 들어 있음을 확인했다. 156782882에서 Poppler 구문 경고가 두 건 발생했다.
원본 보기는 바이트와 XML 기준이며 한컴의 모두 취소 저장본과 서식 재현은 검증하지 않았다.

## DOC 내장 차트

The Document Foundation의 공개 첨부를 사용했다. 별도 환경의 olefile 0.47로 ObjectPool의 Workbook을 열고
BIFF 레코드 길이와 종류를 리틀 엔디언으로 읽었다. 계열과 제목은 SeriesText, 범주는 SIIndex 2의 LABEL,
수치는 SIIndex 1의 NUMBER에서 읽어 차트 표와 비교했다.

- [112850](https://bugs.documentfoundation.org/attachment.cgi?id=112850)의 `_1483902511`은 원형 차트다.
  제목(0x4081)의 `Projected Market Share by Audience`와 계열(0x3090)의 `Projected Market Share by Target Audience`가 구별된다.
  Enterprise·Small Business·Individual·Government가 차례로 0.53·0.32·0.05·0.09로 나왔다.
- [81325](https://bugs.documentfoundation.org/attachment.cgi?id=81325)의 `_1433463635`는 제목 없는 3차원 세로 막대 차트다.
  2010~2014년 Projected Revenue와 Estimated Costs는 각각 200000/250000, 240000/260000, 280000/280000,
  300000/280000, 390000/285000이다. 문서의 일반 표와 별도로 내장 차트에서 나온 표를 확인했다.
- [79204](https://bugs.documentfoundation.org/attachment.cgi?id=79204)는 LibreOffice 차트 패키지로 미지원이다. MS Graph는 DOC 실물 검증에서 제외했다.

## PDF 별행 수식

LaTeX 프로젝트의 [첨부 MathML 판](https://raw.githubusercontent.com/latex3/tagging-project/6e72554ca27e58b6613cbaad5b64336a2a7dc11a/documentation/wtpdf/stem-article-2col-af.pdf)과
[구조 트리 판](https://raw.githubusercontent.com/latex3/tagging-project/6e72554ca27e58b6613cbaad5b64336a2a7dc11a/documentation/wtpdf/stem-article-2col-se.pdf) 1쪽 2.1절의 나머지 연산식, 두 행의 연립식, 행렬 곱을 대조했다.
기대값은 `scripts.probe_pdf_formulas.expected_formulas()["bug1997343.pdf"]`의 비어 있지 않은 3개다.
같은 모듈의 `normalize_latex`로 간격을 정리해 명령·위첨자·식 번호·행렬 순서를 비교했다.
첨부 판은 3/3, 구조 트리 판은 2/3에서 3/3으로 개선됐다. 후자의 164·194번 객체는
`mtext` 아래 PDF 2.0 표준 `Lbl`이며 각각 MCID 94·114를 가리킨다. 단일 MCR일 때만 식 번호를 읽는다.
다른 네임스페이스나 복수 참조는 본문에 둔다.

pdf.js 6개 문서의 별행 수식 8개도 위치와 의미가 일치했다. 검증기가 Form XObject를 생략해
`bug1997343.pdf`의 본문 조각 번호가 어긋나던 문제를 수정했다. 수식에 속하지 않은 조각의 글자 비교를 유지했다.
문장 속 기호와 태그 없는 수식의 구조 복원은 검증 범위 밖이다.

## PDF 보류 검증

`press-pairs-holdout4`의 PDF 217개 중 HWPX 짝은 200개다. 이전 세 번째 묶음과 겹친 156781933 한 건에는
링크·중첩 표·각주가 없다. 중복 제외 시 새 PDF 216개, 새 짝 199개다. 아래는 중복을 포함한 원 실행 집계다.
이 묶음에서 링크·중첩 표·각주 규칙을 조정하지 않았다. 다음 규칙 평가는 별도 표본을 사용한다.

### 링크

pdf.js 983개 중 비교 대상 링크 678개에서 PDFium 기준 불일치와 출력 손실은 0건이다.
연결을 보류한 70개 중 실제 글자가 그려진 것은 31개다.
보류 묶음의 주석 30개 중 156781634의 1개에는 액션과 목적지가 없다.
목적지가 있는 29개 중 4개는 본문, 25개는 페이지 끝에 남았다.
156781702·156781718은 동일 URL의 HWPX 표시 글자와 일치했다.
156781707의 1·3쪽은 PDFium 중심 기준으로 마침표가 빠지거나 빈 값이었지만
원본 URI와 두 쪽의 Poppler 추출 글자가 모두 `http://koreaweeks.com`으로 출력과 같았다.
이 두 건은 PDFium 일치로 세지 않았다.

### 중첩 표

HWPX와 PDF에서 자식 표의 행·열 수와 행 우선 셀 문자열을 NFKC 정규화하고 공백을 제거해 짝지었다.
부모 표의 행·열 수와 포함 셀 좌표는 따로 비교했다.

| newsId | HWPX 자식 표 | PDF에서 일치한 자식 표 | 부모 위치와 순서 |
|---|---:|---|---|
| 156781513 | 2 | 2×4 두 개 | 같은 부모 셀 안에서 순서 반대 |
| 156781517 | 1 | 4×2 | 일치 |
| 156781528 | 3 | 9×4 | 부모 5×5가 7×7로 달라짐 |
| 156781661 | 1 | 7×11 | 일치 |
| 156781902 | 1 | 11×4 | 일치 |
| 156781521·156781527·156781882 | 5·6·2 | 없음 | 비교 불가 |

복원된 여섯 표는 빈 칸을 포함해 181/181셀, 내용이 있는 칸은 133/133셀이 일치했다.
중첩 표가 없는 192개에서 오탐은 없었으며 그중 PDF 진단이 있는 문서는 3개다.

### 각주와 미주

156781881의 HWPX 하단 각주 세 개는 정규화 길이 25·40·33자다. PDF에 텍스트가 모두 남았지만 각주 객체는 0개였다.
나머지 199개에서는 각주 오탐이 없었다. 개발 자료의 [기존 각주 8건](2026-10-04-pdf-note-body-real-docs.md)과 구분한다.
[Knox College 예시](https://staff.knox.edu/agiffey/RefWorks_Word_Endnotes.pdf) 2쪽 Notes 아래 두 항목도 제목과 쪽수가 본문에만 남았다.
뒤에 페이지 나눔 예시와 참고문헌이 이어진다. [freeculture.pdf의 장별 미주 222개](2026-10-02-pdf-next-fix-real-docs.md)와 배치가 다르다.

## 회귀 비교와 재현 명령

`ac8e112`와 비교해 공개 HWP 5,487개, HWPX 2,046개, PDF 1,358개를 전후 변환했다.
8,891개 모두 실행 실패가 없었다. JSON이 달라진 파일은 156784212.hwp(범위 진단 해소)와
`bug766086.pdf`(외부 문서 참조 보존) 두 개다. 일반 텍스트는 후자에서만 달랐다.
Markdown은 [강조 처리 변경](2026-12-16-output-office-pdf.md)을 포함해 1,364개가 달랐다.

기존 공개 문서 묶음과 동일한 newsId를 사용한다. PDF 링크 대조용 PDFium과 pdfminer.six는 저장소 밖 검증 환경에서만 사용한다.
보류 묶음 명령은 당시 측정 방법을 기록한 것이다.

```bash
python -m scripts.probe_hwp_polish_revisions corpus/hwp-public
python -m scripts.probe_hwp_polish_revisions corpus/press-pairs
python -m scripts.compare_hwp_pairs test_pairs/
python -m scripts.probe_pdf_formulas corpus/pdfjs-src/test/pdfs
OUT="$(mktemp -d)"
python -m scripts.probe_pdf_link_boundaries corpus/pdfjs-src/test/pdfs --output "$OUT/links.json"
python -m scripts.probe_pdf_press_links corpus/press-pairs-holdout4 --output "$OUT/press-links.json"
python -m scripts.probe_pdf_notes corpus/press-pairs-holdout4
python -m pytest tests/
```
