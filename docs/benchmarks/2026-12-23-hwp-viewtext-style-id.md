# HWP 변경 추적 ViewText style_id 되 map

2026-12-23, `codex/hwp-viewtext-style-id`. 변경 추적 문서의 독립 ViewText 가 스타일 테이블 재정렬
후에도 옛 style 번호를 간직하는 문제를 문단 정렬쌍 다수결로 되 map 한다. 판단의 정본은 문서 자체의
BodyText(승인된 최종 서식)이다 — 외부 오라클 없이 "독립 투영의 본문·서식이 같아야 한다"는 기존 기대를
문서 내부 근거로 채운다.

## 조사

공개 코퍼스 변경 추적 문서(props 비트 14)는 3건이다. PARA_HEADER 스타일 바이트(offset 10)를 문단별
비교한 결과:

| 공개 표본 | 문단 수(B/V) | style 차이 | 텍스트 차이 |
| --- | --- | --- | --- |
| `korea-mid-30-7_(즉시보도_통전지)농촌진흥청_…(축산원).hwp` | 79/79 | 0 | 5 |
| `고용노동부_2019-03-04_3.5 소규모 사업장 ….hwp` | 49/49 | 1(ordinal 25: body 1 '제O장' vs view 43 'xl76') | 9 |
| `rhwp-…시장구조조사.hwp` | 53,233/53,335 | 52,964(99.5%) | 17,222 |

작은 두 건은 사실상 일치하고 큰 문서만 예외적이었다. 큰 문서의 style 분포는 카운트가 거의 같은데
번호가 어긋난다(예: body 12×51,818 ↔ view 14×51,920) — **스타일 테이블 재정렬**의 서명이다.

텍스트 시퀀스 정렬(difflib, `autojunk=False`)로 같은 문단을 짝지으면:

- 정렬쌍 53,232개(거의 전체 문서)에서 **view style 가 복수 body style 로 갈라지는 경우는 0개** —
  완전한 순열(재정렬)이다.
- 현재 스타일 테이블(71개)로 쌍의 이름을 보면 일치하지 않는다(예: body 12 '본문 주' ↔ view 14 '표의
  본문') — 순서는 문서 고유이고 테이블만으로는 복원되지 않는다. 문서 자체(정렬쌍)에서만 나온다.
- view-only 번호(61 '*본문')·body-only 번호(25 '.표본문')는 매핑 대상이 아니다.

## 규칙

`build_style_remapper`(dochan/hwp/revisions.py):

1. BodyText·ViewText 스트림에서 PARA_HEADER 의 (style 바이트, 문단 텍스트)를 뽑는다
   (`paragraph_style_texts` — 자식 PARA_TEXT 바이트, 끝 패딩 0x00/CR 제거, 실패하면 빈 목록).
2. 텍스트가 완전히 같은 정렬쌍만 쓰고 view style_id 별 다수결로 winner 를 정한다.
3. 항등 매핑과 다른 승자만 사전에 넣고, 문단 수 상한(`MAX_STYLE_REMAP_PARAGRAPHS`=200,000)을 넘으면
   생략한다.

적용점: reader 의 섹션 루프에서 `body_storage == 'ViewText'`(preserve/original)일 때만 같은 섹션의
BodyText companion 을 읽고, `SectionParser.parse_stream(style_remapper=…)`으로 문단 생성 시
(`para.style_id`) 걸른다. 재정렬은 문단이 아니라 스타일 테이블의 성질이라 삭제분 문단도 같은 낡은
번호의 매핑이 정렬쌍에서 확인되면 함께 받는다. 매핑 없는 낡은 번호는 유지된다.

예산 계약(기존 테스트가 지킨다):

- 예산 소진 섹션은 parse_stream 이 곧바로 비어 되돌아가므로 companion 읽기를 건너뛴다
  (`SectionParser.budget_allows_parsing` — 조기 종료 조건과 같은 판정).
- record 한도 폴백은 companion 이 이미 읽은 같은 스트림을 재사용한다(예산 재차감 없음) — 폴백의
  BodyText ID 는 원번호이므로 되 map 은 걸지 않는다.

## 검증

- 단위: `paragraph_style_texts` 추출, `build_style_remapper` 다수결·항등 제외·상한. 합성 통합:
  재정렬 표본(3→0)에서 preserve style_id [0, 1, 0](삭제분도 동일 매핑), final 은 [0, 1](원번호).
- 공개 Integration: 시장구조조사 — **preserve Markdown == final Markdown**(수정 전: 문자 위치 6,134
 부터 다르고 제목 줄 185 vs 232). 수정 후 제목 줄 188==188, plain 402,707자 동일, 오류 0.
  정렬 1.56s(53,233 문단), preserve 파싱 2.99s vs final 1.31s.
- 전체: `DOCHAN_CORPUS=corpus python -m pytest tests/` → 7,581 passed / 10 skipped / 14 xfailed.
  ruff 클린.
- 코퍼스 지문 대조(03e8398 vs 이 브랜치, 7,076파일): **7,075 동일**, 유일 변경은 시장구조조사 문서
  (json·markdown — style_id 되 map 이 출력에 반영, Markdown 529,190→529,164자). 작은 문서 두 건은
  불변(style 차이 0건 / 정렬쌍 투표를 잃어 매핑 없음).

## 남은 것

- 매핑 없는 낡은 번호(표본의 61 '*본문' 등)는 유지 — 문서 내부에 참이 없다.
- 텍스트가 다른 문단(삽입·삭제 흔적)은 정렬쌍이 없어 매핑에서 빠진다 — 그대로 두는 것이 보수적인
  기본값이다.
- 외부 오라클(한컴 화면의 변경 추적 보기)은 없다 — 정본은 문서 자체의 BodyText 라는 가정이다.
