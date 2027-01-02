"""PublishReadyPostUseCase(#28) — 품질 게이트를 통과한 네이버 글 1건을 정해진 시각에 자동 발행.

사람 승인(#16 '자동 발행 승인')을 없앴다. 발행대기 글 중 발행 불가 사유(3,000자·품질 점수·
재검증·사진 빠짐)가 없는 글을 오래된 행부터 1건 고른다. 발행 자체는
PublishSelectedPostUseCase(잠금·재조회·발행 불가 사유·쿼터·중복)가 한다.
"""
from __future__ import annotations

from datetime import datetime

from src.application.services.internal_link_enricher import InternalLinkEnricher
from src.application.services.photo_gate import PhotoStatus
from src.application.use_cases.publish_ready_post import (
    MAX_PHOTO_PREPARES_PER_RUN,
    PublishReadyPostUseCase,
)
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    ManualPublishResult,
    PublishSelectedPostUseCase,
)
from src.domain.entities.post import Post
from src.domain.ports.notification_port import NotificationPort
from src.domain.ports.pipeline_lock_port import PipelineLockPort
from src.domain.services.experience_marker import EXPERIENCE_PLACEHOLDER
from src.domain.services.internal_link_service import InternalLinkService
from src.domain.services.photo_check_policy import MAX_PHOTO_ATTEMPTS, NOT_PREPARED
from src.domain.services.quota_manager import QuotaManager
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap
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


def _run(posts, browser=None, lock=None, daily_limit=1):
    repo = InMemoryPostRepository(posts)
    browser = browser or NoReloginBrowser()
    notifier = RecordingNotifier()
    selected = PublishSelectedPostUseCase(
        repo=repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
        quota=QuotaManager(daily_limit=daily_limit), lock=lock or FakeLock(),
    )
    result = PublishReadyPostUseCase(repo, selected, notifier).execute()
    return result, browser, notifier


class TestNothingToPublish:
    def test_발행대기_글이_없으면_브라우저도_열지_않는다(self):
        done = _post(2, "OAuth 개념")
        done.status = PostStatus.PUBLISHED

        result, browser, notifier = _run([done])

        assert result is None
        assert not browser.started
        assert notifier.sent == []

    def test_점수_미달_글은_발행하지_않고_점수도_바꾸지_않는다(self):
        post = _post(2, "OAuth 개념", score=69)

        result, browser, _ = _run([post])

        assert result is None
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING and post.quality_score == 69

    def test_3000자_미만_글은_발행하지_않는다(self):
        result, browser, _ = _run([_post(2, "OAuth 개념", body="## 본문\n짧음")])

        assert result is None and browser.published_posts == []

    def test_보류_글은_발행하지_않는다(self):
        post = _post(2, "OAuth 개념")
        post.status = PostStatus.HOLD

        result, browser, _ = _run([post])

        assert result is None and browser.published_posts == []


class TestPublishWithoutApproval:
    def test_품질_게이트를_통과한_글은_승인_없이_발행된다(self):
        post = _post(2, "OAuth 개념")

        result, browser, notifier = _run([post])

        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert [p.row_index for p in browser.published_posts] == [2]
        assert post.status == PostStatus.PUBLISHED
        assert any(URL in m and level == "INFO" for m, level in notifier.sent)

    def test_예전_직접_해_보니_표시가_남은_글도_발행된다(self):
        post = _post(2, "OAuth 개념", body=BODY + f"\n\n{EXPERIENCE_PLACEHOLDER} 어땠나요?")

        result, browser, _ = _run([post])

        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert [p.row_index for p in browser.published_posts] == [2]

    def test_오래된_행부터_1건만_발행한다(self):
        newer = _post(5, "OAuth 개념")
        older = _post(3, "Kafka 파티션")
        blocked = _post(2, "점수 미달", score=10)

        result, browser, _ = _run([newer, blocked, older], daily_limit=5)

        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert [p.row_index for p in browser.published_posts] == [3]
        assert newer.status == PostStatus.PENDING


class TestStopAndNotify:
    def test_로그인_만료면_우회하지_않고_중단_알림(self):
        post = _post(2, "OAuth 개념")

        result, browser, notifier = _run([post], browser=NoReloginBrowser(login_success=False))

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING
        assert any("다시 로그인" in m and level == "WARNING" for m, level in notifier.sent)

    def test_잠금이_잡혀_있으면_건너뛴다(self):
        post = _post(2, "OAuth 개념")

        result, browser, notifier = _run([post], lock=FakeLock(available=False))

        assert result is not None and result.outcome == ManualPublishOutcome.REJECTED
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING
        assert notifier.sent

    def test_오늘_한도를_다_썼으면_건너뛴다(self):
        done = _post(4, "다른 글")
        done.status = PostStatus.PUBLISHED
        done.published_at = datetime.now()
        post = _post(2, "OAuth 개념")

        result, browser, _ = _run([done, post], daily_limit=1)

        assert result is not None and result.outcome == ManualPublishOutcome.REJECTED
        assert browser.published_posts == []
        assert post.status == PostStatus.PENDING


class TestFailureMessages:
    def test_플랫폼_일일_한도면_발행대기로_남고_다음_실행_때_다시_시도한다고_알린다(self):
        post = _post(2, "OAuth 개념")
        browser = NoReloginBrowser(publish_error="하루 발행 한도 — 최대 15개까지입니다.")

        result, _, notifier = _run([post], browser=browser)

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        assert post.status == PostStatus.PENDING
        message = notifier.sent[-1][0]
        assert "다음 실행 때 다시 시도" in message and "발행실패" not in message

    def test_확실한_실패는_발행실패로_남았다고_알린다(self):
        post = _post(2, "OAuth 개념")
        browser = NoReloginBrowser(publish_error="에디터 본문 붙여넣기 실패")

        result, _, notifier = _run([post], browser=browser)

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        assert post.status == PostStatus.FAILED
        message, level = notifier.sent[-1]
        assert level == "ERROR" and "발행실패" in message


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
        def execute(self, row_index: int):
            result = selected.execute(row_index)
            repo.broken = True
            return result

    result = PublishReadyPostUseCase(
        repo, BreaksAfterPublish(), notifier,  # type: ignore[arg-type]
    ).execute()
    return result, notifier


class TestRereadFailure:
    """qa 비차단 지적(#18): 발행 뒤 재조회가 예외면 알림이 통째로 빠졌다."""

    def test_발행_성공_뒤_재조회가_실패해도_성공_알림은_나가고_예외는_로그에_남는다(self, caplog):
        post = _post(2, "OAuth 개념")

        with caplog.at_level("WARNING"):
            result, notifier = _run_with_broken_reread(post, NoReloginBrowser())

        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert len(notifier.sent) == 1
        message, level = notifier.sent[0]
        assert level == "INFO" and URL in message
        assert "ConnectionError" in caplog.text and "sheets 429" in caplog.text

    def test_발행_실패_뒤_재조회가_실패하면_상태를_모른다고_알린다(self, caplog):
        post = _post(2, "OAuth 개념")
        browser = NoReloginBrowser(publish_error="에디터 본문 붙여넣기 실패")

        with caplog.at_level("WARNING"):
            result, notifier = _run_with_broken_reread(post, browser)

        assert result is not None and result.outcome == ManualPublishOutcome.FAILED
        message, level = notifier.sent[-1]
        assert level == "ERROR" and "에디터 본문 붙여넣기 실패" in message
        assert "상태 확인 실패" in message
        assert "ConnectionError" in caplog.text


class _FakeGate:
    """사진 게이트 흉내: 행별 PhotoStatus. 준비가 성공하면 통과로 바뀐다."""

    def __init__(self, statuses: dict[int, PhotoStatus]):
        self.by_row = statuses

    def status(self, post: Post) -> PhotoStatus:
        return self.by_row.get(post.row_index, PhotoStatus(0, None, ()))

    def blockers(self, post: Post) -> list[str]:
        return list(self.status(post).blockers)


def _unprepared() -> PhotoStatus:
    return PhotoStatus(5, None, (NOT_PREPARED,))


def _gaps(*codes: str, attempts: int = 1) -> PhotoStatus:
    gaps = tuple(PhotoGap("h", f"p{i}", c) for i, c in enumerate(codes))
    check = PhotoCheck("fp", gaps, attempts=attempts)
    return PhotoStatus(5, check, (f"카드 이미지 {len(codes)}장 빠짐",))


def _ready() -> PhotoStatus:
    return PhotoStatus(5, PhotoCheck("fp"), ())


class _FakePreparer:
    def __init__(self, gate: _FakeGate, fail: dict[int, str] | None = None):
        self.gate = gate
        self.fail = fail or {}
        self.calls: list[tuple[int, bool]] = []

    def execute(self, row_index: int, alert: bool = True, expected=None) -> ManualPublishResult:
        self.calls.append((row_index, alert))
        if row_index in self.fail:
            self.gate.by_row[row_index] = _gaps(self.fail[row_index])
            return ManualPublishResult.failed(
                row_index, f"카드 이미지 4/5장 준비, 1장 빠짐(오류 {self.fail[row_index]})",
            )
        self.gate.by_row[row_index] = _ready()
        return ManualPublishResult(ManualPublishOutcome.PREPARED, row_index, "카드 이미지 5장")

    @property
    def rows(self) -> list[int]:
        return [row for row, _ in self.calls]


def _run_with_photos(posts, gate, preparer, daily_limit=1):
    repo = InMemoryPostRepository(posts)
    browser = NoReloginBrowser()
    notifier = RecordingNotifier()
    selected = PublishSelectedPostUseCase(
        repo=repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
        quota=QuotaManager(daily_limit=daily_limit), lock=FakeLock(),
    )
    result = PublishReadyPostUseCase(
        repo, selected, notifier, photo_gate=gate, photo_preparer=preparer,  # type: ignore[arg-type]
    ).execute()
    return result, browser, notifier


class TestPhotoPreparation:
    """#28 결정 A: 고른 글의 카드 이미지를 먼저 만든다. 실패하면 알리고 다음 글로(게이트 유지)."""

    def test_사진을_미리_만들지_않은_글은_먼저_만들고_발행한다(self):
        gate = _FakeGate({2: _unprepared()})
        preparer = _FakePreparer(gate)

        result, browser, _ = _run_with_photos([_post(2, "OAuth 개념")], gate, preparer)

        assert preparer.rows == [2]
        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED
        assert [p.row_index for p in browser.published_posts] == [2]

    def test_사진_준비가_실패하면_알림_1통_뒤_다음_글로_넘어간다(self):
        """독립 리뷰 #5: prepare의 빠짐 알림과 겹쳐 2통이 가지 않게 alert=False로 부른다."""
        gate = _FakeGate({2: _unprepared(), 3: _unprepared()})
        preparer = _FakePreparer(gate, fail={2: "402"})

        result, browser, notifier = _run_with_photos(
            [_post(2, "막힌 글"), _post(3, "다음 글")], gate, preparer,
        )

        assert preparer.calls == [(2, False), (3, False)]
        assert [p.row_index for p in browser.published_posts] == [3]
        about_row2 = [m for m, _ in notifier.sent if "2행" in m]
        assert len(about_row2) == 1 and "402" in about_row2[0]

    def test_영구_오류로_빠진_글은_다시_만들지_않고_건너뛴다(self):
        """빠진 자리는 사람이 올리거나 '사진 없이 진행'으로 푼다 — 게이트를 우회하지 않는다."""
        gate = _FakeGate({2: _gaps("402")})
        preparer = _FakePreparer(gate)

        result, browser, _ = _run_with_photos([_post(2, "OAuth 개념")], gate, preparer)

        assert preparer.calls == []
        assert result is None and browser.published_posts == []

    def test_일시_오류로_빠진_글은_다음_실행_때_다시_만든다(self):
        """독립 리뷰 #5: 시간 초과·5xx로 빠진 글이 2일차부터 영구 보류되지 않게."""
        gate = _FakeGate({2: _gaps("시간 초과", "503")})
        preparer = _FakePreparer(gate)

        result, browser, _ = _run_with_photos([_post(2, "OAuth 개념")], gate, preparer)

        assert preparer.rows == [2]
        assert [p.row_index for p in browser.published_posts] == [2]

    def test_품질_게이트에_막힌_글은_사진을_만들지_않는다(self):
        gate = _FakeGate({2: _unprepared()})
        preparer = _FakePreparer(gate)

        result, _, _ = _run_with_photos([_post(2, "OAuth 개념", score=10)], gate, preparer)

        assert preparer.calls == [] and result is None

    def test_준비_상한에_닿아도_이미_준비된_글은_발행한다(self):
        """독립 리뷰 #5: 상한 도달은 '준비'만 멈춘다(return None 아님)."""
        rows = list(range(2, 2 + MAX_PHOTO_PREPARES_PER_RUN + 1))
        gate = _FakeGate({r: _unprepared() for r in rows})
        gate.by_row[90] = _ready()
        preparer = _FakePreparer(gate, fail={r: "402" for r in rows})

        posts = [_post(r, f"글 {r}") for r in rows] + [_post(90, "준비된 글")]
        result, browser, _ = _run_with_photos(posts, gate, preparer)

        assert len(preparer.calls) == MAX_PHOTO_PREPARES_PER_RUN
        assert [p.row_index for p in browser.published_posts] == [90]

    def test_일시_오류도_시도_상한에_닿으면_다시_만들지_않는다(self):
        gate = _FakeGate({2: _gaps("503", attempts=MAX_PHOTO_ATTEMPTS)})
        preparer = _FakePreparer(gate)

        result, _, _ = _run_with_photos([_post(2, "OAuth 개념")], gate, preparer)

        assert preparer.calls == [] and result is None

    def test_처음_만드는_글을_재시도보다_먼저_만든다(self):
        """재리뷰 N4: 고정 5xx 글 재시도가 상한을 다 써서 뒤 글이 기회를 못 얻었다."""
        rows = list(range(2, 2 + MAX_PHOTO_PREPARES_PER_RUN))
        gate = _FakeGate({r: _gaps("503") for r in rows})
        gate.by_row[50] = _unprepared()
        preparer = _FakePreparer(gate, fail={r: "503" for r in rows})

        posts = [_post(r, f"글 {r}") for r in rows] + [_post(50, "새 글")]
        result, browser, _ = _run_with_photos(posts, gate, preparer)

        assert preparer.rows[0] == 50
        assert [p.row_index for p in browser.published_posts] == [50]

    def test_준비한_글이_발행되면_다른_글_사진은_만들지_않는다(self):
        gate = _FakeGate({2: _unprepared(), 3: _unprepared()})
        preparer = _FakePreparer(gate)

        _run_with_photos([_post(2, "첫 글"), _post(3, "둘째 글")], gate, preparer, daily_limit=5)

        assert preparer.rows == [2]


class _RecordingLock(FakeLock):
    def __init__(self, available: bool = True):
        super().__init__(available)
        self.acquired = 0

    def acquire(self) -> bool:
        self.acquired += 1
        return super().acquire()


class _CountingRepo(InMemoryPostRepository):
    def __init__(self, posts):
        super().__init__(posts)
        self.saved_rows: list[int] = []
        self.reads = 0

    def save(self, post):
        self.saved_rows.append(post.row_index)
        super().save(post)

    def find_all(self):
        self.reads += 1
        return super().find_all()


def _run_full(posts, gate=None, preparer=None, daily_limit=1, lock=None):
    repo = _CountingRepo(posts)
    browser = NoReloginBrowser()
    notifier = RecordingNotifier()
    quota = QuotaManager(daily_limit=daily_limit)
    selected = PublishSelectedPostUseCase(
        repo=repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
        quota=quota, lock=FakeLock(),
    )
    result = PublishReadyPostUseCase(
        repo, selected, notifier, photo_gate=gate, photo_preparer=preparer,  # type: ignore[arg-type]
        quota=quota, lock=lock if lock is not None else FakeLock(),
    ).execute()
    return result, browser, notifier, repo


class TestDuplicateKeyword:
    """독립 리뷰 #1: 중복 키워드 글이 맨 앞에 있으면 대기열이 영구 정지했다."""

    def test_중복_글은_보관하고_다음_글을_발행한다(self):
        on_blog = _post(9, "OAuth 개념")
        on_blog.status = PostStatus.PUBLISHED
        on_blog.published_url = "https://blog.naver.com/sangpedia/9"
        dup = _post(2, "OAuth 개념")
        nxt = _post(3, "Kafka 파티션")

        result, browser, notifier, repo = _run_full([on_blog, dup, nxt])

        assert [p.row_index for p in browser.published_posts] == [3]
        saved = next(p for p in repo.find_all() if p.row_index == 2)
        assert saved.status == PostStatus.HOLD and "중복" in saved.error_message
        assert any("2행" in m and "보관" in m and lvl == "WARNING" for m, lvl in notifier.sent)
        assert result is not None and result.outcome == ManualPublishOutcome.PUBLISHED


    def test_보관은_잠금을_잡고_다시_읽은_뒤에_쓴다(self):
        """재리뷰 N1: 잠금 밖·낡은 스냅샷으로 쓰지 않는다."""
        on_blog = _post(9, "OAuth 개념")
        on_blog.status = PostStatus.PUBLISHED
        lock = _RecordingLock()

        _, _, _, repo = _run_full([on_blog, _post(2, "OAuth 개념")], lock=lock)

        assert lock.acquired >= 1 and 2 in repo.saved_rows
        assert repo.reads >= 2  # 선택 때 1번 + 잠금 안에서 다시

    def test_잠금을_못_잡으면_보관하지_않고_이번만_건너뛴다(self):
        on_blog = _post(9, "OAuth 개념")
        on_blog.status = PostStatus.PUBLISHED
        dup = _post(2, "OAuth 개념")

        _, _, _, repo = _run_full([on_blog, dup], lock=FakeLock(available=False))

        assert 2 not in repo.saved_rows
        assert next(p for p in repo.find_all() if p.row_index == 2).status == PostStatus.PENDING

    def test_발행중_글과만_겹치면_보관하지_않고_이번만_건너뛴다(self):
        """재리뷰 N1: 대시보드 발행 중(일시 상태)인 글은 실패하면 발행대기로 돌아온다."""
        inflight = _post(9, "OAuth 개념")
        inflight.status = PostStatus.PUBLISHING
        cand = _post(2, "OAuth 개념")

        result, browser, _, repo = _run_full([inflight, cand])

        assert repo.saved_rows == [] and browser.published_posts == []
        assert next(p for p in repo.find_all() if p.row_index == 2).status == PostStatus.PENDING
        assert result is None


class TestNothingReadyWarning:
    """독립 리뷰 #3: 발행대기는 있는데 발행 가능 0건이면 사유를 1통으로 알린다."""

    def test_막힌_사유를_한_번에_알린다(self):
        posts = [_post(2, "점수 미달", score=60), _post(3, "짧은 글", body="## 본문\n짧음")]

        result, browser, notifier, _ = _run_full(posts)

        assert result is None and browser.published_posts == []
        [(message, level)] = notifier.sent
        assert level == "WARNING"
        assert "2행" in message and "품질 점수 60" in message
        assert "3행" in message and "최소 3000자" in message

    def test_사진_준비_실패를_이미_알린_글은_요약에_다시_넣지_않는다(self):
        """독립 리뷰 #5: 같은 실패에 2통이 가지 않게."""
        gate = _FakeGate({2: _unprepared()})
        preparer = _FakePreparer(gate, fail={2: "402"})

        result, _, notifier, _ = _run_full([_post(2, "OAuth 개념")], gate=gate, preparer=preparer)

        assert result is None
        assert len(notifier.sent) == 1 and "카드 이미지 준비 실패" in notifier.sent[0][0]

    def test_막힌_글은_로그에_사유를_남긴다(self, caplog):
        with caplog.at_level("INFO"):
            _run_full([_post(2, "점수 미달", score=60)])
        assert "row=2" in caplog.text and "품질 점수 60" in caplog.text


class TestDailyQuotaFirst:
    """독립 리뷰 #6: 오늘 이미 발행했으면 선택·사진 준비 전에 조용히 끝낸다."""

    def test_오늘_발행했으면_아무것도_하지_않는다(self):
        done = _post(4, "다른 글")
        done.status = PostStatus.PUBLISHED
        done.published_at = datetime.now()
        gate = _FakeGate({2: _unprepared()})
        preparer = _FakePreparer(gate)

        result, browser, notifier, _ = _run_full(
            [done, _post(2, "OAuth 개념")], gate=gate, preparer=preparer,
        )

        assert result is None and not browser.started
        assert preparer.calls == [] and notifier.sent == []


def test_자동_검증_실패_글을_건너뛰고_로그에_사유를_남긴다(caplog):
    first = _post(2, "OAuth")
    first.verification_failure = "키워드 반복 과다"
    second = _post(3, "Kafka")

    with caplog.at_level("INFO"):
        result, _, _ = _run([first, second])

    assert result is not None and result.row_index == 3
    assert "자동 발행 제외: row=2 — 자동 검증 실패: 키워드 반복 과다" in caplog.text


def test_검증에_실패해도_검수_승인한_본문은_발행_후보가_된다():
    post = _post(2, "OAuth")
    post.verification_failure = "키워드 반복 과다"
    post.approve_current_body()

    result, _, _ = _run([post])

    assert result is not None and result.outcome is ManualPublishOutcome.PUBLISHED


def test_검수_승인_후_본문을_바꾸면_검증_실패_글은_다시_막힌다():
    post = _post(2, "OAuth")
    post.verification_failure = "키워드 반복 과다"
    post.approve_current_body()
    post.content = PostContent(title="OAuth", body_markdown=BODY + "수정")

    result, browser, _ = _run([post])

    assert result is None and not browser.started
