# DOCX AlternateContent 글상자 줄바꿈 검증

기존 파서는 `AlternateContent`에서 첫 `Choice`를 선택하고, 없으면 `Fallback`을 선택한다.
이 변경은 그 규칙을 유지하면서 선택되지 않은 갈래의 `wp:anchor`가 글상자 줄바꿈에 영향을
주지 않게 한다. 첫 `Choice`가 지원되는지 판정하는 정책은 이번에 바꾸지 않았다.

## 합성 표본

`tests/test_docx_alternate_anchor.py`의 ZIP·XML은 직접 작성했다. 같은 선택된 인라인 글상자를
가진 대조 문서를 정답으로 삼고 문단 텍스트·Markdown·진단을 비교했다. 첫 `Choice`를 우선하는
현재 파서 규칙을 적용하면 선택되지 않은 갈래의 내용에 따라 출력이 달라지면 안 된다.

| 사례 | 기대 | 수정 전 | 수정 후 | 판정 |
| --- | --- | --- | --- | --- |
| 선택된 인라인과 미선택 Fallback의 anchor | `box after` | `box\nafter` | `box after` | 합성 통과 |
| 중첩된 AlternateContent의 미선택 anchor | `box after` | `box\nafter` | `box after` | 합성 통과 |
| 선택된 Choice 또는 Fallback의 anchor | `box\nafter` | `box\nafter` | `box\nafter` | 합성 통과 |
| 첫 Choice 뒤의 미선택 Choice에만 anchor | `box after` | 미선택 anchor가 영향을 줌 | `box after` | 합성 통과 |

`AlternateContent`가 drawing 안에 있거나 run의 직접 자식인 경우를 모두 시험했다.

## 공개 실물 대조와 한계

Apache POI·LibreOffice·Apache Tika 공개 코퍼스의 DOCX·DOCM 1,794개를 양쪽에서 같은 가속 모듈과
Python 3.9로 읽었다. Markdown·JSON·진단 해시 차이와 파서 예외는 모두 0건이다. 이 중 기본 경로의
본문 XML을 읽은 1,767개에는 Fallback이 487개 있었으나, Fallback 안에 `wp:anchor`가 든 문서는
없었다. 본문 XML이 없거나 읽지 못한 27개는 이 구조 집계에서 제외했다. 따라서 목표 결함의 실물
양성 검증은 하지 못했고, 공개 코퍼스 대조는 회귀 검사다.

이전 감수에서 기록한 스타일 종류 불일치와 글상자 앞뒤·빈 문단 공백도 합성 문서에서 재현했다.
스타일 ID 종류가 어긋난 문서의 처리와 공백 보존에는 별도의 기대 정책 결정이 필요하므로 변경하지 않았다.
