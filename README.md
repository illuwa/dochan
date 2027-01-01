<p align="center">
  <h1 align="center">dochan (독한)</h1>
  <p align="center">
    <strong>독한 native 문서 파서 — AI/LLM 최적 Markdown 변환</strong>
  </p>
  <p align="center">
    The toughest Korean document parser. HWP/HWPX/Office/PDF → Markdown, JSON, Plain Text.
  </p>
  <p align="center">
    <a href="https://pypi.org/project/dochan/"><img src="https://img.shields.io/pypi/v/dochan?color=blue&cacheSeconds=60" alt="PyPI"></a>
    <a href="https://pypi.org/project/dochan/"><img src="https://img.shields.io/badge/python-3.9%2B-blue" alt="Python 3.9+"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
    <a href="https://github.com/illuwa/dochan/stargazers"><img src="https://img.shields.io/github/stars/illuwa/dochan?style=social" alt="GitHub Stars"></a>
  </p>
    <p align="center"><strong>Current stable version: 1.24.3</strong></p>
</p>

---

## What is dochan?

**dochan**(독한)은 한글(HWP/HWPX)과 Office 문서를 native로 파싱하여 AI/LLM이 바로 사용할 수 있는 Markdown으로 변환하는 Python 파서입니다.

- `doc` (문서) + `한` (韓, 한국) = **dochan** — "독한 파서"라는 더블 미닝
- HWP 5.0 바이너리 + HWPX(OWPML) XML + Office OOXML/legacy binary + PDF(텍스트·표·읽기 순서) 네이티브 지원
- 실물 문서로 검증하고, 검증 문서를 계속 늘린다(2027-01-01 기준): 공개 HWP·HWPX 7,076개, 정책브리핑 보도자료 PDF 1,359건(규칙 조정용 375·보류 검증용 984, 이 중 1,315건은 같은 문서의 HWPX 나 HWP 와 짝),
  Apache POI·LibreOffice 의 Office 실물 4천여 개, pdf.js PDF 983개, 내부 HWP·HWPX·PDF 80쌍. 정답지는 같은 문서의 다른 형식, 한컴오피스·PowerPoint 실측, 공개 테스트 기대값,
  제품 코드와 분리된 독립 해독기, PDF 렌더 판독 라벨이다 — [검증 코퍼스와 정답지](docs/VALIDATION.md), 칸별 기록은 [`docs/benchmarks/`](docs/benchmarks/)
- 공개 OOXML fixture 50개의 고정 SHA-256 corpus와 형식별 회귀 테스트(5,000개 이상)로 지속 검증
- 한글·Office 변환이 빠르다: 같은 파일·같은 환경에서 HWP 는 pyhwp 보다 9.4배, DOCX·XLSX 는 markitdown 보다 약 5배 빠르다. PDF 는 순수 파이썬 도구(pypdf·pdfminer·pdfplumber)보다 6~12배 빠르지만
  C 엔진(PyMuPDF)보다는 아직 2.3배 느리다(가속 휠 기준) — [Performance](#performance)
- 꾸준히 갱신한다: 2026-04 첫 배포 이후 PyPI 에 30회 넘게 배포했고, 배포마다 무엇이 바뀌었고 어떤 실물로 확인했는지 [CHANGELOG](CHANGELOG.md)와 `docs/benchmarks/` 에 남긴다

```python
from dochan import Dochan

doc = Dochan("공문서.hwp")
print(doc.to_markdown())
```

## Features

| 기능 | 설명 |
|------|------|
| **HWP + HWPX + Office + PDF** | HWP/HWPX, Office OOXML(.docx/.pptx/.xlsx), legacy Office(.doc/.ppt/.xls), PDF(.pdf)를 native parser로 파싱 |
| **PDF 텍스트·표 추출** | CTM(그래픽 상태) 기반 좌표 레이아웃으로 문단·읽기 순서를 복원하고, 벡터 괘선으로 표(병합 셀·셀 안 중첩 표·페이지에 걸친 표 포함)를 재구성. 줄바꿈으로 갈라진 한글 어절은 문자 통계 모델로 공백을 복원. 괘선 없는 표는 `pdf_text_tables=True` 옵션(실험적)으로 텍스트 정렬 기반 추정. 반복 머리글/바닥글, 주석(코멘트), 내부·외부 링크, 세로쓰기, LZW·TIFF predictor, 표준 암호화(빈 암호·사용자 암호) 지원. 스캔 PDF 는 이미지 추출+OCR 로 처리 |
| **legacy Office 구조 해석** | `.doc`·`.ppt`·`.xls` 를 Microsoft 공개 명세대로 해석해 서식·병합 셀·중첩 표·각주·주석·변경 추적·그림·하이퍼링크·노트·차트·수식(Equation 3.0)을 복원 |
| **암호화 문서** | OOXML(Standard/Agile), DOC·XLS(XOR·RC4·CryptoAPI), PPT(RC4 CryptoAPI), PDF(사용자 암호), HWP 배포용 문서, HWP 열기 암호(레거시 DES), HWPX 열기 암호. 암호는 `password=`, CLI `--password-stdin` 또는 `DOCHAN_PASSWORD` 로만 받는다 |
| **차트** | DOCX·PPTX·XLSX·XLS·PPT·HWPX 차트의 제목·종류·축 제목·데이터를 표로 |
| **Markdown 출력** | 제목, 표, 서식(bold/italic), 수식까지 AI가 바로 쓸 수 있는 Markdown |
| **표 파싱** | 셀 병합, 중첩 표, 좌표 배치 지원 |
| **서식 보존** | CharShape 기반 bold/italic/글자크기 → TextRun 연결 |
| **제목 자동 감지** | Style 이름 + 글자 크기 기반 heading 레벨 판별 |
| **수식 LaTeX** | HWP 수식 스크립트, DOCX·PPTX OMML, DOC·PPT MathType(MTEF) → LaTeX |
| **JSON / Plain Text** | Markdown 외 구조화 JSON, 플레인 텍스트 출력 |
| **OCR (선택)** | Tesseract 연동, 이미지 속 텍스트 추출 |
| **CLI** | `dochan convert 문서.hwp` 한 줄로 변환 |
| **배치 처리** | 디렉토리 단위 병렬 변환 |
| **보안** | Zip Bomb, XXE, Path Traversal, 메모리 폭발 방어. 손상 ZIP의 중앙 디렉터리 복구와 필수 본문 부품 검증 |

## Performance

같은 파일을 같은 환경(Apple M5 Pro, Python 3.12, 도구 순서를 바꿔 3회 측정한 중앙값)에서 다른 변환 도구와 함께 쟀다. 배수는 두 도구가 모두 성공한 파일만 합산한 값이다.
dochan 은 저장소 소스를 `DOCHAN_BUILD_ACCEL=1` 로 빌드한 상태(PDF 내용 스트림·줄 조립, XML 검사, JSON 출력의 선택적 C 확장과 대형 XLS 시트의 Rust 확장 `_xls_sheet_rust` 포함)다.

| 형식(무작위 표본) | 상대 도구 | dochan | 상대 | dochan 속도 |
|---|---|---:|---:|---|
| HWP (300개) | pyhwp | 3.1초 | 28.9초 | 9.4배 빠름 |
| DOCX (300개) | markitdown | 1.0초 | 5.4초 | 5.4배 빠름 |
| XLSX (200개) | markitdown | 2.5초 | 13.4초 | 5.4배 빠름 |
| XLS (200개) | markitdown | 4.9초 | 14.9초 | 3.1배 빠름 |
| PPTX (200개) | markitdown | 0.8초 | 1.2초 | 1.6배 빠름 |
| PDF (300개) | pypdf / pdfminer.six / pdfplumber / markitdown | 3.4초 | 20.1 / 34.2 / 41.5 / 47.1초 | 6.0 / 10.1 / 12.4 / 14.1배 빠름 |
| PDF (300개) | PyMuPDF | 3.4초 | 1.5초 | **2.3배 느림** |

이 표본에서 dochan 이 예외로 멈춘 파일은 0개다(다른 도구는 2~20개). 2026-10-04 측정에서는 PDF 가 PyMuPDF 보다 9.4배 느렸고, 선택적 C 가속(내용 스트림·글자 연산·객체 파서·줄 조립·표 복원·글꼴 준비·각주/제목·AES·괘선 전달·셀 글 조립)으로 2.3배까지 좁혔다(2026-11-01).

2026-11-02 에는 PDF 밖의 모든 형식에 공통으로 걸리는 단계를 줄였다. JSON 출력은 새 C 모듈(들여쓰기 직렬화)로 형식과 무관하게 51~59% 짧아졌고(XLS 720개 35.1 → 12.9초), HWPX 파싱은 약 17%, HWP 파싱은 약 11% 빨라졌다(한가한 장비 교대 3회 중앙값, 공개 코퍼스 14,491건 출력 해시 동일).
기록은 [속도 4차 통합 재측정](docs/benchmarks/2026-11-02-round4-integration.md)에 있다.

2026-11-04(1.20.0)에는 `_cjson` 이 `str` 하위 클래스(XLS 셀 문자열 등)를 Python 폴백 없이 직접 이스케이프해 스프레드시트 JSON 이 또 약 14~15% 빨라졌다(스프레드시트 247개, 한가한 장비 교대 3회 중앙값: Python 3.12 7.58 → 6.54초, 공개 코퍼스 14,491건 출력 해시 동일, [기록](docs/benchmarks/2026-11-04-json-str-subclass.md)).
2026-12-02(1.22.0)에는 가속 휠에 대형 XLS 시트(BIFF 64 KiB 이상)의 셀 레코드를 읽는 Rust 확장 `_xls_sheet_rust`(pyo3)가 들어갔다 — 공개 XLS 721개 5회 교대 측정에서 전체 파싱 −17.87%, 대형 27개 −22.27%(출력·진단 721/721 일치, `DOCHAN_XLS_RUST=0` 이나 `DOCHAN_DISABLE_ACCEL=1` 이면 파이썬 파서로 폴백).
같은 릴리스의 `Document._find_recursive`·`find_all` import 지연 캐시는 표 셀·캡션·머리글/각주마다 일어나던 재귀 호출의 import 비용을 없애 press-pairs HWP 120개를 12회 교대로 재면 변환이 −6.5%(12/12 회 모두 감소, 출력 해시 동일)다.
기록은 [XLS Rust](docs/benchmarks/2026-11-29-xls-rust.md)·[게시된 휠 측정](docs/benchmarks/2026-12-02-xls-rust-pypi-1.22.0.md)·[import 캐시](docs/benchmarks/2026-12-02-document-find-cache-pypi-1.22.0.md)에 있다.

2026-12-31(1.24.1)에는 9개 형식의 Python 반복 비용을 줄였다. 공개 문서 15,198개를 최적화 직전 코드와 비교하면 CPU 가 실행한 명령어 수가 DOCX 39.8%, HWPX 23.8%, PPTX 21.4%, PPT 14.4%, XLSX 12.9%, XLS 10.5%, HWP 9.7%, DOC 8.1%, PDF 1.6% 적다(가속 켬, Python 3.9, Markdown·JSON·진단 해시 동일).
명령어 수는 실행 시간이 아니므로 이 비율만큼 빨라졌다는 뜻은 아니다. 실행 시간은 재지 않았고, 위 비교표도 1.24.1 이전에 잰 값 그대로다([기록](docs/benchmarks/2026-12-29-python-hot-paths.md)).

PDF 는 아직 약점이다. PyMuPDF 는 C 엔진이고(AGPL 이라 가져다 쓸 수 없다) `get_text()` 는 글자만 뽑는 반면, dochan 은 표·제목·링크·각주까지 복원하고 Markdown 을 만든다.
글꼴·좌표까지 뽑는 `get_text("dict")` 나 표 복원 `find_tables()` 와 비교하면 순위가 바뀐다. **`pip install dochan` 의 순수 Python 휠은 가속이 없어** PDF 가 PyMuPDF 보다
약 11배 느리다(순수 16.9초). 1.16.3 부터는 Linux x86_64·aarch64 와 macOS arm64·x86_64 에 가속 휠이 함께 배포되어 `pip install dochan` 만으로 위 수치가 되고, 휠이 없는 환경은 순수 Python 으로 자동 폴백한다(`DOCHAN_DISABLE_ACCEL=1` 로 끌 수 있다).
정확도는 같은 문서의 HWPX 를 정답으로 PDF 도구 6종과 대조했다([기록](docs/benchmarks/2026-10-31-quality-vs-competitors.md)). 측정 방법·한계·재현 명령은
[속도 비교 기록](docs/benchmarks/2026-10-31-speed-comparison.md)과 [PDF 재측정](docs/benchmarks/2026-11-01-speed-comparison-pdf.md)에 있다(`python -m scripts.bench_converters`).

## Installation

```bash
pip install dochan
```

OCR 기능이 필요한 경우(Python 3.11 이상):
```bash
pip install "dochan[ocr]"
brew install tesseract tesseract-lang  # macOS
```

## Quick Start

### MCP (stdio)

MCP 클라이언트에서 로컬 문서를 읽으려면 `dochan`을 설치하고 서버를 등록합니다.
별도 MCP 패키지는 필요하지 않습니다. 예를 들어 클라이언트의 MCP 설정에 다음을 추가합니다
(`command`는 설치된 실행 파일의 절대 경로로 바꿀 수 있습니다).

```json
{
  "mcpServers": {
    "dochan": { "command": "dochan", "args": ["mcp"] }
  }
}
```

`convert_document` 도구에 절대 파일 경로 `path`를 전달합니다. `format`은
`markdown`(기본), `text`, `json`이며 `ocr`, `pdf_text_tables`, `revision_mode`도
선택할 수 있습니다. OCR은 별도 설치가 필요합니다. 파싱 경고는 결과에 함께 반환하고,
실패는 MCP 도구 오류로 반환합니다. 서버는 실행 사용자 권한으로 로컬 파일을 읽으므로
신뢰하는 MCP 클라이언트에서 사용하세요. 문서 암호 입력과 HTTP 전송은 지원하지 않습니다.

### Python API

```python
from dochan import Dochan

# HWP, HWPX, DOC, PPT, XLS, DOCX, PPTX, XLSX, PDF
doc = Dochan("보고서.hwp")

# AI/LLM용 Markdown
markdown = doc.to_markdown()

# 구조화 JSON
json_str = doc.to_json()

# 플레인 텍스트
text = doc.to_plain_text()

# 큰 표가 있는 문서는 필요한 형식만 파일에 직접 쓰기
with open("보고서.md", "w", encoding="utf-8") as fp:
    doc.write_markdown(fp)
with open("보고서.json", "w", encoding="utf-8") as fp:
    doc.write_json(fp, indent=2)

# 요소별 접근
for table in doc.find_all('table'):
    print(f"표: {table.row_count}행 x {table.col_count}열")

for eq in doc.find_all('equation'):
    print(f"수식: {eq.latex}")

# 메타데이터
print(doc.metadata)

# 문서 속 이미지 바이너리를 파일로 저장 (<파일이름>-image-NNN.<확장자>)
doc.save_images("images/")

# 암호화 문서 (키워드 전용; 암호 값은 오류·로그에 남지 않는다)
doc = Dochan("암호문서.docx", password="비밀번호")

# HWP/HWPX 변경 추적: preserve(기본, 모든 텍스트) · final(삭제 제외) · original(삽입 제외)
doc = Dochan("검토본.hwpx", revision_mode="final")
```

1.23.0부터 `write_markdown()`과 `convert -o`는 최상위 표를 한 행씩 쓴다.
이미 파싱한 문서 모델은 메모리에 유지된다. 파일 객체에 직접 쓰다가 오류가 나면 일부 내용이 남을 수 있다.
Markdown의 구두점 경계에는 강조 범위를 보존하기 위해 인라인 HTML을 쓸 수 있다.
[출력 예외와 공개 문서 검증 결과](docs/benchmarks/2026-12-16-output-office-pdf.md)

### CLI

```bash
# Markdown 변환 (stdout)
dochan convert 문서.hwp

# 파일로 저장
dochan convert 문서.hwp -o output.md

# JSON 출력
dochan convert 문서.hwpx --format json

# Word DOCX 변환
dochan convert 문서.docx

# Legacy Word DOC 변환
dochan convert 문서.doc

# PowerPoint PPTX 변환
dochan convert 발표.pptx

# Legacy PowerPoint PPT 변환
dochan convert 발표.ppt

# Excel XLSX 변환
dochan convert 표.xlsx

# Legacy Excel XLS 변환
dochan convert 표.xls

# PDF 텍스트 추출
dochan convert 문서.pdf

# 이미지 바이너리도 함께 저장
dochan convert 문서.docx -o 문서.md --images-dir images/

# 암호화 문서: 표준 입력 첫 줄 또는 DOCHAN_PASSWORD (명령줄 인자로는 받지 않는다)
echo "$PASSWORD" | dochan convert 암호문서.xlsx --password-stdin

# PDF 괘선 없는 표 복원(실험적)
dochan convert 문서.pdf --pdf-text-tables

# 디렉토리 일괄 변환
dochan batch input_dir/ output_dir/ --format markdown --workers 4

# 문서 정보
dochan info 문서.hwp
```

### OCR (이미지 속 텍스트 추출)

```python
doc = Dochan("이미지포함문서.hwpx", ocr=True)
print(doc.to_markdown())  # 이미지 속 텍스트도 포함
```

## Output Examples

### Input: 한글 공문서 (.hwp)

### Output: Markdown

```markdown
# **사내 규정집**

| 연번 | 내용 | 일자 |
| --- | --- | --- |
| 1 | 제정 | 2020. 3. 1. |
| 2 | 개정 | 2024. 9.15. |

### **제1장 총칙**

**제1조(목적)** 이 규정은 회사 직원의 복무에 관한 사항을 정함을
목적으로 한다.
```

## Supported Elements

| 요소 | HWP | HWPX | DOC | PPT | XLS | DOCX | PPTX | XLSX | PDF |
|------|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| 텍스트 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 표 (단순) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 표 (셀 병합) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 표 (중첩 텍스트) | ✅ | ✅ | ✅ | — | — | ✅ | — | — | ⬜ |
| 서식 (bold/italic) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 제목 감지 | ✅ | ✅ | ✅ | ✅ | — | ✅ | ✅ | — | ✅ |
| 스타일 상속 | — | — | ✅ | ✅ | — | ✅ | ✅ | — | — |
| 수식 | ✅ | ✅ | ✅¹ | ✅¹ | ✅² | ✅ | ✅ | ✅ | ✅¹² |
| 공유 수식 | — | — | — | — | ✅ | — | — | ✅ | — |
| 이미지 참조 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 이미지 대체 텍스트 | ✅ | ✅ | ✅ | ✅ | — | ✅ | ✅ | — | — |
| 표/그림 캡션 | ✅ | ✅ | ✅³ | — | — | ✅³ | — | — | — |
| 이미지 OCR | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 머리글/바닥글 | ✅ | ✅ | ✅ | — | — | ✅ | — | — | ✅ |
| 각주/미주 | ✅ | ✅ | ✅ | — | — | ✅ | — | — | ⬜ |
| 주석/코멘트 | ✅ | ✅ | ✅ | ✅⁹ | ✅⁹ | ✅ | ✅⁹ | ✅ | ✅ |
| 변경 추적 | ✅¹⁰ | ✅¹⁰ | ✅ | — | — | ✅ | — | — | — |
| 컨트롤/스마트 태그 텍스트 | ✅ | ✅ | ✅ | — | — | ✅ | — | — | — |
| 텍스트박스/도형 텍스트 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | — |
| 필드 결과 텍스트 | ✅ | ✅ | ✅ | ✅ | — | ✅ | — | — | — |
| 여러 슬라이드 | — | — | — | ✅ | — | — | ✅ | — | — |
| 레이아웃 상속 텍스트 | — | — | — | ✅ | — | — | ✅ | — | — |
| 발표자 노트 | — | — | — | ✅ | — | — | ✅ | — | — |
| 읽기 순서 | ✅ | ✅ | ✅ | ✅ | — | ✅ | ✅ | — | ✅ |
| 그룹 도형 | — | — | — | ✅ | — | — | ✅ | — | — |
| 페이지 번호 provenance | — | — | — | — | — | — | — | — | ✅ |
| 현대 PDF(1.5+) xref/객체 스트림 | — | — | — | — | — | — | — | — | ✅ |
| 표준 암호화(RC4/AES, 빈·사용자 암호) | — | — | — | — | — | — | — | — | ✅ |
| 차트 제목/데이터 | ✅⁷ | ✅ | ✅¹¹ | ✅ | ✅ | ✅ | ✅ | ✅ | — |
| 여러 시트 | — | — | — | — | ✅ | — | — | ✅ | — |
| sharedStrings | — | — | — | — | ✅ | — | — | ✅ | — |
| Boolean/error/formula cached value | — | — | — | — | ✅ | — | — | ✅ | — |
| rich text 문자열 | — | — | — | — | ✅ | — | — | ✅ | — |
| 날짜/숫자 서식 | — | — | — | — | ✅⁶ | — | — | ✅⁶ | — |
| 빈 행/열 좌표 보존 | — | — | ✅ | — | ✅ | — | — | ✅ | — |
| 하이퍼링크 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅¹³ |
| 하이퍼링크 URL | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 내부 하이퍼링크 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 내부 북마크 | ✅ | ✅ | ✅ | — | — | ✅ | — | — | ✅ |
| 암호화 문서 | ✅⁴ | ✅⁸ | ✅⁵ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

✅ 검증한 범위에서 지원 &nbsp; ⬜ 부분 지원·검증 부족 또는 미지원 &nbsp; — 해당 없음 (형식에 그 구조가 없음)

✅ 는 단위 테스트와 실물 문서 검증을 모두 통과한 칸에만 붙인다. 칸마다 검증 표본·수치·남은 한계는
[`docs/SUPPORT_NOTES.md`](docs/SUPPORT_NOTES.md) 와 `docs/benchmarks/` 에 있다. 주요 범위 제한:

1. DOC·PPT 수식은 내장 Equation 3.0(MathType MTEF v2/v3/v5) 개체를 LaTeX 로 바꾼다. 공개 실물 변환율은 DOC 42/54, PPT 13/18 이고 변환하지 못한 식은 미리보기 그림으로 남는다.
2. XLS 수식은 BIFF8 과, BIFF5 의 셀 참조·공유식을 해석한다. 같은 문서의 XLSX 와 비교한 1,070 수식 중 1,059개(98.97%)가 일치하며, 데이터 표(`TABLE(행입력,열입력)`, 공개 90셀)와 DDE 링크(`서비스|토픽!항목`, 공개 1,399셀)도 수식으로 낸다. OLE 링크 항목과 해석하지 못한 BIFF5 이름·3D 참조·배열은 수식 대신 캐시 값만 낸다.
3. 캡션은 Caption 스타일·SEQ 필드 문단이 최상위 흐름에서 표·그림 바로 앞/뒤에 있을 때만 결합한다. DOC 의 위쪽 캡션은 합성 문서로만 검증했다.
4. HWP 는 배포용 문서를 복호화한다. 열기 암호로 보호된 HWP 는 명확한 오류로 거부한다.
5. DOC 의 XOR 난독화는 공개 실물 표본이 없어 합성 문서로만 검증했다(RC4·RC4 CryptoAPI 는 실물 검증).
6. XLS·XLSX 숫자 서식은 Excel 이 저장한 표시값으로 검증했다. 공개 분수 표 3,540셀이 공백 정규화 후 모두 같고(고정 분모 2,124/2,124, 가변 분모 1,416/1,416 — Excel 처럼 부동소수 연분수의 수렴분수만 쓴다. 분모 4자리 이상 서식은 짧은 분수로 나눠떨어지는 값만 검증했다), 경계 사례 위주의 `TEXT()` 캐시 832행 중 755행이 정확히 같다(과학 표기 248/248행, 분수 리터럴 190/190행, General·텍스트 구역 34행, 날짜·경과 시간·백분율 18행 추가 일치). General·서식 없는 숫자는 Excel 정밀도인 15자리 유효숫자로 반올림해 표시한다(`0.30000000000000004` → `0.3`). dochan 계약으로 지수 자리가 -10 이하이거나 15 이상인 수는 `1.23456789012346E+19` 처럼 지수로 낸다(Excel 셀의 약 11글자 폭 규칙은 따르지 않는다). 표시 문자열만 내며 원래의 17자리 정밀도와 XLSX 원문 표기는 출력에 남지 않는다. 문자열·논리값에는 텍스트 구역의 `@`와 리터럴을 적용한다. 회계 서식의 0 구역 `-`, 음수 구역의 문자와 괄호, 쉼표 배율(`#,##0,`), 필수 0 자리는 Excel 과 같게 낸다. 과학 표기는 공학 가수 자리, 지수의 `0`·`#`·`?` 자리, `E-`의 양수 부호 생략, 가수와 지수 사이의 리터럴을 처리한다. 색만 다른 음수 구역(`#,##0;[Red]#,##0`)은 Markdown 에 색이 없으므로 Excel 과 달리 `-` 를 붙이고, 부호 문자나 괄호가 있거나 음수 구역에만 리터럴이 있는 구역(`△`, `(…)`, `" €"`)은 그 표기를 그대로 낸다. 연·월·일이 있는 날짜와 시각은 ISO·24시간으로 정규화하고, 한 자리 숫자 토큰의 부분 날짜(`d`, `m/d`, `m"月"d"日"`, `d "days" h`)는 리터럴을 포함한 Excel 토큰 표시로 낸다(두 자리 토큰 `dd`·`mm/dd` 와 연 토큰이 있는 서식은 이전처럼 ISO). 1900 날짜 체계의 일련번호 0·60은 일 토큰에서 각각 0·29일로 표시한다. `?` 자리 공백과 `*` 채움은 내지 않는다(과학 표기와, 색·통화·리터럴이 붙어 자리별로 그리는 분수 서식은 Excel `TEXT()` 와 같게 `?` 자리를 공백으로 낸다 — 기본 `# ?/?` 꼴은 공백을 생략한다). `AM/PM`·`A/P`는 24시간 시각으로 바꾸고, 한 글자 연·월·일 토큰과 백분율의 천 단위 쉼표를 처리한다. 요일·월 이름 토큰은 기존 ISO 표시를 유지하며 이름 자체를 표시하지 않는다. 네 자리 이상 초 소수와 일부 미지원 조합은 원시 값으로 남는다. 분수 서식의 정수부·자리 사이 리터럴·정수 자리 뒤 `_` 패딩의 가분수는 공개 Excel 캐시와 대조해 처리한다. 캐시로 검증되지 않은 정수부 없는 가분수는 기존 대분수 표시를 유지하고, 분수 뒤 `%`는 백분율 배율을 적용하지 않은 기존 표시로 둔다. `#/#`·`##/##`의 Excel 표시값은 공개 코퍼스에서 해당 정답 표본을 찾지 못해 미검증이다([스캔 기록](docs/benchmarks/2026-12-23-xls-format-residual.md)).
7. HWP 차트는 GSO OLE 중 `OOXMLChartContents` 캐시를 읽는다. 공개 차트 38/38개가 XML 원문의 계열 값 순서·제목·종류와 일치했고, HWP/HWPX 짝 28/28문서에서 표와 앞뒤 문단 위치가 일치했다. 내장 `Excel.Chart.8` 차트 8참조(5문서)는 독립 BIFF 판독의 시트 셀 값과 8/8 일치한다(분산형은 X·Y 점 단위 대조, 차트 내부 캐시가 시트와 다른 1개는 시트 값을 따른다). 공개 차트 문서 46개 중 OOXML 35개·Excel 5개를 지원하며, 구형 한컴 `Contents` 차트 7문서 33참조는 한컴 공개 차트 명세(개정 1.2)가 있으나 아직 구현하지 않았다. 실물 OLE 33개에는 `OlePres000`이 없고 지정된 HWPX 짝에도 차트 XML이 없어, 요청된 독립 값 검증은 진행할 수 없다.
8. HWPX 는 열기 암호 문서를 `password=` 로 복호화한다. 지원 범위는 ODF 매니페스트의 AES-256-CBC·PBKDF2-HMAC-SHA1(SHA-256 시작 키)·sha256-1k 검사값 조합뿐이며, 공개 실물은 한컴오피스 한글(Mac)이 만든 1문서(암호화 파트 6/6 검사값 일치)다. 키 유도는 문서당 100만 회, AES 복호화는 문서당 16 MiB 까지이며 이를 넘는 그림은 경고와 함께 생략한다. HWP 와 달리 배포용 HWPX 는 키 도출 방식이 공개되지 않아 복호화하지 않고 암호 필요 오류로 거부한다(공개 보도자료 2문서). 다른 암호 방식은 지원하지 않는 암호화 오류로 거부한다.
9. PPT 는 Comment10 메모(공개 3문서 8/8개), PPTX 는 구형 `p:cmLst` 메모(목록이 있는 공개 5문서 중 본문 8/8개)를 해당 슬라이드의 `[comment: 작성자: 본문]`으로 낸다. PPTX 최신 스레드 메모(`p188:cmLst`)는 미지원이며 공개 표본도 없다. XLS 는 BIFF8 NOTE·Obj·TxO 메모를 해당 셀에 낸다(독립 원시 대조 32문서 509/509개, 암호화 표본 1문서 1개는 POI 테스트 기대값으로 별도 확인). 빈 PPT·PPTX 메모 본문은 생략하며, 화면 x/y·시각·이니셜은 출력하지 않는다. XLS BIFF5 이하 메모 본문과 손상 표본은 검증 범위 밖이다. [실물 검증](docs/benchmarks/2026-10-04-comment-cells-real-docs.md)에 정답 근거와 제외 표본을 적었다.

10. HWP·HWPX 변경 추적은 문단 안의 삽입·삭제 텍스트를 전체·최종·원본으로 읽는다. 한컴에서 모든 변경을 취소한 저장본과의 일치나 서식 이력은 보장하지 않는다.
11. DOC는 내장 `Excel.Chart.8` 차트 2개의 제목 유무·계열·범주와 수치 14개를 검증했다. DOC의 MS Graph는 실물 미검증이다.
12. PDF 수식은 태그의 MathML이 연결된 별행 수식에서 검증했다. 태그 없는 수식은 인식하지 않으며 문장 속 수식은 본문에 둔다.
13. PDF 본문 링크는 주석 위치와 글자가 맞는 경우에 연결한다. 공개 비교 대상 678개 중 608개를 연결하고 나머지 70개는 목적지를 페이지 끝에 남겼다.

PDF 중첩 표와 각주·미주는 부분 지원이다. [1.23.0 검증](docs/benchmarks/2026-12-17-seven-elements.md) 후 점선 격자와 위첨자·반복 인용을 보완했다.
[추가 실물 대조](docs/benchmarks/2026-12-17-pdf-nested-notes.md)에서 개발 자료의 자식 표 105개 중 내용·병합이 맞는 표가 14개에서 30개로 늘었다. 부모 셀 위치와 형제 순서까지 맞는 표는 14개다.
새 보류 자료 78쌍에서는 전후 모두 중첩 표 내용·병합 2/5개와 각주 1/1개가 맞았다. 별도로 선별한 공개 보고서와 예시 12건에서 각주 71개와 미주 113개를 확인했다. 구획선이나 표지의 위치가 불명확하면 표나 주석을 일반 텍스트로 남길 수 있다.

> Legacy Office(.doc/.ppt/.xls)도 외부 변환 엔진 없이 native 로 읽습니다. `.doc` 와 `.ppt` 는 Microsoft 공개 명세 [MS-DOC]·[MS-PPT] 에 따라 문서 구조(글자 서식과 스타일, 셀 병합·중첩 표, 각주·주석·머리글/바닥글, 텍스트박스, 슬라이드·노트·마스터 상속, 도형 트리와 읽기 순서 등)를 해석해 DOCX·PPTX 와 같은 형태로 내고, 구조를 해석할 수 없는 문서는 이전의 텍스트 추출 경로로 처리합니다. `.xls` 는 BIFF8 해석을 넓혀 [MS-XLS] 함수 표에 기반한 수식 문자열, rich text, 내부 링크, 그림, 차트를 읽습니다. 세 형식 모두 공용 OfficeArt 파서로 그림과 대체 텍스트를 꺼내고, `.doc`·`.ppt` 에 내장된 OLE 차트(Excel·MS Graph)는 OOXML 차트와 같은 표로, Equation 3.0 수식은 LaTeX 로 바꿉니다. 암호화된 문서는 `.doc`·`.xls` 의 XOR·RC4·RC4 CryptoAPI 와 `.ppt` 의 RC4 CryptoAPI 를 `password=` 로 열 수 있으며, 항목별 지원 범위와 검증 한계는 위 표와 각주에 적었습니다.

## Architecture

```
dochan/
├── reader.py          # 통합 진입점 (Dochan 클래스; password=·revision_mode=·include_assets=)
├── cli.py             # CLI 도구 (convert·batch·info, --images-dir, --password-stdin)
├── batch.py           # 디렉토리 일괄 변환
├── conversion.py      # AssetRef 등 변환 계약
├── cfb.py             # [MS-CFB] OLE 복합 파일 리더 (HWP·DOC·PPT·XLS·내장 OLE 공용, 외부 의존성 없음)
├── crypto/            # 암호화 Office 문서 ([MS-OFFCRYPTO], 외부 의존성 없음)
│   ├── ooxml.py       #   OOXML Standard/Agile (EncryptionInfo + EncryptedPackage)
│   ├── legacy.py      #   DOC·XLS XOR·RC4·RC4 CryptoAPI
│   └── ppt.py         #   PPT CryptSession10Container
├── hwp/               # HWP 5.0 바이너리 파서
│   ├── header.py      #   FileHeader (256바이트)
│   ├── doc_info.py    #   DocInfo (서식/스타일/변경 추적 정보)
│   ├── section.py     #   섹션 (레코드 트리 → 모델)
│   ├── distdoc.py     #   배포용 문서 ViewText 복호화 (한컴 공개 명세)
│   ├── revisions.py   #   변경 추적 범위 투영
│   ├── forms.py       #   양식 개체·누름틀 표시 텍스트
│   ├── bin_data.py    #   BinData 이미지 연결
│   └── records/       #   개별 레코드 파서
├── hwpx/              # HWPX (OWPML) XML 파서
│   ├── parser.py
│   ├── charts.py      #   내장 차트 캐시
│   └── revisions.py   #   변경 추적 투영
├── ooxml/             # Office Open XML native 파서 (Strict 정규화 포함)
│   ├── package.py     #   안전한 ZIP/XML 패키지 유틸, Strict → Transitional
│   ├── docx.py        #   DOCX 문단/서식/표/캡션/차트
│   ├── pptx.py        #   PPTX 슬라이드/텍스트/표/수식/미디어
│   ├── xlsx.py        #   XLSX workbook/sheet/cell/차트
│   ├── charts.py      #   DOCX·PPTX·XLSX 공용 차트(종류·축 제목·캐시 없는 참조·chartEx)
│   └── math.py        #   OMML → LaTeX
├── office_binary/     # Legacy Office OLE native 파서 ([MS-DOC]/[MS-PPT]/[MS-XLS])
│   ├── doc.py         #   DOC 진입점 (구조 해석 실패 시 텍스트 경로)
│   ├── doc_binary.py  #   FIB·CLX·FKP·sprm·STSH
│   ├── doc_tables.py · doc_stories.py · doc_images.py · doc_captions.py · doc_structure.py
│   ├── ppt.py         #   PPT 진입점
│   ├── ppt_structure.py · ppt_text.py · ppt_shapes.py · ppt_render.py
│   ├── xls.py         #   XLS BIFF workbook/sheet/cell
│   ├── xls_formula.py · xls_ftab.py · xls_chart.py · xls_drawing.py · xls_hyperlink.py
│   ├── officeart.py   #   [MS-ODRAW] 공용 OfficeArt(BLIP·도형·속성)
│   ├── ole_objects.py #   내장 OLE 차트(Excel·MS Graph)·수식 개체
│   ├── mtef.py        #   MathType MTEF → LaTeX
│   ├── symbol_fonts.py#   Symbol·Wingdings 문자 대응
│   └── structure.py   #   legacy 텍스트 경로의 구조화
├── pdf/               # 네이티브 PDF 파서
│   ├── objects.py     #   객체 문법 파서
│   ├── filters.py     #   Flate/LZW/ASCIIHex/ASCII85 + PNG·TIFF predictor
│   ├── structure.py   #   xref/트레일러/페이지 트리/객체 스트림
│   ├── crypto.py      #   표준 보안 핸들러(RC4/AES, 사용자 암호 R2–R6)
│   ├── cmap.py · widths.py · core14.py  # ToUnicode·글리프 폭·표준 14 글꼴(Adobe AFM 폭)
│   ├── content.py     #   콘텐츠 스트림 해석(CTM·텍스트 좌표·세로쓰기)
│   ├── paths.py · tables.py · text_tables.py · pagination.py  # 괘선·표·페이지 걸침
│   ├── layout.py · spacing.py  # 줄 → 문단, 한글 줄바꿈 공백 모델
│   ├── running.py     #   반복 머리글/바닥글
│   ├── annotations.py #   주석(코멘트)·링크·내부 목적지
│   ├── notes.py       #   각주 휴리스틱
│   ├── images.py      #   이미지 XObject 추출
│   └── reader.py      #   PDFReader (페이지 → Document)
├── model/             # Document 모델 (Document·Section·Paragraph·Table·Image·Equation·HeaderFooter·Footnote·Comment)
├── output/            # 출력 포맷 (markdown.py·json_out.py·plain_text.py)
├── quality/           # 품질 검사·교차 검증
└── utils/             # 유틸리티
    ├── aes.py         #   FIPS-197 AES (표 기반, 외부 의존성 없음)
    ├── bounded_io.py  #   신뢰할 수 없는 OLE 스트림의 상한 읽기
    ├── image_export.py#   이미지 바이너리 저장
    ├── ocr.py         #   Tesseract OCR (선택, Python 3.11+)
    └── safe_decompress.py  # Zip Bomb 방어
```

외부 출처와 의존성은 [`docs/THIRD_PARTY.md`](docs/THIRD_PARTY.md) 에 정리돼 있다.

## Security

dochan은 신뢰할 수 없는 문서도 안전하게 처리합니다:

- **Zip Bomb 방어**: raw zlib 출력 200MB(HWP 본문은 문서당 누적 200MB, 손상 스트림은 실제 해제한 양만 차감), OOXML/HWPX XML part 32MB, 일반 part 100MB, archive 합계 512MB 상한
- **XXE·엔티티 증폭 차단**: 모든 XML 을 표준 라이브러리 위 자체 안전 파서로 읽는다. DOCTYPE·엔티티 선언은 파싱 전에 거부하고(Python 3.9 의
  expat 2.2.8 처럼 증폭 방어가 없는 판에서도 같은 동작), 깊이·요소 수·네임스페이스 선언에 상한을 둔다. 손상된 시트·VML 파트는 그 파트에만 오류를 남긴다
- **Path Traversal 방지**: 배치 처리 시 경로 탈출 차단
- **메모리 제한**: HWP 레코드 섹션당 100만·문서당 130만·DocInfo 20만 개(넘으면 그때까지 읽은 본문을 보존하고 오류를 남김), HWP·HWPX 문서당 서식 런 524,288·150,000개와 HWPX 문단·각주 150,000개(넘으면 이후 본문을 서식·하이퍼링크 없이 보존하고 WARN 1회), HWP·HWPX·DOCX·XLSX·XLS·PDF 문서당 표 셀 20만 개, HWP·DOCX 일반 구조 깊이 64, HWP·DOCX 표 깊이 32, PPTX 그룹 깊이 64 상한. PDF 는 페이지 콘텐츠 합계 64MB, 괘선 2만 개, 괘선 교차 검사 200만 회, 스트림 해제 200MB 추가 상한
- **입력 검증**: FileHeader/스트림명/OOXML 패키지명/바이너리 바운드 체크

이 상한들은 입력량과 구조 수를 묶을 뿐 메모리 사용량의 상한은 아닙니다(예: 상한 근처의 HWP 무서식 문단 64만 개는 약 2.5GB 를 쓴다). 신뢰할 수 없는 문서는 프로세스 메모리 제한(컨테이너·ulimit 등) 아래에서 처리하기를 권장합니다.

## Contributing

기여를 환영합니다! Issues, Pull Requests 모두 열려 있습니다.

```bash
# 개발 환경 설정
git clone https://github.com/illuwa/dochan.git
cd dochan
python -m pip install "uv==0.12.3"
uv sync --locked --extra dev
uv run --locked --extra dev ruff check dochan scripts tests
uv run --locked --extra dev python -m pytest tests/
```

## Acknowledgments

> [kordoc](https://github.com/chrisryugj/kordoc)를 보고 자극받아 만들었습니다.

dochan은 다음 프로젝트와 자료를 기반으로 개발되었습니다:

**스펙 참조**
- [한글과컴퓨터](https://www.hancom.com/) — HWP 문서 파일 형식 5.0 공개 스펙 (revision 1.3, 2018)
- [OWPML (KS X 6101:2011)](https://www.kssn.net/) — HWPX 국가 표준

**오픈소스**
- [pdfplumber](https://github.com/jsvine/pdfplumber) — 품질 검증용 PDF 추출 (MIT)
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) — 이미지 텍스트 추출 (Apache 2.0)

XML 은 1.14.0 부터 lxml 대신 표준 라이브러리 `xml.parsers.expat`·`ElementTree` 위의 자체 안전 파서(`dochan/utils/safe_xml.py`)로 읽어 런타임 의존성이 없다(1.13.0 까지는 lxml, BSD).

**선행 연구** (공개 HWP 파서 프로젝트. dochan 의 구현 근거는 한컴 공개 명세와 실물 바이트 관찰이며, 이 프로젝트들의 코드는 쓰지 않는다. 과거 참고 이력은 [`docs/THIRD_PARTY.md`](docs/THIRD_PARTY.md) 에 기록)
- [hwplib](https://github.com/neolord0/hwplib) (Java)
- [hwp.js](https://github.com/niceeee/hwp.js)
- [pyhwp](https://github.com/mete0r/pyhwp) — Python HWP 파서 선구자

OLE2(CFB) 컨테이너는 1.8.0 부터 [MS-CFB] 명세로 자체 구현한 `dochan/cfb.py` 로 읽는다(이전 버전은 olefile 을 썼다).

## License

[MIT License](LICENSE)

본 소프트웨어는 한글과컴퓨터의 HWP 문서 파일(.hwp) 공개 문서를 참고하여 개발되었습니다. 자세한 내용은 [NOTICE](NOTICE) 파일을 참조하세요.
