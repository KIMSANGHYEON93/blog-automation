"""카드 이미지 준비(#20) — 기록·알림·해제, 그리고 자동 발행 승인·발행 차단."""
from __future__ import annotations

from datetime import datetime

from src.application.services.internal_link_enricher import InternalLinkEnricher
from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase
from src.application.use_cases.publish_ready_post import PublishReadyPostUseCase
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    PublishSelectedPostUseCase,
)
from src.domain.entities.post import Post
from src.domain.ports.ai_photo_port import AiPhotoPort
from src.domain.ports.notification_port import NotificationPort
from src.domain.ports.photo_check_port import PhotoCheckPort
from src.domain.ports.pipeline_lock_port import PipelineLockPort
from src.domain.services.internal_link_service import InternalLinkService
from src.domain.services.photo_check_policy import NOT_PREPARED
from src.domain.services.quota_manager import QuotaManager
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository

NOW = datetime(2026, 12, 12, 10, 0)
BODY = "## 설치\n" + "x" * 3000 + "\n## 요금\n본문"


class FakePhotos(AiPhotoPort):
    """소제목마다 자리 하나 + 대표 1. failing에 있는 프롬프트는 그 오류 코드로 실패한다."""

    def __init__(self, failing: dict[str, str] | None = None):
        self.failing = dict(failing or {})
        self.prepared: list[str] = []
        self.empty: set[str] = set()  # 카드로 만들 내용이 없는 소제목

    def plan(self, keyword, title, markdown, allows_ai_photos):
        if not allows_ai_photos:
            return []
        headings = [line[3:] for line in markdown.splitlines() if line.startswith("## ")]
        return [PhotoSlot("", f"{keyword} cover")] + [
            PhotoSlot(h, f"{keyword} - {h}", "줄글" if h in self.empty else "") for h in headings
        ]

    def prepare(self, slot):
        self.prepared.append(slot.prompt)
        return self.failing.get(slot.prompt, "")

    def accept_upload(self, prompt, data):
        return False


class MemoryChecks(PhotoCheckPort):
    def __init__(self, broken: bool = False) -> None:
        self.rows: dict[int, PhotoCheck] = {}
        self.broken = broken

    def get(self, row_index):
        return self.rows.get(row_index)

    def save(self, row_index, check):
        if self.broken:
            raise OSError("disk full")
        self.rows[row_index] = check


class RecordingNotifier(NotificationPort):
    def __init__(self, broken: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.broken = broken

    def send(self, message, level="INFO"):
        if self.broken:
            raise RuntimeError("telegram down")
        self.sent.append((message, level))
        return True


class FakeLock(PipelineLockPort):
    def acquire(self):
        return True

    def release(self):
        pass


def _post(row=2, keyword="AI 보안", content_type="", body=BODY) -> Post:
    return Post(row_index=row, keyword=keyword, status=PostStatus.PENDING,
                content=PostContent(title=f"{keyword} 점검법", body_markdown=body),
                quality_score=90, content_type=content_type)


class World:
    def __init__(self, failing=None, posts=None, broken_notifier=False, broken_checks=False):
        self.repo = InMemoryPostRepository(posts or [_post()])
        self.photos = FakePhotos(failing)
        self.checks = MemoryChecks(broken_checks)
        self.notifier = RecordingNotifier(broken_notifier)
        self.gate = PhotoGate(self.photos, self.checks)
        self.use_case = PrepareAiPhotosUseCase(
            self.repo, self.gate, self.photos, self.checks, self.notifier,
            dashboard_url="https://dash.example/", clock=lambda: NOW,
        )

    def post(self, row=2) -> Post:
        return next(p for p in self.repo.find_all() if p.row_index == row)


class TestPrepare:
    def test_모두_만들면_기록하고_알리지_않는다(self):
        w = World()
        result = w.use_case.execute(2)

        assert result.outcome is ManualPublishOutcome.PREPARED
        assert "3장" in result.message
        assert w.photos.prepared == ["AI 보안 cover", "AI 보안 - 설치", "AI 보안 - 요금"]
        assert w.checks.get(2).gaps == ()
        assert w.checks.get(2).checked_at == "2026-12-12T10:00:00"
        assert w.notifier.sent == []
        assert w.gate.blockers(w.post()) == []

    def test_같은_계획으로_또_빠지면_시도_횟수가_늘고_다_되면_1로(self):
        """재리뷰 N4: 일시 오류 재시도 상한의 근거."""
        w = World(failing={"AI 보안 - 설치": "503"})
        w.use_case.execute(2, alert=False)
        w.use_case.execute(2, alert=False)
        assert w.checks.get(2).attempts == 2

    def test_alert_False면_빠져도_스스로_알리지_않는다(self):
        """#28 독립 리뷰 #5: 자동 발행이 부를 때는 그쪽이 1통만 보낸다."""
        w = World(failing={"AI 보안 - 설치": "402"})
        result = w.use_case.execute(2, alert=False)

        assert result.outcome is ManualPublishOutcome.FAILED and "402" in result.message
        assert w.notifier.sent == []
        assert w.checks.get(2).gaps  # 기록은 그대로 남긴다

    def test_실패한_자리는_소제목_프롬프트_오류코드로_남고_텔레그램은_한_번(self):
        w = World(failing={"AI 보안 - 설치": "402", "AI 보안 - 요금": "402"})
        result = w.use_case.execute(2)

        assert result.outcome is ManualPublishOutcome.FAILED
        assert "2장 빠짐" in result.message
        assert w.checks.get(2).gaps == (
            PhotoGap("설치", "AI 보안 - 설치", "402"), PhotoGap("요금", "AI 보안 - 요금", "402"),
        )
        assert len(w.notifier.sent) == 1
        text, level = w.notifier.sent[0]
        assert "AI 보안 점검법" in text and "2장" in text and "402" in text
        assert "AI 보안 - 설치" not in text  # 프롬프트는 대시보드에서만
        assert "https://dash.example/" in text
        assert level == "WARNING"

    def test_템빨_글은_자리가_없어_만들지도_기록하지도_않는다(self):
        w = World(posts=[_post(content_type="템빨")])
        result = w.use_case.execute(2)
        assert result.outcome is ManualPublishOutcome.PREPARED
        assert w.photos.prepared == [] and w.checks.get(2) is None

    def test_카드가_없는_자리는_세지_않고_이유를_알리며_막지_않는다(self):
        w = World()
        w.photos.empty = {"요금"}
        result = w.use_case.execute(2)
        assert result.outcome is ManualPublishOutcome.PREPARED
        assert "2장" in result.message and "요금(줄글)" in result.message
        status = w.gate.status(w.post())
        assert status.slot_count == 2 and [s.heading for s in status.empty] == ["요금"]
        assert not w.gate.blockers(w.post()) and not w.notifier.sent

    def test_없는_행은_거부(self):
        assert World().use_case.execute(99).outcome is ManualPublishOutcome.REJECTED

    def test_알림이_실패해도_기록은_남고_결과를_돌려준다(self):
        w = World(failing={"AI 보안 cover": "500"}, broken_notifier=True)
        assert w.use_case.execute(2).outcome is ManualPublishOutcome.FAILED
        assert len(w.checks.get(2).gaps) == 1


class TestResolve:
    def test_사진_없이_진행하면_차단이_풀린다(self):
        w = World(failing={"AI 보안 - 설치": "402"})
        w.use_case.execute(2)
        assert w.gate.blockers(w.post())

        assert w.use_case.resolve(2, "사진 없이 진행") is True
        assert w.gate.blockers(w.post()) == []
        assert w.checks.get(2).resolved == "사진 없이 진행"

    def test_빠진_자리가_없으면_해제할_것도_없다(self):
        w = World()
        assert w.use_case.resolve(2, "사진 올림") is False
        w.use_case.execute(2)
        assert w.use_case.resolve(2, "사진 올림") is False


class TestGate:
    def test_미리_만들지_않은_글은_막는다(self):
        w = World()
        assert w.gate.blockers(w.post()) == [NOT_PREPARED]

    def test_본문_문장만_고치면_다시_만들_필요가_없다(self):
        w = World()
        w.use_case.execute(2)
        post = w.post()
        post.content = PostContent(title="t", body_markdown=BODY + "\n추가 문장")
        assert w.gate.blockers(post) == []

    def test_소제목을_바꾸면_다시_만들어야_한다(self):
        w = World()
        w.use_case.execute(2)
        post = w.post()
        post.content = PostContent(title="t", body_markdown=BODY.replace("요금", "가격"))
        assert w.gate.blockers(post) == [NOT_PREPARED]

    def test_상태_요약(self):
        w = World(failing={"AI 보안 - 설치": "402"})
        assert w.gate.status(w.post()).prepared is False
        w.use_case.execute(2)
        status = w.gate.status(w.post())
        assert status.prepared is True and status.slot_count == 3
        assert status.open_gaps == (PhotoGap("설치", "AI 보안 - 설치", "402"),)


class TestPublishFailures:
    def test_발행_때_새로_실패하면_기록하고_알린다(self):
        w = World()
        w.use_case.execute(2)
        w.use_case.record_publish_failures(2, [("AI 보안 cover", "500")])

        assert w.checks.get(2).open_gaps == (PhotoGap("", "AI 보안 cover", "500"),)
        assert len(w.notifier.sent) == 1 and "500" in w.notifier.sent[0][0]

    def test_이미_받아들인_자리의_실패는_다시_알리지_않는다(self):
        w = World(failing={"AI 보안 - 설치": "402"})
        w.use_case.execute(2)
        w.use_case.resolve(2, "사진 없이 진행")
        w.notifier.sent.clear()

        w.use_case.record_publish_failures(2, [("AI 보안 - 설치", "402")])
        assert w.notifier.sent == []
        assert w.checks.get(2).resolved == "사진 없이 진행"

    def test_실패가_없으면_아무것도_하지_않는다(self):
        w = World()
        w.use_case.record_publish_failures(2, [])
        assert w.checks.get(2) is None and w.notifier.sent == []

    def test_계획에_없는_프롬프트도_알리고_소제목_없이_기록한다(self):
        w = World()
        w.use_case.record_publish_failures(2, [("unknown", "연결 실패")])
        assert w.checks.get(2).open_gaps == (PhotoGap("", "unknown", "연결 실패"),)
        assert len(w.notifier.sent) == 1


class TestSaveFailure:
    """qa ③: 기록 저장이 실패해도 텔레그램 알림은 나간다."""

    def test_발행_실패_기록을_못_남겨도_알린다(self, caplog):
        w = World(broken_checks=True)
        w.use_case.record_publish_failures(2, [("AI 보안 cover", "500")])
        assert len(w.notifier.sent) == 1 and "500" in w.notifier.sent[0][0]
        assert "사진 점검 기록 저장 실패" in caplog.text

    def test_미리_만들기_기록을_못_남겨도_알리고_실패로_돌려준다(self):
        w = World(failing={"AI 보안 cover": "402"}, broken_checks=True)
        result = w.use_case.execute(2)
        assert result.outcome is ManualPublishOutcome.FAILED
        assert len(w.notifier.sent) == 1

    def test_모두_만들었어도_기록을_못_남기면_실패로_알려_준다(self):
        w = World(broken_checks=True)
        result = w.use_case.execute(2)
        assert result.outcome is ManualPublishOutcome.FAILED
        assert "기록을 저장하지 못" in result.message


class TestBlocking:
    def test_수동_발행도_사진_점검이_막고_브라우저를_열지_않는다(self):
        w = World(failing={"AI 보안 - 설치": "402"})
        w.use_case.execute(2)
        browser = MockBrowserAdapter(publish_url="https://blog.naver.com/x/1")
        selected = PublishSelectedPostUseCase(
            repo=w.repo, browser=browser, enricher=InternalLinkEnricher(InternalLinkService()),
            quota=QuotaManager(daily_limit=1), lock=FakeLock(), photo_gate=w.gate,
        )
        result = selected.execute(2)
        assert result.outcome is ManualPublishOutcome.REJECTED
        assert "카드 이미지 1장 빠짐" in result.message
        assert w.post().status == PostStatus.PENDING

        w.use_case.resolve(2, "사진 올림")
        assert selected.execute(2).outcome is ManualPublishOutcome.PUBLISHED

    def test_자동_발행은_사진이_막힌_글을_고르지_않는다(self):
        """#28: 승인 없이 고르므로 막힌 글은 조용히 건너뛴다(빠짐 알림은 사진 만들 때 이미 갔다)."""
        w = World(posts=[_post(2, "막힌 글"), _post(3, "준비된 글")])
        w.use_case.execute(3)
        w.notifier.sent.clear()
        published: list[int] = []

        class Publisher:
            def execute(self, row_index):
                published.append(row_index)
                return PublishSelectedPostUseCase(
                    repo=w.repo, browser=MockBrowserAdapter(publish_url="https://x/1"),
                    enricher=InternalLinkEnricher(InternalLinkService()),
                    quota=QuotaManager(daily_limit=1), lock=FakeLock(), photo_gate=w.gate,
                ).execute(row_index)

        PublishReadyPostUseCase(w.repo, Publisher(), w.notifier, photo_gate=w.gate).execute()

        assert published == [3]
        assert w.post(2).status == PostStatus.PENDING


class UploadPhotos(FakePhotos):
    """빈 자리에 올린 사진을 받는다. bad는 이미지가 아닌 바이트."""

    def __init__(self, failing=None):
        super().__init__(failing)
        self.uploaded: dict[str, bytes] = {}

    def accept_upload(self, prompt, data):
        if data == b"bad":
            return False
        self.uploaded[prompt] = data
        return True


class TestFillGap:
    def _world(self) -> World:
        w = World(failing={"AI 보안 cover": "402", "AI 보안 - 설치": "402"})
        w.photos = UploadPhotos(w.photos.failing)
        w.gate = PhotoGate(w.photos, w.checks)
        w.use_case = PrepareAiPhotosUseCase(
            w.repo, w.gate, w.photos, w.checks, w.notifier, clock=lambda: NOW,
        )
        w.use_case.execute(2, alert=False)
        return w

    def test_올린_사진을_그_자리_프롬프트로_보관하고_자리를_채운다(self):
        w = self._world()
        result = w.use_case.fill_gap(2, 2, b"jpeg", w.checks.get(2).gap_id(2))
        assert result.ok and result.remaining == 1
        assert w.photos.uploaded == {"AI 보안 - 설치": b"jpeg"}
        assert [g.prompt for g in w.checks.get(2).open_gaps] == ["AI 보안 cover"]

    def test_모두_채우면_발행_차단이_풀린다(self):
        w = self._world()
        w.use_case.fill_gap(2, 1, b"a", w.checks.get(2).gap_id(1))
        result = w.use_case.fill_gap(2, 1, b"b", w.checks.get(2).gap_id(1))
        assert result.ok and result.remaining == 0
        assert w.gate.blockers(w.post()) == []

    def test_본문은_바꾸지_않는다(self):
        w = self._world()
        before = w.post().content.body_markdown
        w.use_case.fill_gap(2, 1, b"a", w.checks.get(2).gap_id(1))
        assert w.post().content.body_markdown == before

    def test_이미지가_아니면_기록을_바꾸지_않는다(self):
        w = self._world()
        result = w.use_case.fill_gap(2, 1, b"bad", w.checks.get(2).gap_id(1))
        assert not result.ok and "사진 파일" in result.message
        assert len(w.checks.get(2).open_gaps) == 2

    def test_없는_자리_번호는_거부한다(self):
        w = self._world()
        assert not w.use_case.fill_gap(2, 3, b"a", w.checks.get(2).gap_id(3)).ok
        assert not w.use_case.fill_gap(2, 0, b"a", w.checks.get(2).gap_id(0)).ok

    def test_빈_자리가_없으면_거부한다(self):
        w = World()
        w.photos = UploadPhotos()
        w.use_case = PrepareAiPhotosUseCase(
            w.repo, PhotoGate(w.photos, w.checks), w.photos, w.checks, w.notifier,
        )
        assert not w.use_case.fill_gap(2, 1, b"a", "stale").ok


def test_자리_시작_전에_진행_상황을_알린다():
    w = World()
    seen = []
    w.use_case.execute(2, progress=lambda n, total: seen.append((n, total, len(w.photos.prepared))))
    assert seen == [(1, 3, 0), (2, 3, 1), (3, 3, 2)]


def test_준비_도중_바뀐_계획의_기록은_보존한다():
    w = World()
    newer = PhotoCheck("다른 계획")

    def change(number, total):
        w.checks.save(2, newer)

    result = w.use_case.execute(2, progress=change)
    assert w.checks.get(2) == newer
    assert result.outcome is not ManualPublishOutcome.PREPARED


def test_다른_행의_생략은_현재_행에_적용하지_않는다():
    w = World()
    other = PhotoCheck("다른 행", resolved="사진 없이 진행")
    w.use_case.execute(2, progress=lambda n, t: w.checks.save(3, other))
    assert not w.checks.get(2).resolved
    assert w.checks.get(3) == other


def test_준비_중_원고의_사진_계획이_바뀌면_기록하지_않는다():
    w = World()

    def change(number, total):
        w.post().content = PostContent(title="교체", body_markdown="## 다른 제목")

    result = w.use_case.execute(2, progress=change)
    assert result.outcome is ManualPublishOutcome.REJECTED
    assert w.checks.get(2) is None


def test_발행_실패_병합_중_생략_결정을_덮지_않는다(monkeypatch):
    w = World(failing={"AI 보안 cover": "503"})
    w.use_case.execute(2, alert=False)
    now = w.use_case._now

    def decide():
        assert w.use_case.resolve(2, "사진 없이 진행")
        return now()

    monkeypatch.setattr(w.use_case, "_now", decide)
    w.use_case.record_publish_failures(2, [("AI 보안 cover", "500")])
    assert w.checks.get(2).resolved == "사진 없이 진행"
    assert not w.notifier.sent


def test_준비_결정_후_계획이_바뀌면_생성_전_중단한다():
    w = World()
    expected = w.gate.status(w.post())
    w.post().content = PostContent(title="교체", body_markdown="## 변경")
    assert w.use_case.execute(2, expected=expected).outcome is ManualPublishOutcome.REJECTED
    assert not w.photos.prepared


def test_다른_자리의_새_실패를_알리되_앞선_생략은_보존한다():
    w = World(failing={"AI 보안 cover": "503"})
    w.use_case.execute(2, alert=False)
    assert w.use_case.resolve(2, "사진 없이 진행")
    before = w.checks.get(2)
    w.use_case.record_publish_failures(2, [("AI 보안 - 설치", "500")])
    assert w.checks.get(2) == before
    assert len(w.notifier.sent) == 1


def test_조회_중_재준비해도_이미_발행된_사진_누락은_알린다(monkeypatch):
    w = World()
    w.use_case.execute(2)
    latest = PhotoCheck(w.checks.get(2).plan_fingerprint, checked_at="새 기록")
    find = w.use_case._find

    def refresh(row):
        w.checks.save(row, latest)
        return find(row)

    monkeypatch.setattr(w.use_case, "_find", refresh)
    w.use_case.record_publish_failures(2, [("AI 보안 cover", "사진 보관본 없음")])
    assert w.checks.get(2) == latest
    assert len(w.notifier.sent) == 1 and w.notifier.sent[0][1] == "WARNING"
