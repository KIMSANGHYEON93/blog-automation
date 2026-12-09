"""PublishApprovedPostUseCase(#16) — 승인된 네이버 글 1건을 정해진 시각에 자동 발행.

발행 자체는 PublishSelectedPostUseCase(잠금·재조회·발행 불가 사유·쿼터·중복)가 한다.
여기서는 대상 선택, 잠금 안 승인 재확인, 결과 알림, 로그인 우회 금지를 확인한다.
"""
from __future__ import annotations

from datetime import datetime

from src.application.services.internal_link_enricher import InternalLinkEnricher
from src.application.use_cases.publish_approved_post import (
    NOT_APPROVED_MESSAGE,
    PublishApprovedPostUseCase,
)
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    PublishSelectedPostUseCase,
)
from src.domain.entities.post import Post
from src.domain.ports.notification_port import NotificationPort
from src.domain.ports.pipeline_lock_port import PipelineLockPort
from src.domain.services.experience_note import EXPERIENCE_PLACEHOLDER
from src.domain.services.internal_link_service import InternalLinkService
from src.domain.services.quota_manager import QuotaManager
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository

BODY = "## 본문\n" + "x" * 3000
URL = "https://blog.naver.com/sangpedia/1"


class FakeLock(PipelineLockPort):
    def __init__(self, available: bool = True):
        self._available = available

    def acquire(self) -> bool:
        return self._available

    def release(self) -> None:
        pass


class RecordingNotifier(NotificationPort):
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, message: str, level: str = "INFO") -> bool:
        self.sent.append((message, level))
        return True


class NoReloginBrowser(MockBrowserAdapter):
    """자동 경로가 자동 로그인(아이디·비밀번호 입력, 2단계 대기)을 부르면 실패시킨다."""

    def __init__(self, **kwargs) -> None:
        super().__init__(publish_url=URL, **kwargs)
        self.started = False

    def start(self) -> None:
        self.started = True

    def relogin(self, login_id: str, login_pw: str):  # pragma: no cover — 불리면 안 된다
        raise AssertionError("자동 발행은 relogin을 부르지 않는다")


def _post(row: int, keyword: str, body: str = BODY, score: int = 85) -> Post:
    return Post(row_index=row, keyword=keyword, status=PostStatus.PENDING,
                content=PostContent(title=keyword, body_markdown=body), quality_score=score)


def _approved(row: int, keyword: str, at: datetime) -> Post:
    post = _post(row, keyword)
    post.approve_for_auto_publish(at)
    return post


def _run(posts, browser=None, lock=None, daily_limit=1):
    repo = InMemoryPostRepository(posts)
    browser = browser or NoReloginBrowser()
    notifier = RecordingNotifier()
    selected = PublishSelectedPostUseCase(
        repo=repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
        quota=QuotaManager(daily_limit=daily_limit), lock=lock or FakeLock(),
    )
    result = PublishApprovedPostUseCase(repo, selected, notifier).execute()
    return result, browser, notifier


class TestNothingToPublish:
    def test_승인_없는_글은_발행하지_않고_브라우저도_열지_않는다(self):
        post = _post(2, "OAuth 개념")

        result, browser, notifier = _run([post])

        assert result is None
        assert not browser.started
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING
        assert notifier.sent == []

    def test_직접_해_보니_미입력_글은_승인값이_있어도_발행하지_않는다(self):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))
        post.content = PostContent(
            title="t", body_markdown=BODY + f"\n{EXPERIENCE_PLACEHOLDER} 어땠나요?",
        )

        result, browser, _ = _run([post])

        assert result is None
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING

    def test_점수_미달_글은_승인값이_남아도_발행하지_않고_알린다(self):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))
        post.quality_score = 0  # 승인 뒤 점수가 바뀐 경우(재검증 등)

        result, browser, notifier = _run([post])

        assert result is None
        assert browser.published_posts == []
        assert any("2행" in m and "품질 점수 0" in m for m, _ in notifier.sent)
        assert post.quality_score == 0  # 점수를 채우지 않는다


class TestPublishOne:
    def test_가장_먼저_승인된_글_1건만_발행하고_URL을_알린다(self):
        later = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 9))
        first = _approved(3, "Kafka 파티션", datetime(2026, 12, 8, 21))

        result, browser, notifier = _run([later, first], daily_limit=5)

        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert [p.row_index for p in browser.published_posts] == [3]
        assert first.status == PostStatus.PUBLISHED and first.auto_publish_approval == ""
        assert later.status == PostStatus.PENDING and later.is_auto_publish_approved()
        assert any(URL in m for m, _ in notifier.sent)


class TestStopAndNotify:
    def test_로그인_만료면_우회하지_않고_중단_알림_승인_유지(self):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))

        result, browser, notifier = _run([post], browser=NoReloginBrowser(login_success=False))

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING
        assert post.is_auto_publish_approved()
        assert any("다시 로그인" in m and level == "WARNING" for m, level in notifier.sent)

    def test_잠금이_잡혀_있으면_건너뛰고_승인_유지(self):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))

        result, browser, notifier = _run([post], lock=FakeLock(available=False))

        assert result is not None and result.outcome == ManualPublishOutcome.REJECTED
        assert browser.published_posts == []
        assert post.is_auto_publish_approved()
        assert notifier.sent

    def test_오늘_한도를_다_썼으면_건너뛰고_승인_유지(self):
        done = _post(4, "다른 글")
        done.status = PostStatus.PUBLISHED
        done.published_at = datetime.now()
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))

        result, browser, _ = _run([done, post], daily_limit=1)

        assert result is not None and result.outcome == ManualPublishOutcome.REJECTED
        assert browser.published_posts == []
        assert post.is_auto_publish_approved()


class TestLockedRecheck:
    def test_잠금_안에서_다시_읽은_글이_미승인이면_발행하지_않는다(self):
        """선택 뒤 잠금을 잡기 전에 승인이 취소된 경우(대시보드에서 취소)."""
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))
        repo = InMemoryPostRepository([post])
        browser = NoReloginBrowser()
        selected = PublishSelectedPostUseCase(
            repo=repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
            quota=QuotaManager(daily_limit=1), lock=FakeLock(),
        )

        class RevokingSelected:
            def execute(self, row_index: int, require_auto_publish_approval: bool = False):
                post.revoke_auto_publish()
                return selected.execute(row_index, require_auto_publish_approval)

        result = PublishApprovedPostUseCase(
            repo, RevokingSelected(), RecordingNotifier(),  # type: ignore[arg-type]
        ).execute()

        assert result is not None and result.outcome == ManualPublishOutcome.REJECTED
        assert NOT_APPROVED_MESSAGE in result.message
        assert browser.published_posts == []


class TestPlatformLimit:
    def test_플랫폼_일일_한도면_승인을_유지하고_알림도_유지라고_말한다(self):
        """qa 반려(#16): 한도 경로는 승인이 남는데 알림이 '승인 해제'라고 했다."""
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))
        browser = NoReloginBrowser(publish_error="하루 발행 한도 — 최대 15개까지입니다.")

        result, _, notifier = _run([post], browser=browser)

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        assert post.status == PostStatus.PENDING and post.is_auto_publish_approved()
        message = notifier.sent[-1][0]
        assert "승인 유지" in message and "승인 해제" not in message

    def test_확실한_실패는_승인_해제라고_알린다(self):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))
        browser = NoReloginBrowser(publish_error="에디터 본문 붙여넣기 실패")

        result, _, notifier = _run([post], browser=browser)

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        assert post.auto_publish_approval == ""
        assert "승인 해제" in notifier.sent[-1][0]


class _FlakyRereadRepo(InMemoryPostRepository):
    """발행이 끝난 뒤의 재조회(알림 문구용)만 실패하는 시트 — 네트워크·쿼터 오류 흉내."""

    def __init__(self, posts):
        super().__init__(posts)
        self.broken = False

    def find_all(self):
        if self.broken:
            raise ConnectionError("sheets 429")
        return super().find_all()


def _run_with_broken_reread(post: Post, browser: NoReloginBrowser):
    repo = _FlakyRereadRepo([post])
    notifier = RecordingNotifier()
    selected = PublishSelectedPostUseCase(
        repo=repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
        quota=QuotaManager(daily_limit=1), lock=FakeLock(),
    )

    class BreaksAfterPublish:
        def execute(self, row_index: int, require_auto_publish_approval: bool = False):
            result = selected.execute(row_index, require_auto_publish_approval)
            repo.broken = True
            return result

    result = PublishApprovedPostUseCase(
        repo, BreaksAfterPublish(), notifier,  # type: ignore[arg-type]
    ).execute()
    return result, notifier


class TestRereadFailure:
    """qa 비차단 지적(#18): 발행 뒤 재조회가 예외면 알림이 통째로 빠졌다."""

    def test_발행_성공_뒤_재조회가_실패해도_성공_알림은_나가고_예외는_로그에_남는다(self, caplog):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))

        with caplog.at_level("WARNING"):
            result, notifier = _run_with_broken_reread(post, NoReloginBrowser())

        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert len(notifier.sent) == 1
        message, level = notifier.sent[0]
        assert level == "INFO" and URL in message
        assert "ConnectionError" in caplog.text and "sheets 429" in caplog.text

    def test_발행_실패_뒤_재조회가_실패하면_승인_상태를_모른다고_알린다(self, caplog):
        post = _approved(2, "OAuth 개념", datetime(2026, 12, 9, 8))
        browser = NoReloginBrowser(publish_error="에디터 본문 붙여넣기 실패")

        with caplog.at_level("WARNING"):
            result, notifier = _run_with_broken_reread(post, browser)

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        message, level = notifier.sent[-1]
        assert level == "ERROR" and "에디터 본문 붙여넣기 실패" in message
        assert "승인 상태 확인 실패" in message
        assert "승인 해제" not in message and "승인 유지" not in message
        assert "ConnectionError" in caplog.text
