"""AI 사진 미리 만들기(#20) — 기록·알림·해제, 그리고 자동 발행 승인·발행 차단."""
from __future__ import annotations

from datetime import datetime

import pytest

from src.application.services.internal_link_enricher import InternalLinkEnricher
from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.edit_post import EditPostUseCase
from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase
from src.application.use_cases.publish_approved_post import PublishApprovedPostUseCase
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    PublishSelectedPostUseCase,
)
from src.domain.entities.post import Post
from src.domain.exceptions import AutoPublishNotAllowedError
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

    def plan(self, keyword, markdown, allows_ai_photos):
        if not allows_ai_photos:
            return []
        headings = [line[3:] for line in markdown.splitlines() if line.startswith("## ")]
        return [PhotoSlot("", f"{keyword} cover")] + [
            PhotoSlot(h, f"{keyword} - {h}") for h in headings
        ]

    def prepare(self, slot):
        self.prepared.append(slot.prompt)
        return self.failing.get(slot.prompt, "")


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
    def test_자동_발행_승인은_사진_점검이_막는다(self):
        w = World()
        editor = EditPostUseCase(w.repo, photo_gate=w.gate)
        with pytest.raises(AutoPublishNotAllowedError) as e:
            editor.approve_auto_publish(2, NOW)
        assert NOT_PREPARED in e.value.blockers
        assert w.post().auto_publish_approval == ""

        w.use_case.execute(2)
        assert editor.approve_auto_publish(2, NOW).is_auto_publish_approved()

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
        assert "AI 사진 1장 빠짐" in result.message
        assert w.post().status == PostStatus.PENDING

        w.use_case.resolve(2, "사진 올림")
        assert selected.execute(2).outcome is ManualPublishOutcome.PUBLISHED

    def test_자동_발행은_사진이_막힌_글을_고르지_않고_알린다(self):
        w = World(posts=[_post(2, "막힌 글"), _post(3, "준비된 글")])
        w.use_case.execute(3)
        for row in (2, 3):
            post = w.post(row)
            post.approve_for_auto_publish(NOW)
            w.repo.save(post)
        w.notifier.sent.clear()
        published: list[int] = []

        class Publisher:
            def execute(self, row_index, require_auto_publish_approval=False):
                published.append(row_index)
                return PublishSelectedPostUseCase(
                    repo=w.repo, browser=MockBrowserAdapter(publish_url="https://x/1"),
                    enricher=InternalLinkEnricher(InternalLinkService()),
                    quota=QuotaManager(daily_limit=1), lock=FakeLock(), photo_gate=w.gate,
                ).execute(row_index, require_auto_publish_approval)

        PublishApprovedPostUseCase(w.repo, Publisher(), w.notifier, photo_gate=w.gate).execute()

        assert published == [3]
        assert any("막힌 글" in m and NOT_PREPARED in m for m, _ in w.notifier.sent)
