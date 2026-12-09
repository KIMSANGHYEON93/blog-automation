"""대시보드 네이버 미리보기 연결 — 글의 D열 유형이 미리보기 사진 자리까지 전달되는지."""
from src.application.use_cases.list_posts import summarize
from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.interface.web.__main__ import _naver_preview

BODY = "도입.\n\n## 첫째\n\n가."


def _summary(content_type: str):
    return summarize(Post(row_index=2, keyword="템빨 강화", content_type=content_type,
                          content=PostContent(title="t", body_markdown=BODY)))


def test_템빨_글_미리보기에는_AI_사진_자리가_없다():
    assert 'class="photo"' not in _naver_preview(_summary("템빨"))


def test_다른_유형_미리보기는_AI_사진_자리를_그대로_그린다():
    assert _naver_preview(_summary("")).count('class="photo"') == 2
    assert _naver_preview(_summary("활용법")).count('class="photo"') == 2
