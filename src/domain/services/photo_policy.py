"""AI 사진을 만들어 붙일지 — 시트 D열 `콘텐츠유형`으로 정한다.

게임 공략(템빨) 글에 생성 사진이 붙으면 실제 게임 화면으로 오인되고 넥슨 IP 이미지 규칙에도
걸린다. 프롬프트로 사진 주석을 막아도 발행기는 표시가 없으면 키워드·소제목으로 사진을 만들므로
발행기 쪽에서 끈다(plans/temppal 10 문서 5장 B).
직접 올린 사진(`[[사진:파일]]`)은 이 규칙과 무관하다.
"""
from __future__ import annotations

# D열 '템빨'과 정확히 일치할 때만(n8n 생성 프롬프트 유형 T는 미구현 — plans/temppal 10 문서 제안이며
# 그 제안의 choosePromptType 판정과 같은 값)
NO_AI_PHOTO_CONTENT_TYPES = frozenset({"템빨"})


def allows_ai_photos(content_type: str) -> bool:
    return content_type.strip() not in NO_AI_PHOTO_CONTENT_TYPES


# 공식 문서 캡처도 같은 유형에서 막는다 — 템빨 글의 참고자료는 temppal.nexon.com이라
# 캡처하면 넥슨 화면이 글에 들어간다(허가 전 금지, plans/temppal 10 문서 5장 G)
NO_DOC_CAPTURE_CONTENT_TYPES = NO_AI_PHOTO_CONTENT_TYPES


def allows_doc_captures(content_type: str) -> bool:
    return content_type.strip() not in NO_DOC_CAPTURE_CONTENT_TYPES
