# 대형 XLS 시트 Rust 파일럿 · 2026-11-29

기준 커밋은 `29bb52be2cf40750e0dab25b24d87e33d0fcedd7`이다. 파일럿은
`pilot/rust-anything-xls-sheet`에서 Apple M5 Pro, CPython 3.9.6, Rust 1.99.0,
`rust-anything` 5.0.2로 검증했다.

64 KiB 이상인 BIFF 시트 스트림에서 ROW, BLANK, MULBLANK, LABELSST,
NUMBER, RK, MULRK의 연속 구간을 Rust에서 처리한다. 길이와 열 범위,
셀 예산을 확인한 뒤 기존 Python 사전과 집합에 결과를 반영한다. 수식과
복합 개체, 문자열 서식이 적용되는 레코드, 예산 경계와 복구 구간은 현재
오프셋부터 기존 파서가 처리한다. 일반 서식의 절댓값 10¹⁵ 미만인 정수는
정확한 십진 문자열을 만들고, 차트가 사용하는 원래 부동소수점 값도 보존한다.
Rust 확장이 빌드된 상태에서 `DOCHAN_XLS_RUST_PILOT=1`로 활성화한다.

구현 근거는 독한의 기존 BIFF 처리와 [Microsoft MS-XLS](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls),
특히 [RkNumber](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls/04fa5340-122f-49db-93ea-00cc75501efc)이다.

## 측정 방법

- 공개 XLS 일반 파일 721개를 검증했다. Apache POI 417개, LibreOffice 303개,
  Apache Tika 1개다. 파일 크기 512 KiB 이상인 27개를 대형 그룹으로 고정했다.
- 원본 커밋과 파일럿 양쪽에서 Markdown, JSON, 일반 텍스트, 순서가 포함된
  진단 목록의 SHA-256을 파일별로 비교했다. 원문과 변환 본문은 기록하지 않았다.
- 성능은 각 파일에서 `Dochan(path)`가 반환할 때까지의 경과 시간을 합산했다.
  별도 프로세스에서 원본과 파일럿을 교대로 실행했다. 모듈 초기화와 출력
  직렬화는 이 시간에 포함되지 않는다.
- `rust-anything`의 `bridge`, `record`, `build`, `diff`, `gate`로 Python
  참조 함수와 실제 Rust 확장이 공용으로 사용하는 레코드 디코더를 대조했다.
  문서 변환 전체의 동등성 판정에는 별도의 공개 코퍼스 검사를 사용했다.

## 결과

| 측정 범위 | Python 기준 | Rust 파일럿 | 전체 파싱 시간 단축 |
|---|---:|---:|---:|
| 대형 27개 | 15.254초 | 12.556초 | **17.68%** |
| 전체 721개 | 21.303초 | 18.244초 | **14.36%** |

각 경로를 세 번 측정한 중앙값이다. 대형 그룹은 15% 기준을 충족했고
코퍼스 전체는 15%에 미달했다. 순서별 원시 합계는 다음과 같다.

| 회차 | 실행 순서 | 전체 Python | 전체 Rust | 대형 Python | 대형 Rust |
|---|---|---:|---:|---:|---:|
| 1 | Python → Rust | 21.364초 | 17.183초 | 15.515초 | 11.755초 |
| 2 | Rust → Python | 21.303초 | 18.244초 | 15.254초 | 12.556초 |
| 3 | Python → Rust | 20.855초 | 19.405초 | 14.966초 | 13.569초 |

- Markdown, JSON, 일반 텍스트, 진단은 721/721개에서 해시가 일치했다.
- Rust가 레코드를 처리한 파일은 41개이며, 이 중 17개가 대형 그룹에 속한다.
  Rust가 처리한 연속 레코드 구간은 35,336개다.
- `rust-anything gate`의 레코드 재생 578/578개 일치, Cargo 테스트 2개 통과,
  Clippy 및 Ruff 통과.
- Rust 경로를 활성화한 Python 전체 회귀 테스트는 6,436개 통과, 247개 건너뜀,
  14개 예상 실패였다.

## 추가 최적화

Rust 파일럿이 활성화된 64 KiB 이상 시트에서 열 주소를 한 번 계산해 행마다 재사용하고,
셀 주소 키와 메타데이터 조회를 줄였다. 시트가 셀 한도에 닿으면 같은 입력에 대한
Rust 호출을 멈추고 기존 Python 경로가 셀 갱신과 진단을 처리한다. 유한한 General
숫자는 시트별 상한 캐시에 표시 문자열만 저장한다. 셀별 원래 숫자 값, 서식, 객체
독립성은 유지한다. 좌표 재사용과 한도 처리만 적용한 중간 버전은 전체 721개에서
13.91% 단축이었다.

### 재검증과 성능

같은 세 공개 입력 디렉터리에서 XLS 721개를 다시 검사했다. Markdown·JSON·텍스트·
순서가 포함된 진단의 SHA-256이 전부 같았다. Rust 실행 파일은 41개이며, 대형 XLS는
17개가 Rust 경로를 사용했다. 기준 커밋과 파일럿을 별도 프로세스에서 5회씩 순서를
바꾸어 실행했다. 아래 수치는 전체 파싱 시간의 중앙값이다.

| 측정 범위 | Python 기준 | 최적화 파일럿 | 전체 파싱 시간 단축 |
|---|---:|---:|---:|
| 전체 721개 | 20.647초 | 16.954초 | **17.89%** |
| 대형 27개 | 14.850초 | 11.588초 | **21.96%** |

| 회차 | 실행 순서 | 전체 Python | 전체 파일럿 | 대형 Python | 대형 파일럿 |
|---|---|---:|---:|---:|---:|
| 1 | Python → 파일럿 | 20.501초 | 16.954초 | 14.795초 | 11.622초 |
| 2 | 파일럿 → Python | 20.647초 | 16.956초 | 14.850초 | 11.582초 |
| 3 | Python → 파일럿 | 20.653초 | 17.071초 | 14.872초 | 11.639초 |
| 4 | 파일럿 → Python | 20.690초 | 16.941초 | 14.880초 | 11.588초 |
| 5 | Python → 파일럿 | 20.621초 | 16.819초 | 14.815초 | 11.494초 |

전체 회귀 테스트는 6,439개 통과, 247개 건너뜀, 14개 예상 실패였다.

## macOS 재현

파일럿 체크아웃 루트에서 Xcode Python을 사용한다. 아래 `baseline`에는 기준 커밋과
세 공개 코퍼스 디렉터리가 있는 독한 체크아웃의 절대 경로를 지정한다.

```sh
pilot_tmp="$(mktemp -d)"
baseline=/absolute/path/to/dochan-baseline
CARGO_TARGET_DIR="$pilot_tmp/target" PYO3_PYTHON=/usr/bin/python3 \
  cargo build --locked --release --manifest-path rust/xls-sheet-pilot/Cargo.toml
cp "$pilot_tmp/target/release/lib_xls_sheet_rust_pilot.dylib" \
  dochan/office_binary/_xls_sheet_rust_pilot.so
DOCHAN_XLS_RUST_PILOT=1 /usr/bin/python3 -m pytest tests/test_xls_rust_pilot.py -q
/usr/bin/python3 -m scripts.benchmark_xls_rust_pilot --rounds 5 \
  --baseline-root "$baseline" --output "$pilot_tmp/corpus.json" \
  "$baseline/corpus/poi-src/test-data/spreadsheet" \
  "$baseline/corpus/lo-src/sc/qa/unit/data" \
  "$baseline/corpus/tika-test-docs"
```

레코드 단위 재생에는 공식 v5.0.2 바이너리와 합성 입력을 사용한다.
`rust-anything bridge "$PWD" scripts/xls_rust_pilot/ --out "$pilot_tmp/replay" --end-state scaffold`
후 생성된 `src/port.rs`의 `decode_cell_records`가 이 체크아웃의
`rust/xls-sheet-pilot/src/decoder.rs`를 `#[path]`로 참조하고
`Ok(decoder::decode_cell_records(&data))`를 반환하도록 한다.

```sh
/usr/bin/python3 -m scripts.xls_rust_pilot > "$pilot_tmp/inputs.jsonl"
rust-anything record "$pilot_tmp/replay" --count 30 --inputs "$pilot_tmp/inputs.jsonl"
rust-anything gate "$pilot_tmp/replay"
```

## 정식 편입 후 재검증 · 2026-12-01

파일럿을 가속 휠 빌드에 편입하면서(기본 켜짐, `DOCHAN_XLS_RUST_PILOT=0`·`DOCHAN_DISABLE_ACCEL=1` 로 끔) 같은 721개로 다시 쟀다.
Apple M5 Pro, Python 3.9.6, Rust 1.99.0, 기준은 같은 코퍼스의 main 체크아웃이며 교대 5회의 중앙값이다. 측정 시작 때 부하는 2~3이었다.

- 변환 결과(Markdown·JSON·텍스트)와 순서가 포함된 진단은 721/721개에서 기준과 일치했다. Rust 경로가 레코드를 처리한 파일은 41개
  (대형 17개), 연속 구간은 35,285개였다(위 35,336개는 추가 최적화 이전 절의 값이다. 최적화 뒤 값과 같은 기준인지는 `4be444c` 에서
  재지 않아 확인하지 못했다).
- 전체 파싱 시간 중앙값: 721개 18.287 → 14.903초(**−18.51%**), 대형 27개 13.081 → 10.190초(**−22.10%**). 위 5회 측정(17.89%·21.96%)과 같은 방향이다.
  1회차는 기준·파일럿 모두 느렸고(22.6초·18.7초) 이를 빼도 중앙값은 같다. 같은 날 3회 측정은 −14.87%·−18.81%로 15%에 걸렸으므로 이 수치는
  장비 부하에 민감하다. 한 번의 측정으로 15% 달성을 단정하지 않는다.

### 감수에서 찾은 결함과 조치

- 대형 시트(64 KiB 이상)마다 XF 개수 길이의 표를 새로 만들어, XF 레코드가 많은 입력에서 처리 시간이 시트 수 × XF 수로 늘었다
  (XF 8,200개를 담은 64 KiB 시트 64개, 4.2 MB: Rust 경로 11.2초, 파이썬 경로 0.9초). 표를 워크북당 한 번만 만들고 길이를
  ixfe 의 상한(0x10000)으로 제한해 같은 입력이 0.95초(파이썬 경로 0.89초)로 줄었다.
- 확장의 panic 은 `BaseException` 계열이라 `except Exception` 을 지나간다. 호출부가 이를 일반 `RuntimeError` 로 바꿔 던져 다른 파싱 실패와
  같이 진단으로 처리된다(`KeyboardInterrupt` 등은 그대로 전달).
- 입력만으로 panic·unsafe·산술 오버플로·범위 밖 인덱싱에 이르는 경로는 찾지 못했다. 무작위 시트·변조 입력 21만 건에서 Rust 경로와 파이썬 경로의
  셀(숫자 비트 포함)·진단·행 색인이 모두 일치했다(예외 0건).
