"""PublishSelectedPostUseCase — 관리자가 대시보드에서 선택한 게시물 1건 수동 발행.

자동 발행(PublishPostsUseCase)과 같은 규칙(발행 가능 조건, 일일 쿼터, 중복 키워드,
내부 링크)을 적용하되, 관리자의 명시적 선택이므로 거부 시 게시물 상태를 바꾸지 않는다.
자동 파이프라인과 같은 브라우저 프로필을 쓰므로 PipelineLockPort로 동시 실행을 막는다.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from enum import Enum

from src.application.services.internal_link_enricher import InternalLinkEnricher
from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.publish_posts import is_platform_limit
from src.domain.entities.post import (  # noqa: F401 — 기존 import 경로 유지
    MIN_QUALITY_SCORE,
    Post,
)
from src.domain.exceptions import DailyPublishLimitError
from src.domain.ports.browser_port import BrowserPort
from src.domain.ports.pipeline_lock_port import PipelineLockPort
from src.domain.ports.post_repository import PostRepository
from src.domain.ports.publish_pause import PendingPublication, PublishPause, Restore
from src.domain.services.publish_policy import (  # noqa: F401
    DUPLICATE_THRESHOLD,
    claimed_keywords,
    duplicate_reason,
)
from src.domain.services.quota_manager import QuotaManager
from src.domain.value_objects.post_status import PostStatus

logger = logging.getLogger(__name__)

LOGIN_FAILED = "로그인 실패"
# 잠금(.pipeline_b.lock)은 자동 실행과 대시보드 두 탭(발행·수정·다시 로그인)이 함께 쓴다.
# 누가 쥐었는지는 알 수 없으니 자동 실행으로 단정하지 않는다(#40)
LOCK_BUSY_MESSAGE = (
    "다른 작업(자동 실행 또는 다른 탭의 발행·로그인)이 진행 중 — 끝난 뒤 다시 시도하세요"
)


class ManualPublishOutcome(Enum):
    PUBLISHED = "published"
    FAILED = "failed"
    REJECTED = "rejected"
    DRAFTED = "drafted"  # 임시저장 시험만 함 — 시트 상태는 바뀌지 않는다
    GENERATED = "generated"  # 대시보드 '지금 생성'(n8n 실행) 성공
    REVISED = "revised"  # 발행된 글을 같은 URL에서 수정 발행
    LOGGED_IN = "logged_in"  # 대시보드 '다시 로그인'(네이버·카카오톡) 성공
    PREPARED = "prepared"  # 네이버 '카드 이미지 준비' — 모든 자리를 만들었다(#20)


@dataclass(frozen=True)
class ManualPublishResult:
    outcome: ManualPublishOutcome
    row_index: int
    message: str
    url: str = ""

    @classmethod
    def rejected(cls, row_index: int, message: str) -> ManualPublishResult:
        return cls(ManualPublishOutcome.REJECTED, row_index, message)

    @classmethod
    def failed(cls, row_index: int, message: str) -> ManualPublishResult:
        return cls(ManualPublishOutcome.FAILED, row_index, message)


def publish_blockers(post: Post, strict_placeholders: bool = False) -> list[str]:
    """발행을 막는 사유 목록 (비어 있으면 발행 가능). 자동 발행과 같은 Post.publish_blockers.

    strict_placeholders: 네이버만 — 남은 [[…]] 자리표시를 막는다(#28).
    """
    return post.publish_blockers(strict_placeholders)


class PublishSelectedPostUseCase:
    def __init__(
        self,
        repo: PostRepository,
        browser: BrowserPort,
        enricher: InternalLinkEnricher,
        quota: QuotaManager,
        lock: PipelineLockPort,
        photo_gate: PhotoGate | None = None,
        strict_placeholders: bool = False,
        pause: PublishPause | None = None,
        automatic: bool = False,
    ):
        self._pause = pause
        self._automatic = automatic
        self._repo = repo
        self._browser = browser
        self._strict_placeholders = strict_placeholders  # 네이버만(#28)
        self._enricher = enricher
        self._quota = quota
        self._lock = lock
        # 네이버만(#20): 카드 이미지를 미리 만들지 않았거나 빠진 자리가 남은 글은 발행하지 않는다
        self._photo_gate = photo_gate
        # 시트 저장이 실패해도 외부 발행 결과를 사진 누락 알림에 전달한다.
        self.last_attempt: Post | None = None

    def execute(self, row_index: int) -> ManualPublishResult:
        self.last_attempt = None
        # 잠금을 먼저 잡고 시트를 읽는다 — 잠금 전에 읽은 상태·쿼터·중복 판단은 그 사이
        # 자동 실행이 바꿨을 수 있다(오래된 판단으로 발행하지 않기)
        if not self._lock.acquire():
            return ManualPublishResult.rejected(row_index, LOCK_BUSY_MESSAGE)
        try:
            if self._automatic and self._pause and self._pause.reason():
                return ManualPublishResult.rejected(row_index, "자동 발행 중단 중")
            if self._pause and not self._automatic and not self._pause.reconciled(self._verify):
                return ManualPublishResult.rejected(
                    row_index, "이전 발행 결과와 시트가 일치하는지 확인 후 재시도하세요.",
                )
            return self._execute_locked(row_index)
        finally:
            self._lock.release()

    def _verify(self, pending: PendingPublication) -> bool:
        return pending.confirmed_by(self._repo)

    def _execute_locked(self, row_index: int) -> ManualPublishResult:
        all_posts = self._repo.find_all()
        post = next((p for p in all_posts if p.row_index == row_index), None)
        if post is None:
            return ManualPublishResult.rejected(row_index, f"{row_index}행 게시물을 찾을 수 없음")

        blockers = publish_blockers(post, self._strict_placeholders)
        if self._photo_gate is not None:
            blockers += self._photo_gate.blockers(post)
        if blockers:
            message = "발행 불가: " + ", ".join(blockers)
            logger.info("선택 발행 건너뜀: row=%s — %s", row_index, message)
            return ManualPublishResult.rejected(row_index, message)

        if not self._quota.can_publish(self._repo.count_published_today()):
            return ManualPublishResult.rejected(row_index, "오늘 발행 쿼터를 모두 사용함")

        duplicate = duplicate_reason(post, claimed_keywords(all_posts))
        if duplicate:
            return ManualPublishResult.rejected(
                row_index, f"이미 발행(또는 발행 시도)된 글과 {duplicate}",
            )

        published = [p for p in all_posts if p.status == PostStatus.PUBLISHED]
        return self._publish_with_browser(post, published)

    def _publish_with_browser(self, post: Post, published: list[Post]) -> ManualPublishResult:
        self._browser.start()
        try:
            if not self._browser.login():
                return ManualPublishResult.failed(
                    post.row_index, f"{LOGIN_FAILED} — 발행대기 유지",
                )
            self._enricher.enrich_with_related_links(
                post, published, self._enricher.identify_hubs(published),
            )
            self._enricher.attach_internal_link_map(post, published)
            return self._publish(post)
        finally:
            self._browser.stop()

    def _publish(self, post: Post) -> ManualPublishResult:
        if self._pause is None:
            post.mark_publishing()
            self._repo.save(post)
            return self._publish_post(post)
        manual = None if self._automatic else self._verify
        with self._pause.protect(post.row_index, manual) as finish:
            post.mark_publishing()
            try:
                self._repo.save(post)
            except Exception:
                # 외부 호출 전 저장 예외만 대기 행으로 복구할 수 있다.
                pending = PendingPublication(post.row_index, date.today(), before_call=True)
                try:
                    unchanged = self._verify(pending)
                except Exception:
                    logger.exception("발행 요청 전 시트 원본 확인 실패")
                    unchanged = False
                finish(Restore.PREVIOUS if unchanged else pending)
                raise

            try:
                result = self._publish_post(post)
            except Exception:
                if post.status == PostStatus.PUBLISHED and post.published_at:
                    finish(PendingPublication(post.row_index, post.published_at.date(),
                                              post.published_url))
                elif post.status != PostStatus.PUBLISHING and not post.is_publish_unconfirmed():
                    finish(self._failure_state(post))
                raise
            if result.outcome is ManualPublishOutcome.PUBLISHED:
                try:
                    finish(None)
                except OSError:
                    logger.exception("발행 후 보호 기록 해제 실패")
                    return ManualPublishResult(result.outcome, post.row_index,
                                               "발행 완료 — 자동 발행 재개 실패", result.url)
            else:
                finish(self._failure_state(post))
            return result

    def _failure_state(self, post: Post) -> str | Restore:
        if (self._automatic and post.status == PostStatus.FAILED
                and not post.is_publish_unconfirmed()):
            return f"{post.row_index}행 — {post.error_message}"
        return Restore.PREVIOUS

    def _publish_post(self, post: Post) -> ManualPublishResult:
        self.last_attempt = post
        try:
            result = self._browser.publish(post)
        except DailyPublishLimitError as e:
            return self._keep_pending(post, f"플랫폼 일일 한도: {e}")
        except Exception as e:
            # 브라우저가 어디서 멈췄는지 모른다 — 올라갔을 수 있으니 재발행 금지 표시
            logger.exception(f"수동 발행 중 예외 — 결과 불명: row={post.row_index}")
            post.mark_publish_unconfirmed(f"{type(e).__name__}: {e}")
            self._repo.save(post)
            return ManualPublishResult.failed(post.row_index, post.error_message)
        except BaseException as e:
            post.mark_publish_unconfirmed(f"중단: {type(e).__name__}")
            self._repo.save(post)
            raise

        if not result.success and is_platform_limit(result.error):
            return self._keep_pending(post, f"플랫폼 일일 한도: {result.error}")
        if not result.success:
            post.mark_failed(result.error)
            self._repo.save(post)
            return ManualPublishResult.failed(post.row_index, f"발행 실패: {result.error}")

        post.mark_published(result.url, entry_id=result.entry_id)
        message = "발행 완료"
        if result.warnings:
            # 발행은 됐다 — 상태는 발행완료로 두고, 고칠 거리를 시트 오류 열과 결과에 남긴다
            post.error_message = f"발행 후 점검: {'; '.join(result.warnings)}"[:200]
            message += f" — 점검 경고 {len(result.warnings)}건: {'; '.join(result.warnings)}"
        self._repo.save(post)
        logger.info(f"수동 발행 완료: {post.keyword} → {result.url}")
        return ManualPublishResult(
            ManualPublishOutcome.PUBLISHED, post.row_index, message, url=result.url,
        )

    def _keep_pending(self, post: Post, reason: str) -> ManualPublishResult:
        """플랫폼이 거부했다 — 확실히 안 올라갔으므로 발행대기로 되돌린다."""
        post.reset_to_pending()
        post.error_message = reason[:200]
        self._repo.save(post)
        return ManualPublishResult.failed(post.row_index, f"{reason} — 발행대기 유지")
