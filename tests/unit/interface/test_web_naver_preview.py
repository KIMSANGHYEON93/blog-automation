"""대시보드 네이버 미리보기 연결 — 글의 D열 유형과 카드가 미리보기까지 전달되는지."""
from src.application.use_cases.list_posts import summarize
from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.interface.web.__main__ import _naver_preview

BODY = "도입.\n\n## 첫째\n\n- 가\n- 나\n\n## 둘째\n\n줄글."
CARD = '<img alt="카드 이미지 · '


def _summary(content_type: str):
    return summarize(Post(row_index=2, keyword="템빨 강화", content_type=content_type,
                          content=PostContent(title="t", body_markdown=BODY)))


def test_템빨_글_미리보기에는_AI_사진_자리가_없다():
    html = _naver_preview(_summary("템빨"))
    assert 'class="photo"' not in html and CARD not in html


def test_다른_유형_미리보기는_실제_카드와_비우는_자리를_보여준다():
    for content_type in ("", "활용법"):
        html = _naver_preview(_summary(content_type))
        assert html.count(CARD) == 2
        assert html.count('class="photo"') == 1 and "둘째 · 카드 없음" in html
