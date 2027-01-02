"""Unit tests for PublishPostsUseCase — TDD RED phase."""
from __future__ import annotations

from dataclasses import replace

import pytest

from src.application.services.internal_link_enricher import InternalLinkEnricher
from src.application.use_cases.publish_posts import PublishPostsUseCase
from src.domain.entities.post import Post
from src.domain.exceptions import DailyPublishLimitError, LoginFailedError
from src.domain.services.internal_link_service import InternalLinkService
from src.domain.services.publish_policy import PublishPolicy
from src.domain.services.quota_manager import QuotaManager
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository


def make_publishable_post(row_index: int = 1, keyword: str = "AD란"):
    return Post(
        row_index=row_index,
        keyword=keyword,
        status=PostStatus.PENDING,
        content=PostContent(title="테스트 제목", body_markdown="## 내용\n" + "x" * 3000),
        quality_score=80,
    )


def make_use_case(repo, browser, max_posts=5):
    """Factory for PublishPostsUseCase with fully-injected dependencies."""
    link_service = InternalLinkService()
    enricher = InternalLinkEnricher(link_service)
    policy = PublishPolicy()
    quota = QuotaManager()
    return PublishPostsUseCase(
        repo=repo, browser=browser,
        enricher=enricher, policy=policy, quota=quota,
        max_posts=max_posts,
    )


class TestPublishPostsNormalFlow:
    """정상 발행 흐름 테스트."""

    def test_2건_정상_발행(self):
        posts = [make_publishable_post(1, "AD란"), make_publishable_post(2, "SSO란")]
        repo = InMemoryPostRepository(posts)
        browser = MockBrowserAdapter(
            login_success=True, publish_url="https://test.tistory.com/1"
        )
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.published == 2
        assert stats.failed == 0
        assert browser.stopped is True

    def test_발행_후_상태_PUBLISHED(self):
        post = make_publishable_post(1)
        repo = InMemoryPostRepository([post])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/99")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        assert saved.status == PostStatus.PUBLISHED
        assert saved.published_url == "https://test.tistory.com/99"


class TestPublishPostsSkip:
    """본문 없는 포스트 건너뛰기."""

    def test_본문_없는_포스트_건너뛰기(self):
        post = Post(
            row_index=1,
            keyword="AD란",
            status=PostStatus.PENDING,
            content=PostContent(title="제목", body_markdown=""),
        )
        repo = InMemoryPostRepository([post])
        browser = MockBrowserAdapter()
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.skipped == 1
        assert stats.published == 0

    def test_content_None_건너뛰기(self):
        post = Post(row_index=1, keyword="AD란", status=PostStatus.PENDING)
        repo = InMemoryPostRepository([post])
        browser = MockBrowserAdapter()
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.skipped == 1


class TestPublishPostsFailure:
    """발행 실패 처리."""

    def test_발행_실패_시_FAILED_상태(self):
        post = make_publishable_post()
        repo = InMemoryPostRepository([post])
        browser = MockBrowserAdapter(publish_error="에디터 로딩 실패")
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.failed == 1
        saved = repo.all()[0]
        assert saved.status == PostStatus.FAILED
        assert "에디터 로딩 실패" in saved.error_message

    def test_로그인_실패는_예외로_중단(self):
        """조용한 return은 exit 0이 되어 장애를 숨긴다 —
        자세한 계약은 test_login_failure_is_loud.py 참고."""
        posts = [make_publishable_post(1), make_publishable_post(2)]
        repo = InMemoryPostRepository(posts)
        browser = MockBrowserAdapter(login_success=False)
        use_case = make_use_case(repo, browser)

        with pytest.raises(LoginFailedError):
            use_case.execute()

        assert len(browser.published_posts) == 0
        assert browser.stopped is True


class TestPublishPostsBrowserLifecycle:
    """브라우저 생명주기 관리."""

    def test_예외_발생_시_브라우저_종료(self):
        class BuggyBrowser(MockBrowserAdapter):
            def publish(self, post):
                raise RuntimeError("예상치 못한 오류")

        post = make_publishable_post()
        repo = InMemoryPostRepository([post])
        browser = BuggyBrowser()
        use_case = make_use_case(repo, browser)

        use_case.execute()

        assert browser.stopped is True

    def test_빈_목록일_때_브라우저_미시작(self):
        repo = InMemoryPostRepository([])
        browser = MockBrowserAdapter()
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.published == 0
        assert stats.skipped == 0
        assert browser.started is False


class TestPublishPostsDailyLimit:
    """일일 발행 제한 처리."""

    def test_일일_제한_시_나머지_건너뛰기(self):
        """2번째 글에서 일일 제한 발생 시 3번째 글은 시도하지 않음."""

        class DailyLimitBrowser(MockBrowserAdapter):
            call_count = 0

            def publish(self, post):
                self.call_count += 1
                if self.call_count >= 2:
                    raise DailyPublishLimitError("최대 15개까지")
                return super().publish(post)

        posts = [make_publishable_post(i, f"kw{i}") for i in range(1, 4)]
        repo = InMemoryPostRepository(posts)
        browser = DailyLimitBrowser(publish_url="https://test.tistory.com/1")
        use_case = make_use_case(repo, browser, max_posts=5)

        stats = use_case.execute()

        assert stats.published == 1
        assert stats.failed == 0
        # 2번째 글은 PENDING으로 복원 (일일 제한이므로 실패 아님)
        assert repo.all()[1].status == PostStatus.PENDING
        # 3번째 글은 시도조차 안 함
        assert repo.all()[2].status == PostStatus.PENDING
        assert browser.stopped is True

    def test_일일_제한_포스트_발행대기_복원(self):
        """일일 제한 걸린 포스트가 PUBLISHING→PENDING으로 복원."""

        class ImmediateLimitBrowser(MockBrowserAdapter):
            def publish(self, post):
                raise DailyPublishLimitError("최대 15개까지")

        post = make_publishable_post()
        repo = InMemoryPostRepository([post])
        browser = ImmediateLimitBrowser()
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.published == 0
        assert stats.failed == 0
        saved = repo.all()[0]
        assert saved.status == PostStatus.PENDING


class TestPublishPostsDuplicate:
    """중복 키워드 발행 방지 테스트."""

    def test_정확_일치_중복_스킵(self):
        """이미 발행된 키워드와 동일한 PENDING 포스트는 스킵."""
        pending = make_publishable_post(10, "SSO란")
        published = Post(
            row_index=1, keyword="SSO란",
            status=PostStatus.PUBLISHED,
            published_url="https://test.tistory.com/1",
            content=PostContent(title="SSO란", body_markdown="## SSO\n" + "x" * 3000),
        )
        repo = InMemoryPostRepository([pending, published])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/99")
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.skipped == 1
        assert stats.published == 0

    def test_유사_키워드_중복_스킵(self):
        """토큰 유사도 70% 이상인 키워드도 중복으로 스킵."""
        # "AWS SSO 설정 방법" vs "AWS SSO 설정 가이드" → 3/4 = 75%
        pending = make_publishable_post(10, "AWS SSO 설정 방법")
        published = Post(
            row_index=1, keyword="AWS SSO 설정 가이드",
            status=PostStatus.PUBLISHED,
            published_url="https://test.tistory.com/1",
            content=PostContent(
                title="AWS SSO 설정 가이드",
                body_markdown="## AWS SSO\n" + "x" * 3000,
            ),
        )
        repo = InMemoryPostRepository([pending, published])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/99")
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.skipped == 1
        assert stats.published == 0

    def test_유사도_미달_정상_발행(self):
        """토큰 유사도 70% 미만이면 정상 발행."""
        # "AWS SSO" vs "AWS IAM" → 1/2 = 50%
        pending = make_publishable_post(10, "AWS SSO")
        published = Post(
            row_index=1, keyword="AWS IAM",
            status=PostStatus.PUBLISHED,
            published_url="https://test.tistory.com/1",
            content=PostContent(title="AWS IAM", body_markdown="## IAM\n" + "x" * 3000),
        )
        repo = InMemoryPostRepository([pending, published])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/99")
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.published == 1
        assert stats.skipped == 0

    def test_발행완료_50건_초과_시에도_중복_감지(self):
        """발행완료 포스트가 50건 초과해도 모든 키워드를 중복 체크."""
        published_posts = []
        for i in range(1, 61):
            p = Post(
                row_index=i, keyword=f"키워드{i}",
                status=PostStatus.PUBLISHED,
                published_url=f"https://test.tistory.com/{i}",
                content=PostContent(
                    title=f"키워드{i}", body_markdown="## 내용\n" + "x" * 3000,
                ),
            )
            published_posts.append(p)

        # 55번째 키워드와 동일한 PENDING 포스트
        pending = make_publishable_post(100, "키워드55")
        repo = InMemoryPostRepository([pending] + published_posts)
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/99")
        use_case = make_use_case(repo, browser)

        stats = use_case.execute()

        assert stats.skipped == 1
        assert stats.published == 0


class TestRelatedLinks:
    """관련 글 자동 삽입 테스트."""

    def _make_published_post(
        self, row_index: int, keyword: str, category: str = "IT",
        url: str = "https://test.tistory.com/1",
        keywords: list[str] | None = None,
    ) -> Post:
        post = Post(
            row_index=row_index,
            keyword=keyword,
            category=category,
            status=PostStatus.PUBLISHED,
            content=PostContent(title=keyword, body_markdown="본문"),
            published_url=url,
            internal_link_keywords=keywords or [],
        )
        return post

    def test_관련_글_삽입_동일_카테고리(self):
        """동일 카테고리 발행글이 있으면 관련 글 HTML이 body에 포함된다."""
        pending = Post(
            row_index=10,
            keyword="AD란",
            category="IT",
            status=PostStatus.PENDING,
            content=PostContent(title="AD란", body_markdown="## AD\n" + "x" * 3000),
            quality_score=80,
        )
        pub1 = self._make_published_post(1, "SSO란", "IT", "https://test.tistory.com/1")
        pub2 = self._make_published_post(2, "LDAP란", "IT", "https://test.tistory.com/2")

        repo = InMemoryPostRepository([pending, pub1, pub2])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/10")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        assert "관련 글" in saved.content.body_markdown
        assert "SSO란" in saved.content.body_markdown
        assert "LDAP란" in saved.content.body_markdown

    def test_관련_글_미삽입_발행글_없음(self):
        """발행글 0건이면 관련 글 섹션이 생성되지 않는다."""
        pending = Post(
            row_index=10,
            keyword="AD란",
            category="IT",
            status=PostStatus.PENDING,
            content=PostContent(title="AD란", body_markdown="## AD\n" + "x" * 3000),
            quality_score=80,
        )
        repo = InMemoryPostRepository([pending])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/10")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        assert "관련 글" not in saved.content.body_markdown

    def test_관련_글_자기자신_제외(self):
        """현재 발행하려는 포스트는 관련 글 목록에서 제외된다."""
        pending = Post(
            row_index=1,
            keyword="AD란",
            category="IT",
            status=PostStatus.PENDING,
            content=PostContent(title="AD란", body_markdown="## AD\n" + "x" * 3000),
            quality_score=80,
        )
        # row_index=1인 발행완료 글 (자기 자신과 같은 row)
        pub_self = self._make_published_post(1, "AD란", "IT", "https://test.tistory.com/1")
        pub_other = self._make_published_post(2, "SSO란", "IT", "https://test.tistory.com/2")

        repo = InMemoryPostRepository([pending, pub_self, pub_other])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/99")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        assert "관련 글" in saved.content.body_markdown
        assert "SSO란" in saved.content.body_markdown
        # 자기 자신(AD란)은 관련 글 링크에 포함되지 않아야 함
        assert 'href="https://test.tistory.com/1"' not in saved.content.body_markdown


class TestHubSpokeLinks:
    """허브-스포크 모델 통합 테스트."""

    def _make_published_post(
        self, row_index: int, keyword: str, category: str = "IT",
        url: str = "", keywords: list[str] | None = None,
    ) -> Post:
        return Post(
            row_index=row_index,
            keyword=keyword,
            category=category,
            status=PostStatus.PUBLISHED,
            content=PostContent(title=keyword, body_markdown="본문"),
            published_url=url or f"https://test.tistory.com/{row_index}",
            internal_link_keywords=keywords or [],
        )

    def test_허브_글이_관련_글에서_우선_링크됨(self):
        """Hub posts appear first in related links when keywords match."""
        pending = Post(
            row_index=10,
            keyword="제로 트러스트란",
            category="보안",
            status=PostStatus.PENDING,
            content=PostContent(title="제로 트러스트란", body_markdown="## 내용\n" + "x" * 3000),
            internal_link_keywords=["SSO", "LDAP"],
            quality_score=80,
        )
        # SSO란 is a hub: mentioned by multiple posts
        hub_sso = self._make_published_post(
            1, "SSO란", "보안", keywords=[],
        )
        normal1 = self._make_published_post(
            2, "Docker란", "DevOps", keywords=["SSO"],
        )
        normal2 = self._make_published_post(
            3, "K8s란", "DevOps", keywords=["SSO"],
        )

        repo = InMemoryPostRepository([pending, hub_sso, normal1, normal2])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/10")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        assert "관련 글" in saved.content.body_markdown
        assert "SSO란" in saved.content.body_markdown

    def test_키워드_없는_글은_카테고리_폴백(self):
        """Posts without keywords fall back to category-based selection."""
        pending = Post(
            row_index=10,
            keyword="AD란",
            category="IT",
            status=PostStatus.PENDING,
            content=PostContent(title="AD란", body_markdown="## AD\n" + "x" * 3000),
            internal_link_keywords=[],  # no keywords
            quality_score=80,
        )
        same_cat = self._make_published_post(1, "SSO란", "IT", keywords=[])
        diff_cat = self._make_published_post(2, "Docker란", "DevOps", keywords=[])

        repo = InMemoryPostRepository([pending, same_cat, diff_cat])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/10")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        assert "관련 글" in saved.content.body_markdown
        assert "SSO란" in saved.content.body_markdown

    def test_키워드_겹침_기반_우선순위(self):
        """Posts with higher keyword overlap rank higher in related links."""
        pending = Post(
            row_index=10,
            keyword="SSO 구축 가이드",
            category="보안",
            status=PostStatus.PENDING,
            content=PostContent(title="SSO 구축", body_markdown="## SSO\n" + "x" * 3000),
            internal_link_keywords=["LDAP", "OAuth", "SAML"],
            quality_score=80,
        )
        high_overlap = self._make_published_post(
            1, "LDAP 인증", "보안", keywords=["LDAP", "OAuth", "SAML"],
        )
        low_overlap = self._make_published_post(
            2, "Docker 설치", "DevOps", keywords=["컨테이너"],
        )

        repo = InMemoryPostRepository([pending, high_overlap, low_overlap])
        browser = MockBrowserAdapter(publish_url="https://test.tistory.com/10")
        use_case = make_use_case(repo, browser)

        use_case.execute()

        saved = repo.all()[0]
        body = saved.content.body_markdown
        # High overlap post should appear before low overlap
        ldap_pos = body.find("LDAP 인증")
        docker_pos = body.find("Docker 설치")
        assert ldap_pos < docker_pos


@pytest.mark.parametrize(("approved", "edited", "published"), [
    (False, False, False),
    (True, False, True),
    (True, True, False),
])
def test_티스토리_자동_발행은_검증_실패와_현재_본문_승인을_확인한다(
    approved, edited, published, caplog,
):
    post = make_publishable_post()
    post.verification_failure = "검증 미통과: factual_accuracy"
    if approved:
        post.approve_current_body()
    if edited:
        post.content = replace(post.content, body_markdown=post.content.body_markdown + "수정")
    browser = MockBrowserAdapter()
    use_case = make_use_case(InMemoryPostRepository([post]), browser)

    with caplog.at_level("INFO"):
        stats = use_case.execute()

    assert stats.published == int(published)
    assert stats.skipped == int(not published)
    assert bool(browser.published_posts) == published
    if not published:
        assert "발행 불가 건너뜀: row=1 — 자동 검증 실패: 검증 미통과" in caplog.text
        assert post.status == PostStatus.PENDING
