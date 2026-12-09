"""AI 사진 생성 여부 — 시트 D열 콘텐츠유형으로 정한다(plans/temppal 10 문서 유형 T)."""
from src.domain.entities.post import Post
from src.domain.services.photo_policy import (
    NO_AI_PHOTO_CONTENT_TYPES,
    allows_ai_photos,
    allows_doc_captures,
)


def test_템빨_유형은_AI_사진을_만들지_않는다():
    assert "템빨" in NO_AI_PHOTO_CONTENT_TYPES
    assert not allows_ai_photos("템빨")


def test_앞뒤_공백은_무시한다():
    assert not allows_ai_photos("  템빨 ")


def test_D열이_비었거나_다른_유형이면_지금처럼_AI_사진을_만든다():
    assert allows_ai_photos("")
    assert allows_ai_photos("활용법")
    # n8n choosePromptType과 같은 정확히 일치 — 비슷한 값은 기존 규칙대로
    assert allows_ai_photos("템빨비교")


def test_Post는_콘텐츠유형으로_AI_사진_여부를_답한다():
    assert Post(row_index=2, keyword="템빨 쿠폰").allows_ai_photos
    assert not Post(row_index=2, keyword="템빨 쿠폰", content_type="템빨").allows_ai_photos


def test_템빨_유형은_공식_문서_캡처도_막는다():
    # 템빨 글의 참고자료는 temppal.nexon.com — 넥슨 화면 캡처는 허가 전이라 금지
    assert not allows_doc_captures("템빨")
    assert not allows_doc_captures(" 템빨 ")
    assert allows_doc_captures("")
    assert allows_doc_captures("템빨비교")
    assert not Post(row_index=2, keyword="k", content_type="템빨").allows_doc_captures
    assert Post(row_index=2, keyword="k").allows_doc_captures
