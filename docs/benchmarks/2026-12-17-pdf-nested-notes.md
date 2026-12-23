# PDF 중첩 표와 각주·미주 실물 대조

2026-12-17. 기준은 1.23.0(`b5a14ea`)이다. [지난 검증](2026-12-17-seven-elements.md)의 보류 1~4는 이번 규칙으로 다시 채점하지 않았다. 수집한 원본은 로컬 검증에만 쓴다.

## 판정

두 항목 모두 ⬜ 부분 지원을 유지한다. 개발용 HWPX·PDF에서 중첩 표의 모양·셀 내용·병합이 맞는 표는 14→30/105개다. 그중 부모 크기와 셀 좌표, 같은 셀 안의 순서까지 맞는 표는 6→14개다. 내부 실물 79쌍에서 중첩 표 **서명**은 26→27/66개다. 서명은 셀 전문 대조보다 약한 기준이다.

공개 보고서와 예시 12건에서 각주 71개와 미주 113개의 정의 및 본문 참조 189곳을 확인했다. 이 수치는 원문과 개별 대조한 선별 사례다. 별도 탐색에서 미주 제목이 있는 PDF 22건 중 16건은 여전히 미주 객체가 없었다. 내부 미주도 1개가 누락됐다.

## 중첩 표

정책브리핑에서 공공누리 제1유형이며 첨부 파일명이 확장자를 제외하고 같은 HWPX와 PDF를 짝지었다. HWPX 모델에서 부모 셀에 직접 들어 있는 표를 정답으로 삼았다. 개발 자료 346쌍 중 암호화 등으로 ERR가 있는 2쌍은 분모에서 제외했다. 추가 자료는 목록 102~118쪽에서 HWPX에 중첩 표가 있는 8쌍을 골랐다.

| 자료 | 정답 표 | PDF 자식 표 | 내용·병합 일치 | 부모 위치·순서까지 일치 | 내용 일치 표의 셀 수 | 그중 글자가 있는 셀 |
|---|---:|---:|---:|---:|---:|---:|
| 기존 개발 344쌍 | 74 | 17→23 | 6→14 | 6→11 | 122→157 | 99→130 |
| 추가 개발 8쌍 | 31 | 25→26 | 8→16 | 0→3 | 20→157 | 12→135 |

- 각 문서 안에서 행·열 수와 모든 셀의 NFKC 정규화 문자열에서 공백을 뺀 결과를 대조한다. 빈칸과 병합된 자리도 포함한다. 같은 내용이 반복되면 한 번씩만 대응시킨다.
- 이어서 모든 셀의 행·열 병합 길이, 바로 위 부모의 행·열 수와 셀 좌표, 해당 셀 안의 자식 표 순번을 차례로 비교한다. 같은 모양인 다른 부모의 식별, 전체 조상 경로, 표 앞뒤의 일반 문단 순서는 이 지표로 확인할 수 없다.
- 기존 자료 중 중첩 표가 없는 320문서에서 가짜 자식 표는 전후 모두 0개였다. 중첩 표가 있는 문서에는 잘못 나뉜 표도 남았다. 예를 들어 156791023은 PDF 자식 표가 11→13개로 늘어도 내용 일치는 7개 그대로다.

### 원문별 표 대조

| 공개 보도자료 | HWPX의 기대와 PDF 판정 |
|---|---|
| [156783815](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156783815) 1쪽 | 일정표의 점선 가로 경계를 읽어 2×3에서 3×3으로 복원했다. 내용·병합·위치가 맞는다. |
| [156783918](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156783918) 3쪽 | 점선 세부 행과 부분 세로선으로 2×4에서 4×5로 복원했다. 제목 가로 병합과 왼쪽 세로 병합을 포함해 일치한다. 다른 자식 표 1개는 누락됐다. |
| [156783781](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156783781) 11쪽 | 3×2 표 오른쪽 열의 점선 상자 2개가 맞는다. 글머리표 뒤 원 숫자의 조립 순서를 고쳤다. 나머지 6개는 중첩으로 연결되지 않았다. |
| [156783709](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156783709) · [156783710](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156783710) · [156784228](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156784228) | 점선 1×1 자식 표가 각각 1·1·2개 추가로 맞는다. 뒤 두 문서는 부모 크기가 다르다. |
| [156790921](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156790921) 3쪽 | 점선 외곽의 제목과 본문을 분리했다. 이전에 독립 표였던 10×10 표를 2×1 표 두 번째 행에 배치했다. 빈칸 7개를 포함한 100칸과 병합 범위가 맞는다. |
| [156791038](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791038) · [156791058](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791058) | 점선으로 둘러싸인 설명과 표제 상자 3개·2개를 연결했다. 앞 문서는 두 쪽의 부모가 2×1로 합쳐져 위치 점수에서 빠진다. |
| [156791120](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791120) 3쪽 | 열 사이마다 가운데 놓인 화살표가 있는 2×7·2×9 표는 세로 병합까지 일치한다. 화살표가 빠진 다른 열은 따로 남는다. 바깥 표는 8×1 중 네 행만 구분된다. |
| [156790780](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156790780) · [156790978](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156790978) · [156791023](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791023) · [156791121](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791121) | 추가 자료의 나머지 네 문서에서 각각 0/2, 0/1, 7/15, 0/3개가 맞는다. 쪽에 걸친 격자, 경계가 끊긴 행과 내용이 없는 작은 상자는 확정하기 어렵다. |

## 새 보류 자료 78쌍

규칙을 확정한 뒤 정책브리핑 목록 92~99쪽 163건에서 수집한 PDF 86건 중 HWPX 짝 78건을 한 번만 비교했다. 기존 묶음과 newsId·PDF SHA-256 중복은 없었다. 이 묶음으로 규칙을 재조정하지 않았다.
오름차순 newsId마다 LF를 붙여 연결한 목록의 SHA-256은 `63bf12042704e8fb8eabd02e69f5b7030d7b41c401f975b92d26fe5ec602e83b`이다.

**이 묶음에서 개선 폭은 0이었다.** 두 버전 모두 HWPX의 자식 표 5개에 대해 PDF에서 7개를 냈다. 내용과 병합은 2개(65칸 중 글자가 있는 칸 32개), 부모 위치와 형제 순서까지는 1개만 맞았다. 문서별 집계도 같았다.

| 공개 보도자료 | HWPX 정답과 PDF 판정 |
|---|---|
| [156791388](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791388) | 자식 1개가 내용·병합·위치·순서까지 일치했다. |
| [156791429](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791429) | 정답 2개, 검출 0개다. |
| [156791437](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791437) | 정답 2개, 검출 5개다. 그중 64칸짜리 표 1개가 내용과 병합까지 맞고 부모 위치는 달랐다. |
| [156791418](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791418) | 중첩 표가 없는 75문서에서 유일한 오탐 1개가 두 버전 모두에 있다. |
| [156791361](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156791361) | 원본 XML·HWPX 모델·PDF의 각주가 모두 1개이고 정의가 일치했다. 나머지 77건의 각주 오탐은 없었다. 78쌍 모두 미주가 없어 미주 복원율을 평가할 수 없다. |

## 각주와 미주

공백을 제외하고 NFC로 정규화한 정의 전체와 인용 쪽·번호·순서를 대조했다. 한국어 각주는 Poppler `pdftotext -layout`에서 하단 번호와 다음 번호 사이를 읽었다. 영문 미주는 `pdftohtml -i -xml -stdout`에서 제목, 번호 열과 글자 위치를 읽고 발행처 문단을 뺐다. Knox는 `pdftotext -layout`에서 Notes와 다음 쪽 나눔 표시 사이를 비교했다. 각각 Markdown의 정의가 한 번만 등장하는지, 인용 횟수가 맞는지도 확인했다.

| 원문 | PDF 쪽 | 정의 일치 전→후 | 정규화 글자 수 | 본문 참조 |
|---|---|---:|---:|---:|
| [KISTEP RES0220240025](https://www.kistep.re.kr/reportDownload.es?rpt_no=RES0220240025&seq=res_0026P%402) | 58 | 0→1/1 | 63 | 1 |
| [KISTEP RES0220250034](https://www.kistep.re.kr/reportDownload.es?rpt_no=RES0220250034&seq=res_0026P%404) | 47·51 | 0→3/3 | 79 | 3 |
| [KISTEP 43588](https://www.kistep.re.kr/boardDownload.es?bid=0031&list_no=43588&seq=1) | 9~25 | 0→20/20 | 868 | 20 |
| [KISTEP 43043](https://www.kistep.re.kr/boardDownload.es?bid=0031&list_no=43043&seq=1) | 3~23 | 0→45/45 | 2,632 | 45 |
| [KISTEP 94181](https://www.kistep.re.kr/boardDownload.es?bid=0031&list_no=94181&seq=1) | 5·22 | 1→2/2 | 143 | 2 |
| [Egmont 정책 브리프](https://fasos.maastrichtuniversity.nl/weekly/wp-content/uploads/2021/04/Collis-policy-brief.pdf) | 7 | 0→13/13 | 2,878 | 13 |
| [Pew 전자 도구](https://www.pew.org/-/media/assets/2018/09/electronic_tools_brief_v5.pdf) | 6 | 0→10/10 | 2,398 | 10 |
| [Pew 미네소타](https://www.pew.org/-/media/assets/2019/11/minnesota_uses_bonds_brief_final.pdf) | 4 | 0→17/17 | 1,848 | 17 |
| [UN ESCWA](https://digitallibrary.un.org/record/3978903/files/E_ESCWA_CL2.GPID_2021_POLICY_BRIEF.4-EN.pdf) | 9 | 0→21/21 | 2,101 | 21 |
| [EESI 자료](https://www.eesi.org/files/FactSheet_Fossil_Fuel_Externalities_2021.pdf) | 3 | 0→36/36 | 5,834 | 41 |
| [Knox College 예시](https://staff.knox.edu/agiffey/RefWorks_Word_Endnotes.pdf) | 2 | 0→2/2 | 177 | 2 |
| [Egmont EPB 61](https://egmontinstitute.be/app/uploads/2020/05/EPB61.pdf?type=pdf) | 7~8 | 0→14/14 | 2,114 | 14 |

- 위 12개 링크에서 받은 PDF를 다시 내려받아 검증본과 SHA-256이 일치함을 확인했다. 한국어 보고서에서 분리된 괄호, 글자 간격이 좁은 두 자리 번호, 구분선 위치와 줄바꿈을 확인했다. 5건 중 4건의 표지에는 기존의 텍스트 없음 경고가 있다.
- EESI는 1·6·25번을 반복 인용했고 13·14·15번처럼 쉼표로 이어지는 표지도 있다. Knox는 양쪽의 쪽 나눔 문구와 참고문헌이 남았다. EPB 61은 이산화탄소 등 화학식의 아래첨자 2가 미주 2번으로 잘못 연결되지 않았다.
- 별도로 `corpus/pdf-extra-notes`의 31건을 제목으로 검색했다. 22건에서 미주 제목을 찾았고 그중 6건에서 미주를 복원했다. 위 표에서 Knox는 이 묶음 밖이다. 제목만 있는 문서의 정답 개수는 확정하지 않았다. 2단 목록, 번호와 설명이 별도 줄에 인쇄된 목록 등이 남는다.
- 정책브리핑 기존 개발 자료는 원본 HWPX에 있는 각주 8개가 전후 모두 맞았다. 이전에 첫 숫자만 남던 참조 문자열에 닫는 괄호도 남는다. 내부 79쌍은 각주 6/6개(261자), 미주 0/1개, 각주·미주가 없는 77문서에서 오탐 0개다.

### 학술 문서와 글꼴

[Attention](https://arxiv.org/pdf/1706.03762) 1개, [BERT](https://arxiv.org/pdf/1810.04805) 6개, [GPT-3](https://arxiv.org/pdf/2005.14165) 11개,
[LaTeX 첨부형](https://raw.githubusercontent.com/latex3/tagging-project/6e72554ca27e58b6613cbaad5b64336a2a7dc11a/documentation/wtpdf/stem-article-2col-af.pdf)·[구조 트리형](https://raw.githubusercontent.com/latex3/tagging-project/6e72554ca27e58b6613cbaad5b64336a2a7dc11a/documentation/wtpdf/stem-article-2col-se.pdf) 각 1개와 [TUGboat 접근성 논문](https://www.latex-project.org/publications/2024-FMi-UFi-TUB-tb139mitt-deims24.pdf) 5개를 별도 대조했다.
정의 전문 및 표지와 직전 최대 10글자가 같은 쪽의 `pdftotext -raw` 결과에 각각 25/25개 존재한다. NFKC 정규화 후 공백과 소프트 하이픈을 뺐다. 이 검사는 복원한 각주를 대상으로 하며 문서의 모든 각주를 찾았음을 보장하지 않는다.

위첨자를 연결한 직후에는 정의 19개만 맞았다. BERT의 PDF 객체 735 등에서 `/Differences`가 코드 2를 `/fi`로 지정한 것을 확인했다. Type 1 글꼴에 명시된 합자와 따옴표를 적용해 나머지 6개도 맞았다. `ToUnicode`와 명시된 글자 폭을 우선한다. Attention 8쪽의 페이지 링크는 JSON에 보존하고 Markdown에서는 각주 구문을 링크로 다시 감싸지 않는다.

## 회귀 검증과 재현

- 정책브리핑 개발 자료와 pdf.js 실물 총 1,815개를 같은 조건으로 읽었다. 예외 0건, 오류·경고 목록 변경 0건이다. JSON 38건, 일반 텍스트 37건, Markdown 34건이 바뀌었고 모두 PDF였다.
- JSON이 달라진 정책브리핑 11개 중 6개는 중첩 표, 3개는 각주 표지다. 나머지 2개는 최상위 1×1 상자가 추가됐다. [156783900](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156783900)은 같은 HWP의 156자 상자와 일치하고, [156784075](https://www.korea.kr/briefing/pressReleaseView.do?newsId=156784075)는 HWPX를 열 수 없어 정답 대조에서 뺐다.
- pdf.js 자료 중 12개에서 각주 23개의 정의와 표지 주변 글자가 같은 쪽의 Poppler 결과와 맞았다. TraceMonkey 변형이 포함돼 독립된 원문 12종으로 세지 않았다. 나머지 15개는 Type 1 문자 대응이 바뀌었다. 공백을 뺀 NFKC 문자별 빈도의 절대차 합이 모두 감소했다. 이 지표로 어순과 서식까지 검증할 수는 없다.
- 내부 79쌍의 전체 표 서명 일치율은 0.6533→0.6544, 평균 셀 일치율은 0.9155, 평균 토큰 유사도는 0.9754였다. 내부 자료는 집계만 남겼다.
- Python 3.9.6 전체 7,512 통과, 19 건너뜀, 14 예상 실패. C 가속을 끈 PDF·Markdown 관련 테스트는 2,197 통과, 4 건너뜀. Ruff 통과. 기존·추가 개발 자료의 문서별 표·주석 집계는 두 실행 경로에서 일치했다.

```sh
python -m pytest tests/ -q
DOCHAN_DISABLE_ACCEL=1 python -m pytest tests/test_pdf*.py tests/test_probe_pdf*.py tests/test_markdown_runs.py -q
ruff check dochan scripts tests
python -m scripts.probe_pdf_nested corpus/press-pairs
python -m scripts.probe_pdf_nested corpus/press-pairs-pdf-extra
python -m scripts.probe_pdf_notes corpus/press-pairs
python -m scripts.probe_pdf_notes corpus/pdf-extra-notes --public
```

`probe_pdf_nested`는 기준 버전에도 같은 파일을 사용했다. `probe_pdf_notes --public`은 제목과 추출 개수만 찾는다. 위의 원문별 전문 대조는 별도로 실시했다. Poppler는 실물 검증에만 사용한다.
