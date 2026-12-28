"""PublishReadyPostUseCase — 품질 게이트를 통과한 네이버 글 1건을 정해진 시각에 자동 발행.

#16에서는 사람이 대시보드에서 '자동 발행 승인'을 누른 글만 발행했다. #28(2026-12-22 결정)부터는
승인 없이, 발행대기 글 중 발행 불가 사유가 없는 글을 오래된 행(먼저 만든 글)부터 1건 고른다.
발행은 PublishSelectedPostUseCase에 맡긴다 — 잠금(.pipeline_b.lock), 잠금 안 재조회, 발행 불가
사유(3,000자·품질 점수·재검증), 하루 한도, 중복 키워드를 수동 발행과 같은 코드로 거친다.
여기서 더하는 것은 대상 선택, 카드 이미지 준비, 알림이다.

- 오늘 한도를 다 썼으면 아무것도 하지 않고 끝낸다(사진 준비·경고 소음 없음).
- 중복 키워드 글은 이번 실행에서 빼고, 블로그에 확실히 있는 글(발행완료·수정 중)과 겹칠 때만
  잠금(.pipeline_b.lock) 안에서 다시 읽어 확인한 뒤 보관(보류)한다 — 맨 앞에 두면 매일 거부되며
  대기열이 멈춘다(독립 리뷰 #1). 발행중·결과 불명 글과만 겹치면 쓰지 않는다(그 글이 실패하면
  발행대기로 돌아와 이 글이 중복이 아니게 될 수 있다, 재리뷰 N1).
- 본문에 [[…]] 자리표시가 남은 글은 막는다(네이버 규칙, strict_placeholders).
- 막힌 글은 글마다 사유를 로그에 남기고, 발행대기가 있는데 발행 가능 0건이면 사유를 1통으로 알린다.

카드 이미지(#20 게이트, #28 결정 A): 고른 글의 사진을 아직 만들지 않았거나, 빠진 자리가 모두 일시
오류(시간 초과·연결 실패·5xx·429)이고 시도 상한(MAX_PHOTO_ATTEMPTS) 전이면 만든다. 처음 만드는
글을 재시도보다 먼저 만든다(고정 5xx 글이 상한을 다 쓰지 않게, 재리뷰 N4).
다 만들면 발행하고, 빠지면 1통 알린 뒤 다음 글로 넘어간다. 영구 오류(402 등)로 빠진 글은
사람이 사진을 올리거나 '사진 없이 진행'을 누르기 전에는 발행되지 않는다(게이트 우회 없음).
한 번 실행에 MAX_PHOTO_PREPARES_PER_RUN건까지만 만들고, 상한에 닿으면 만들기만 멈춘다 —
이미 준비된 글은 계속 후보다.

로그인: 저장된 세션 확인(browser.login)만 한다. 아이디·비밀번호 입력, 2단계 승인 대기,
캡차 처리는 하지 않는다 — 실패하면 중단하고 사람에게 다시 로그인하라고 알린다.

실패: 발행을 누르기 전 거부(잠금·한도·로그인)와 플랫폼 일일 한도는 발행대기로 남아 다음
실행 때 다시 시도한다. 확실한 실패·결과 불명은 발행실패로 남아 사람이 대시보드에서 본다.
"""
from __future__ import annotations

import logging
from typing import Protocol

from src.application.services.photo_gate import PhotoGate, PhotoStatus
from src.application.use_cases.publish_selected_post import (
    LOGIN_FAILED,
    ManualPublishOutcome,
    ManualPublishResult,
)
from src.domain.entities.post import Post
from src.domain.ports.notification_port import NotificationPort
from src.domain.ports.pipeline_lock_port import PipelineLockPort
from src.domain.ports.post_repository import PostRepository
from src.domain.services.photo_check_policy import retryable_check
from src.domain.services.publish_policy import (
    claimed_keywords,
    confirmed_keywords,
    duplicate_reason,
)
from src.domain.services.quota_manager import QuotaManager
from src.domain.value_objects.post_status import PostStatus

logger = logging.getLogger(__name__)

_PREFIX = "[네이버 자동 발행]"
MAX_PHOTO_PREPARES_PER_RUN = 3
_MAX_LISTED = 5  # '발행 가능 0건' 알림에 적는 글 수


class SelectedPublisher(Protocol):
    def execute(self, row_index: int) -> ManualPublishResult: ...


class PhotoPreparer(Protocol):
    """PrepareAiPhotosUseCase — 다 만들면 PREPARED, 빠지면 FAILED. alert=False면 알리지 않는다."""

    def execute(
        self, row_index: int, *, alert: bool, expected: PhotoStatus,
    ) -> ManualPublishResult: ...


class PublishReadyPostUseCase:
    def __init__(
        self,
        repo: PostRepository,
        publisher: SelectedPublisher,
        notifier: NotificationPort,
        dashboard_url: str = "",
        photo_gate: PhotoGate | None = None,
        photo_preparer: PhotoPreparer | None = None,
        quota: QuotaManager | None = None,
        lock: PipelineLockPort | None = None,
    ):
        self._repo = repo
        self._publisher = publisher
        self._notifier = notifier
        self._dashboard_url = dashboard_url
        self._photo_gate = photo_gate  # 사진 빠짐이 남은 글은 고르지 않는다(#20)
        self._photo_preparer = photo_preparer
        self._quota = quota
        self._lock = lock  # 중복 보관 쓰기용 — 없으면 보관하지 않고 건너뛰기만 한다

    def execute(self) -> ManualPublishResult | None:
        """발행할 글이 없으면 None(브라우저를 열지 않는다). 있으면 1건의 결과."""
        if self._quota is not None and not self._quota.can_publish(
            self._repo.count_published_today(),
        ):
            logger.info("오늘 발행 한도를 이미 썼음 — 자동 발행 건너뜀")
            return None
        all_posts = self._repo.find_all()
        pending = sorted((p for p in all_posts if p.status == PostStatus.PENDING),
                         key=lambda p: p.row_index)
        blocked: list[tuple[Post, list[str]]] = []  # 요약 알림에 넣을 글(이미 알린 글 제외)
        candidates = self._quality_passing(all_posts, pending, blocked)
        target = self._first_with_photos(candidates, blocked)
        if target is None:
            logger.info(f"자동 발행 대상 없음 (발행대기 {len(pending)}건, "
                        f"품질 게이트 통과 {len(candidates)}건, 사진까지 준비 0건)")
            if blocked:  # 모두 이미 알렸으면(사진 준비 실패 등) 요약은 보내지 않는다
                self._warn_nothing_ready(len(pending), blocked)
            return None

        logger.info(f"자동 발행 대상: row={target.row_index} keyword={target.keyword}")
        try:
            result = self._publisher.execute(target.row_index)
        except Exception as exc:
            logger.exception("자동 발행 또는 결과 저장 실패: row=%s", target.row_index)
            message = f"발행 또는 보호 기록 저장 오류({type(exc).__name__}) — 발행 결과 확인 필요"
            self._send(f"{target.row_index}행 {message}", "ERROR")
            return ManualPublishResult.failed(target.row_index, message)
        self._notify(target, result, self._still_pending(target.row_index))
        return result

    def _quality_passing(
        self, all_posts: list[Post], pending: list[Post], blocked: list[tuple[Post, list[str]]],
    ) -> list[Post]:
        claimed = claimed_keywords(all_posts)
        confirmed = confirmed_keywords(all_posts)
        passing: list[Post] = []
        for post in pending:
            reasons = post.publish_blockers(strict_placeholders=True)
            if reasons:
                self._block(post, reasons, blocked)
                continue
            duplicate = duplicate_reason(post, claimed)
            if not duplicate:
                passing.append(post)
            elif duplicate_reason(post, confirmed):
                self._hold_duplicate(post.row_index)
            else:  # 발행중·결과 불명 글과만 겹친다 — 쓰지 않고 이번만 건너뛴다
                self._block(post, [f"{duplicate} — 겹치는 글이 발행 중이거나 결과 불명"], blocked)
        return passing

    def _hold_duplicate(self, row_index: int) -> None:
        """블로그에 확실히 있는 글과 겹치는 글을 보관한다 — 잠금 안에서 다시 읽고 확인한 뒤에만."""
        if self._lock is None or not self._lock.acquire():
            logger.info(f"중복 글 보관 건너뜀(잠금 없음·점유): row={row_index} — 다음 실행 때")
            return
        try:
            posts = self._repo.find_all()
            post = next((p for p in posts if p.row_index == row_index), None)
            if post is None or post.status != PostStatus.PENDING:
                return
            duplicate = duplicate_reason(post, confirmed_keywords(posts))
            if not duplicate:
                return
            post.mark_hold(f"자동 발행 보류 — {duplicate}")
            self._repo.save(post)
        except Exception:
            logger.exception(f"중복 글 보관 실패: row={row_index}")
            return
        finally:
            self._lock.release()
        logger.info(f"중복 글 보관: row={row_index} {duplicate}")
        self._send(
            f"{row_index}행 '{post.keyword}' 보관: {duplicate}"
            " — 이미 올라간 글과 겹쳐 자동 발행에서 뺌, 대시보드에서 확인",
            "WARNING",
        )

    def _first_with_photos(
        self, candidates: list[Post], blocked: list[tuple[Post, list[str]]],
    ) -> Post | None:
        """오래된 글부터 사진 게이트를 본다. 만들 수 있으면 만들어 보고, 통과한 첫 글을 준다."""
        prepares = 0
        # 처음 만드는 글을 일시 오류 재시도보다 먼저(같은 묶음 안에서는 오래된 행부터)
        if self._photo_gate is None:
            return next(iter(candidates), None)
        # 정렬과 준비 결정에 같은 기록을 사용한다. 조회가 끝난 뒤의 결정을 덮지 않는다.
        statuses = {p.row_index: self._photo_gate.status(p) for p in candidates}

        def priority(post: Post) -> tuple[bool, int]:
            return retryable_check(statuses[post.row_index].check), post.row_index

        for post in sorted(candidates, key=priority):
            status = statuses[post.row_index]
            reasons = list(status.blockers)
            if reasons and self._should_prepare(status):
                if prepares >= MAX_PHOTO_PREPARES_PER_RUN:
                    logger.info(f"카드 이미지 준비 상한({MAX_PHOTO_PREPARES_PER_RUN}건) 도달:"
                                f" row={post.row_index} 다음 실행으로")
                    self._block(post, reasons, blocked)
                    continue
                prepares += 1
                if not self._prepare(post, status):  # 실패는 _prepare가 이미 1통 알렸다
                    logger.info(f"자동 발행 제외: row={post.row_index} — 사진 준비 실패")
                    continue
                reasons = self._photo_gate.blockers(post)
            elif not reasons and self._photo_gate.status(post) != status:
                continue
            if not reasons:
                return post
            self._block(post, reasons, blocked)
        return None

    def _should_prepare(self, status: PhotoStatus) -> bool:
        return self._photo_preparer is not None and (
            not status.prepared or retryable_check(status.check)
        )

    def _prepare(self, post: Post, status: PhotoStatus) -> bool:
        logger.info(f"자동 발행 전 카드 이미지 만들기: row={post.row_index}")
        try:
            result = self._photo_preparer.execute(  # type: ignore[union-attr]
                post.row_index, alert=False, expected=status,  # 알림은 아래 1통만(독립 리뷰 #5)
            )
        except Exception:  # 예외 원문에 요청 주소와 프롬프트가 포함될 수 있다.
            logger.warning("카드 이미지 만들기 오류: row=%s", post.row_index)
            result = ManualPublishResult.failed(post.row_index, "사진 만들기 오류")
        if result.outcome is ManualPublishOutcome.PREPARED:
            return True
        self._send(
            f"{post.row_index}행 '{post.keyword}' 카드 이미지 준비 실패: {result.message}"
            " — 이 글은 건너뛰고 다음 글로 넘어감",
            "WARNING",
        )
        return False

    @staticmethod
    def _block(post: Post, reasons: list[str], blocked: list[tuple[Post, list[str]]]) -> None:
        logger.info(f"자동 발행 제외: row={post.row_index} — {', '.join(reasons)}")
        blocked.append((post, reasons))

    def _warn_nothing_ready(self, pending: int, blocked: list[tuple[Post, list[str]]]) -> None:
        lines = [f"- {post.row_index}행 '{post.keyword}': {reasons[0] if reasons else '사유 없음'}"
                 for post, reasons in blocked[:_MAX_LISTED]]
        more = f"\n외 {len(blocked) - _MAX_LISTED}건" if len(blocked) > _MAX_LISTED else ""
        self._send(
            f"발행대기 {pending}건 중 오늘 발행할 수 있는 글이 없습니다:\n"
            + "\n".join(lines) + more,
            "WARNING",
        )

    def _still_pending(self, row_index: int) -> bool | None:
        """발행 뒤에도 발행대기인지 — 알림 문구는 실제 상태를 따른다(플랫폼 한도는 남긴다).

        시트를 다시 읽지 못하면 None(모름). 발행 결과 알림이 재조회 실패에 묻히면 안 된다.
        """
        try:
            posts = self._repo.find_all()
        except Exception:
            logger.exception(f"자동 발행 뒤 상태 재조회 실패: row={row_index}")
            return None
        post = next((p for p in posts if p.row_index == row_index), None)
        return post is not None and post.status == PostStatus.PENDING

    def _notify(
        self, post: Post, result: ManualPublishResult, still_pending: bool | None,
    ) -> None:
        where = f"{result.row_index}행 '{post.keyword}'"
        if result.outcome is ManualPublishOutcome.PUBLISHED:
            self._send(f"{where} 발행 완료 — {result.message}\n{result.url}", "INFO")
        elif result.outcome is ManualPublishOutcome.FAILED and result.message.startswith(
            LOGIN_FAILED,
        ):
            self._send(
                f"{where} 중단: 네이버 세션 만료. 대시보드에서 [네이버 다시 로그인]을 누르고"
                " 폰 네이버 앱에서 승인하세요 — 다음 실행 때 발행",
                "WARNING",
            )
        elif result.outcome is ManualPublishOutcome.REJECTED:
            self._send(f"{where} 건너뜀: {result.message} — 다음 실행 때 다시 시도", "WARNING")
        elif still_pending is None:  # 재조회 실패 — 지금 상태를 단정하지 않는다
            self._send(
                f"{where} 실패: {result.message} — 상태 확인 실패(시트 재조회 오류),"
                " 대시보드에서 확인",
                "ERROR",
            )
        elif still_pending:  # 플랫폼 일일 한도 등 — 확실히 안 올라갔고 발행대기로 돌아갔다
            self._send(f"{where} 실패: {result.message} — 다음 실행 때 다시 시도", "WARNING")
        else:
            self._send(
                f"{where} 실패: {result.message} — 발행실패로 남김, 대시보드에서 확인",
                "ERROR",
            )

    def _send(self, message: str, level: str) -> None:
        text = f"{_PREFIX} {message}"
        if self._dashboard_url:
            text += f"\n{self._dashboard_url}"
        try:
            self._notifier.send(text, level)
        except Exception:  # 알림 실패가 발행 결과 기록을 막지 않게 — 로그에는 남긴다
            logger.exception("자동 발행 알림 전송 실패")
