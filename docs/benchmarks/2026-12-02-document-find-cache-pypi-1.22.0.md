# Document 탐색 import 지연 캐시 · PyPI 1.21.0 → 1.22.0 휠 실측 · 2026-12-02

PyPI에 게시된 dochan 1.21.0과 1.22.0 macOS arm64 휠(`cp39-abi3-macosx_11_0_arm64`)을 각각 새 가상환경에 설치해
공개 HWP·HWPX·PDF 120개의 Markdown 변환 시간을 교대로 쟀다. Apple M5 Pro(15코어, 48 GB), macOS 27.2.1, CPython 3.13.14.

두 버전 사이에 `dochan/` 에서 바뀐 파일은 버전 번호, `dochan/model/document.py`(9cb986d·86882c8의 import 지연 캐시),
`dochan/office_binary/xls.py`(Rust XLS 확장 연결)뿐이다. 1.22.0 휠에 더해진 `_xls_sheet_rust` 는 XLS 에서만 쓰이므로 이 워크로드의 차이는 import 캐시에서 온다.

## 캐시 사용 확인

저장소 밖 디렉터리에서 `python -I` 로 설치된 패키지를 불러와 확인했다. 셀 50개짜리 표와 그림 하나가 든 문서를 만들고 캐시를 한 번 채운 뒤
`builtins.__import__` 호출 수를 셌다.

| 항목 | 1.21.0 | 1.22.0 |
|---|---|---|
| `find_all`·`_find_recursive` 소스의 `_container_types()` | 없음 | 둘 다 사용 |
| 첫 사용 뒤 캐시 | 없음 | Table, Image, HeaderFooter, Footnote, Comment |
| `find_all` 11종 호출 중 import | 2,376회 | 0회 |
| 표 한 번 순회(`_find_recursive`) 중 import | 212회 | 0회 |
| 불러온 컴파일 모듈 | 13/13 | 14/14(`_xls_sheet_rust` 추가) |

## 측정 방법

- 입력은 `corpus/press-pairs`(정책브리핑 보도자료 공공누리 제1유형, `scripts.collect_public_press_pairs`)의 파일 이름을 정렬해 확장자별 앞 40개씩 고른 120개다(`.hwp`·`.hwpx`·`.pdf`).
- 실행마다 새 프로세스(`python -I`)에서 120개를 `Dochan(path).to_markdown()` 으로 변환하고, 변환 반복 구간만 `time.perf_counter` 로 잰다(import·기동 제외).
  형식별 합계와 이어 붙인 Markdown 의 SHA-256 을 함께 남긴다. 프로파일러는 쓰지 않았다.
- 버전마다 한 번씩 미리 돌린 뒤 12회를 교대로 실행했다(1·3·5… 회차는 1.21.0 먼저, 2·4·6… 회차는 1.22.0 먼저, 모두 24회).
- 1분 부하 평균(load1)이 3 아래로 내려갈 때까지 기다린 뒤 시작했다(12:58 대기 시작, 13:09 load1 2.73에서 시작, 13:10 종료).
  실행마다 직전 load1 을 기록했고 2.62~2.78 이었다. load1 이 4 이상이면 멈추고 기다리게 했지만 멈춘 적은 없다.

## 결과

| 측정 범위 | 1.21.0 | 1.22.0 | 변화 |
|---|---:|---:|---:|
| 전체 120개 중앙값 | 1.461초 | 1.418초 | **−2.9%** |
| 전체 범위(최소~최대) | 1.442~1.486초 | 1.384~1.437초 | 겹치지 않음 |
| HWP 40개 중앙값 | 0.568초 | 0.531초 | −6.5% |
| HWPX 40개 중앙값 | 0.382초 | 0.373초 | −2.2% |
| PDF 40개 중앙값 | 0.511초 | 0.507초 | −0.9% |

| 회차 | 실행 순서 | 1.21.0 | 1.22.0 | 차이 |
|---|---|---:|---:|---:|
| 1 | 1.21.0 → 1.22.0 | 1.442초 | 1.409초 | −2.2% |
| 2 | 1.22.0 → 1.21.0 | 1.442초 | 1.384초 | −4.0% |
| 3 | 1.21.0 → 1.22.0 | 1.452초 | 1.433초 | −1.3% |
| 4 | 1.22.0 → 1.21.0 | 1.446초 | 1.401초 | −3.2% |
| 5 | 1.21.0 → 1.22.0 | 1.463초 | 1.437초 | −1.8% |
| 6 | 1.22.0 → 1.21.0 | 1.458초 | 1.429초 | −1.9% |
| 7 | 1.21.0 → 1.22.0 | 1.469초 | 1.414초 | −3.8% |
| 8 | 1.22.0 → 1.21.0 | 1.459초 | 1.422초 | −2.5% |
| 9 | 1.21.0 → 1.22.0 | 1.477초 | 1.423초 | −3.7% |
| 10 | 1.22.0 → 1.21.0 | 1.478초 | 1.408초 | −4.7% |
| 11 | 1.21.0 → 1.22.0 | 1.467초 | 1.411초 | −3.8% |
| 12 | 1.22.0 → 1.21.0 | 1.486초 | 1.427초 | −4.0% |

- 12회 모두 1.22.0 이 빨랐다. 회차별 차이는 −1.3%~−4.7%, 중앙값 −3.4%다.
- 표 셀이 많은 HWP 가 가장 많이 줄었다. PDF 는 문서마다 한 번만 순회해 거의 변하지 않았다.
- 24회 모두 출력 해시(앞 16자리 `a1972343b86b9ed8`)가 같았다.
- 개발 중 저장소 소스와 직접 빌드한 C 가속으로 같은 120개를 8회 교대로 잰 값(1.468 → 1.422초, −3.1%, HWP −5.9%, PDF 변화 없음)과 같은 범위다.
  같은 개발 측정의 순수 경로(`DOCHAN_DISABLE_ACCEL=1`)는 4회 교대 −1.7%였고 범위가 일부 겹쳐 참고값이다. 휠의 순수 경로는 따로 재지 않았다.
- 같은 날 조금 앞서(12:49·12:54 무렵) load1 9~16(다른 작업의 Swift 컴파일 등)에서 잰 두 차례(8회·10회 교대)는 −4.5%·−6.8%였지만, 이번 수정과 거의 무관한 PDF 도 −0.5~−2.5% 움직여 부하 잡음으로 보고 쓰지 않았다.
- 장비 한 대·macOS arm64 휠 한 종에서 잰 값이다. 다른 플랫폼 휠은 이 장비에서 실행할 수 없어 재지 않았다.

## 재현

측정에 쓴 스크립트(`time_workload.py`, 출력: 전체·HWP·HWPX·PDF 초와 해시 앞 16자리):

```python
import hashlib, os, sys, time
from dochan import Dochan
root = sys.argv[1]; per_ext = int(sys.argv[2])
names = sorted(os.listdir(root))
files = [os.path.join(root, n) for ext in (".hwp", ".hwpx", ".pdf") for n in [x for x in names if x.endswith(ext)][:per_ext]]
h = hashlib.sha256(); per = {".hwp": 0.0, ".hwpx": 0.0, ".pdf": 0.0}
t0 = time.perf_counter()
for f in files:
    s = time.perf_counter()
    md = Dochan(f).to_markdown()
    per[os.path.splitext(f)[1]] += time.perf_counter() - s
    h.update(md.encode("utf-8"))
total = time.perf_counter() - t0
print(f"{total:.4f} {per['.hwp']:.4f} {per['.hwpx']:.4f} {per['.pdf']:.4f} {h.hexdigest()[:16]}")
```

```sh
work="$(mktemp -d)"
for v in 1.21.0 1.22.0; do
  python3.13 -m venv "$work/venv-$v"
  "$work/venv-$v/bin/pip" install --only-binary=:all: "dochan==$v"
done
cp time_workload.py "$work/"
cd "$work"
# load1 이 3 아래로 내려간 뒤 실행한다(sysctl -n vm.loadavg).
for i in $(seq 0 11); do
  if [ $((i % 2)) -eq 0 ]; then order="1.21.0 1.22.0"; else order="1.22.0 1.21.0"; fi
  for v in $order; do
    echo "$v $i $(./venv-$v/bin/python -I time_workload.py /path/to/corpus/press-pairs 40)"
  done
done
```
