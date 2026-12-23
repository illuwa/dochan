# HWP 열기 암호(레거시 DES) 검증

2026-12-23, `codex/hwp-open-password`. EncryptVersion 0 열기 암호 문서를 `Dochan(password=)`로 파싱한다.
ev≥1(한컴 7.0+ AES-128-CFB1)과 DRM 문서는 기존 `ERR: 암호화/DRM 문서는 직접 파싱할 수 없음`을 유지한다.
공개 표본은 `corpus/hwp-public/hwp/password-12345.hwp` 한 건뿐이며, 전수 스캔(5,699 HWP)에서 암호 표본
(ev=0) 1건, ev=4 표목 5,221건이 모두 미암호화로 확인됐다.

## 방식 확정

근거: 표본 바이트 관찰 + ieumoffice 참조 구현(PR #987) + 코퍼스 전수 스캔. junorouse/pyhwp cipher 계열은
fixture 로 기각했다(반복 금지). 한컴 공개 명세에 없는 방식이라 관측·참조 구현을 정본으로 삼는다.

| 항목 | 확정한 것 | 근거 |
| --- | --- | --- |
| 키 유도 | 비밀번호 UTF-16LE → 7바이트 rolling XOR(왼쪽 1비트 회전) → 56비트 → 8바이트 DES 키(패리티 0) | ieumoffice + fixture 왕복 |
| 키 벡터 | `'12345'`→`c434b200063000d0`, `'helloworld'`→`a6de7c7ada5cf662`, `''`→`00×8` | 단위 테스트 |
| 스트림 레이아웃 | [DES-ECB 암호문][선택적 푸터 `38 a4 ce 59` BE + crc32(평문) LE] | fixture DocInfo(704B)·Section0(344B)·BinData(520B) |
| 오답 암호 | 읽을 때 푸터 CRC32 검사로 확정(참조 구현은 검사하지 않음) | 설계 결정 |
| 평문 레이아웃 | [raw DEFLATE][crc32+ISIZE 8바이트 꼬리][DES 블록 경계까지 0x00 패딩] | fixture DocInfo(꼬리 crc `f72f2526`/isize 2608)·Section0(`45760a97`/785) |
| 암호화 스트림 | DocInfo, BodyText/Section\d+, ViewText/Section\d+, BinData/*, Scripts/* | ieum 조사 + fixture |
| 평문 스트림 | FileHeader, DocOptions/_LinkDoc, PrvText, HwpSummaryInformation | fixture |
| 예산 | `MAX_DES_BYTES` = 200MB(`MAX_OLE_DOCUMENT_SIZE`), 후보 암호가 공유(실패 시도도 작업량 소모) | bounded_io 관례 |
| 암호 정책 | `password=None` → `("",)`만 시도(OOXML VelvetSweatshop 관례 없음) | HWP 형세 관례 |

명세 EncryptVersion 표(표 125)는 0을 "None"으로 적지만 표본은 ev=0 + 암호화 비트 + DES 암호문이라
"이름 없는 레거시 암호"로 해석하고 참조 구현을 따랐다. 명세 표 2는 DocHistory/VersionLog 도 암호화 표로
적지만 dochan 은 두 스트림을 읽지 않고, Scripts 는 표에 없는데 표본에서 암호화됐다 — 관측을 따르고
모순은 여기 남긴다. DES 자체는 FIPS-46 벡터로 검증했다(`133457799BBCDFF1`/`0123456789ABCDEF`→
`85E813540F0AB405`, 전무한 키→`8CA64DE9C1B123A7`, openssl `-des-ecb` 와 일치). C 가속기 `_cdes`는
차등 검증(~133MB/s), 순수 Python 미러(~63KB/s)로 같은 결과를 낸다.

오류 메시지는 정적 3개이다: `WRONG_PASSWORD`(열기 암호가 맞지 않음), `CORRUPT_STREAM`(손상된 암호화
스트림), `DES_BUDGET_EXCEEDED`(작업량 상한 초과). 문체는 HWPX.crypto 의 HWPXCryptoError 와 같다.

## DocInfo 레코드 0의 256바이트 블록

- fixture DocInfo 레코드 0: tag=16, size=**282 = [256B 미스터리 블록][26바이트 표 14]**. 표 14는
  body[256:282] 에서 완전 파싱된다(구역 1, 페이지/각주/미주/그림/표/수식 시작번호 전부 1, 문단 ID 1).
  Section0 에는 프릭스가 없다(레코드 0 부터 tag 66) — 채움은 DocInfo 고유.
- 코퍼스 전수 스캔: 5,699 HWP 의 레코드 0 크기는 26×5,629 / 14×3 / 4×2 / fail×65 — **282 는 fixture 전용**.
- 가설 8종 기각: ① `_random_array(seed)==prefix` 전수(2^24 state, best 2/54) ② 역순(count→fill) chain
  ③ 비트추출 변형 H2~H5 ④ 자연 seed(key·password 유도) 전부 불일치 ⑤ prefix XOR `_random_array(prefix[0:4])`
  ⑥ distdoc offset 규칙 ⑦ prefix deflate(raw/zlib) 실패 ⑧ DES 암호문 가설(run 구조와 모순).
- 아홉째 확정: run 구조 = MSVC rand 계열(fill 비트 16-23, count+1 비트 16-19, 27 runs, 전부 count≤16) →
  state₁ 체인 탐색 → **`_random_array(0x48f9866b) == prefix` 완전 일치**. 256바이트는 순수 난수 채움이며
  데이터를 담지 않는다.
- seed `0x48f9866b` = unix 2008-10-18 06:47:07 UTC. SummaryInformation 의 작성·편집 시각(2012-07-08
  13:07/13:08)과 일치하지 않고, seed 바이트는 파일 어디에서도(원형) 발견되지 않았다. **생성기는 규명,
  호출 지점·seed 기원은 미확인**이다.
- 파싱 규칙: `_parse_doc_properties` 에서 `len(data) > 256 이면 body[256:]`. 실물 근거는 282=256+26
  한 건이고, 가드는 큰 레코드에서만 탄다(평문 코퍼스 레코드 0 은 모두 ≤26바이트). 정체(호출 지점)가
  확인되면 검증·제거를 재검토한다.

## BinData 레이아웃(미스터리 해소)

`BinData/BIN0001.png` 복호화 평문 512바이트 = [raw DEFLATE stored 블록: `01`+LEN(496 LE)+NLEN]
[496B PNG][crc32 `09b1d21a`+ISIZE 496 꼬리][0x00×3 패딩]. PNG 는 이미 압축되어 있어 stored 블록으로
저장됐다 — 압축 스트림과 같은 레이아웃이며, `safe_zlib_decompress` 의 꼬리+패딩 규칙으로 검증된다.
조사 중 의심했던 "5바이트 프릭스"는 stored 블록 헤더였다.

## 검증

- 단위: `tests/test_des.py`(FIPS 벡터, C/Python 차등, 백엔드 계약, ImportError-only 폴백),
  `tests/test_hwp_crypto.py`(키 벡터, 화이트리스트, 푸터/CRC, 프록시 단위, 예산, 후보 순서, 리더 통합,
  무가속기). 기존 `tests/test_crypto_api.py` 의 HWP 케이스는 ev=4(거부)·ev=0(오답) 라우팅으로 갱신했다.
- 통합(fixture, `password='12345'`): 섹션 1, 문단 `암호로 보호되는 파일`, 이미지 BIN0001.png 496B
  (PNG 매직→IEND), styles 14, char_shapes 5, faces 14, 오류 []. 오답·무암호 → `열기 암호가 맞지 않음`.
  `DOCHAN_DISABLE_ACCEL` 은 순수 Python 경로로 동일 출력.
- 전체: `DOCHAN_CORPUS=corpus python -m pytest tests/` → 7,575 passed / 10 skipped / 14 xfailed.
  ruff 클린.
- 코퍼스 지문 대조(main `3a32d86` vs 이 브랜치, 공개 7,076파일): **7,075 동일**, 유일 변경은
  `hwp/password-12345.hwp`(무 암호 스냅샷: `ERR: 암호화/DRM` → `ERR: … 열기 암호가 맞지 않음`).
  합성 손상 섹션 3건 출력 동일.

## 남은 것

- ev=4(AES-128-CFB1, 알고리즘은 Known — SHA-1 interleaved 키 + CFB1 zero-IV)과 ev=1~3 은 실물 표본이
  없어 보류. DRM 문서는 기존 ERR.
- 256B 블록의 호출 지점·seed 기원 미확인(파싱 규칙은 실물 1건에 근거한 우회).
- 백로그 #5b(독립 ViewText 저장 style_id)는 별도 브리프.
