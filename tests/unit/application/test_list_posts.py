"""ListPostsUseCase — 관리자 대시보드 게시물 목록 조회."""
from __future__ import annotations

from datetime import datetime

import pytest

from src.application.use_cases.list_posts import ListPostsUseCase, PostQuery
from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository


def _post(row, keyword, status=PostStatus.PENDING, body_len=3500, score=85, **kw):
    return Post(
        row_index=row, keyword=keyword, status=status,
        content=PostContent(title=f"{keyword} 제목", body_markdown="x" * body_len),
        quality_score=score, **kw,
    )


def _repo():
    return InMemoryPostRepository([
        _post(2, "OpenTelemetry 구축"),
        _post(3, "Istio vs Linkerd", body_len=100),
        _post(4, "Kafka 입문", PostStatus.PUBLISHED, published_url="https://b/4",
              published_at=datetime(2026, 9, 17, 21, 4)),
        _post(5, "Redis 오류", PostStatus.FAILED, error_message="Tistory 500"),
    ])


class TestListPosts:
    def test_전체_목록과_상태별_개수(self):
        page = ListPostsUseCase(_repo()).execute(PostQuery())
        assert [s.row_index for s in page.items] == [5, 4, 3, 2]  # 최신순(아래 행이 새 글)
        assert page.counts[PostStatus.PENDING] == 2
        assert page.counts[PostStatus.PUBLISHED] == 1
        assert page.counts[PostStatus.FAILED] == 1
        assert page.total == 4

    def test_상태_필터(self):
        page = ListPostsUseCase(_repo()).execute(PostQuery(status=PostStatus.PENDING))
        assert [s.row_index for s in page.items] == [3, 2]
        assert page.total == 4  # 개수 요약은 필터와 무관하게 전체 기준

    def test_키워드_제목_검색은_대소문자_무시(self):
        page = ListPostsUseCase(_repo()).execute(PostQuery(search="istio"))
        assert [s.row_index for s in page.items] == [3]

    def test_발행_가능_여부와_사유(self):
        items = {s.row_index: s for s in ListPostsUseCase(_repo()).execute(PostQuery()).items}
        assert items[2].can_publish is True
        assert items[2].blockers == ()
        assert items[3].can_publish is False
        assert any("3000" in b for b in items[3].blockers)
        assert items[4].can_publish is False

    def test_요약_필드(self):
        items = {s.row_index: s for s in ListPostsUseCase(_repo()).execute(PostQuery()).items}
        assert items[4].published_url == "https://b/4"
        assert items[4].published_at == "2026.09.17 21:04"
        assert items[5].error_message == "Tistory 500"
        assert items[2].title == "OpenTelemetry 구축 제목"
        assert items[2].body_length == 3500

    def test_행_번호로_단건_조회(self):
        uc = ListPostsUseCase(_repo())
        assert uc.get(4).keyword == "Kafka 입문"
        assert uc.get(99) is None


def test_오늘_발행_수와_최근_발행_글():
    now = datetime.now()
    repo = InMemoryPostRepository([
        _post(2, "오늘 글", PostStatus.PUBLISHED, published_url="https://b/2", published_at=now),
        _post(3, "어제 글", PostStatus.PUBLISHED, published_url="https://b/3",
              published_at=now.replace(year=now.year - 1)),
        _post(4, "대기 글"),
    ])
    page = ListPostsUseCase(repo).execute(PostQuery(status=PostStatus.PENDING))
    assert page.published_today == 1
    assert [s.keyword for s in page.recent_published] == ["오늘 글", "어제 글"]  # 최신순, 필터 무관


def test_키워드_횟수는_사진_설명을_빼고_글_전체에서_센다():
    from src.application.use_cases.list_posts import summarize
    from src.domain.entities.post import Post
    from src.domain.value_objects.post_content import PostContent
    # 네이버 구조 검사(validate_structure_naver.js)와 같은 셈 — 소제목 포함, 대소문자 무시
    body = "## AI 챗봇이란\n\n" + "ai 챗봇은 좋다. " * 6 + "\n\n<!-- 사진: AI 챗봇 AI 챗봇 -->"
    post = Post(row_index=2, keyword="AI 챗봇",
                content=PostContent(title="t", body_markdown=body))
    assert summarize(post).keyword_count == 7


def _many(n):
    return InMemoryPostRepository([
        _post(row, f"글 {row}", PostStatus.PUBLISHED if row % 2 else PostStatus.PENDING)
        for row in range(2, n + 2)
    ])


class TestPaging:
    def test_한_쪽에_per_page행만_최신순으로_준다(self):
        page = ListPostsUseCase(_many(120)).execute(PostQuery(per_page=50))
        assert len(page.items) == 50
        assert page.items[0].row_index == 121 and page.items[-1].row_index == 72
        assert (page.page, page.pages, page.matched) == (1, 3, 120)

    def test_마지막_쪽은_남은_행만(self):
        page = ListPostsUseCase(_many(120)).execute(PostQuery(page=3, per_page=50))
        assert [s.row_index for s in page.items] == list(range(21, 1, -1))

    @pytest.mark.parametrize(("asked", "served"), [(0, 1), (-3, 1), (99, 3)])
    def test_범위를_벗어난_쪽은_가까운_쪽으로(self, asked, served):
        page = ListPostsUseCase(_many(120)).execute(PostQuery(page=asked, per_page=50))
        assert page.page == served

    def test_필터_검색_뒤에_페이징하고_집계는_전체_기준(self):
        uc = ListPostsUseCase(_many(120))
        page = uc.execute(PostQuery(status=PostStatus.PUBLISHED, per_page=50, page=2))
        assert page.matched == 60 and page.pages == 2
        assert all(s.status == PostStatus.PUBLISHED for s in page.items)
        assert page.total == 120 and page.counts[PostStatus.PENDING] == 60
        searched = uc.execute(PostQuery(search="글 1", per_page=50))
        assert searched.matched == len([r for r in range(2, 122) if str(r).startswith("1")])

    def test_결과가_없어도_1쪽(self):
        page = ListPostsUseCase(_many(3)).execute(PostQuery(search="없는 글", per_page=50))
        assert (page.items, page.page, page.pages, page.matched) == ((), 1, 1, 0)

    def test_숨길_상태는_목록과_개수_matched에서_뺀다(self):
        repo = _many(4)
        next(p for p in repo.find_all() if p.row_index == 5).status = PostStatus.PUBLISHING
        page = ListPostsUseCase(repo).execute(
            PostQuery(hidden=frozenset({PostStatus.PUBLISHING}), per_page=50))
        assert [s.row_index for s in page.items] == [4, 3, 2]
        assert page.matched == 3

    def test_쪽_크기_0이면_전부(self):
        page = ListPostsUseCase(_many(120)).execute(PostQuery())
        assert len(page.items) == 120 and page.pages == 1

    def test_목록은_스냅샷에서_읽고_단건은_저장소에서_읽는다(self):
        repo = _many(3)
        snapshot_calls = []

        def snapshot():
            snapshot_calls.append(1)
            return [_post(9, "스냅샷 글")]

        uc = ListPostsUseCase(repo, snapshot=snapshot)
        assert [s.keyword for s in uc.execute(PostQuery()).items] == ["스냅샷 글"]
        assert snapshot_calls == [1]
        assert uc.get(2).keyword == "글 2"  # 상세·발행 판단은 늘 최신 시트로


def test_목록_요약은_AI_사진_여부를_콘텐츠유형에서_가져온다():
    repo = InMemoryPostRepository([
        _post(2, "템빨 쿠폰", content_type="템빨"), _post(3, "Kafka 입문"),
    ])
    by_row = {s.row_index: s for s in ListPostsUseCase(repo).execute(PostQuery()).items}
    assert by_row[2].content_type == "템빨" and not by_row[2].ai_photos
    assert by_row[3].ai_photos
