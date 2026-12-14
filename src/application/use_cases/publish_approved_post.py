"""PublishApprovedPostUseCase — 승인된 네이버 글 1건을 정해진 시각에 자동 발행(#16).

사람이 대시보드에서 '자동 발행 승인'을 누른 글(Post.is_auto_publish_approved) 중 가장 먼저
승인된 1건을 고른다. 발행은 PublishSelectedPostUseCase에 맡긴다 — 잠금(.pipeline_b.lock),
잠금 안 재조회, 발행 불가 사유([[직접 해 보니]]·3,000자·품질 점수), 하루 한도, 중복 키워드를
수동 발행과 같은 코드로 거친다. 여기서 더하는 것은 대상 선택·잠금 안 승인 재확인·결과 알림이다.

로그인: 저장된 세션 확인(browser.login)만 한다. 아이디·비밀번호 입력, 2단계 승인 대기,
캡차 처리는 하지 않는다 — 실패하면 중단하고 사람에게 다시 로그인하라고 알린다.

승인 처리: 발행 성공·확실한 실패·결과 불명은 Post가 승인을 비운다(사람이 다시 보게).
잠금 점유·한도·로그인 실패처럼 글과 무관한 거부는 승인을 남겨 다음 실행 때 다시 시도한다.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Protocol

from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.publish_selected_post import (
    LOGIN_FAILED,
    NOT_APPROVED_MESSAGE,
    ManualPublishOutcome,
    ManualPublishResult,
)
from src.domain.entities.post import Post
from src.domain.ports.notification_port import NotificationPort
from src.domain.ports.post_repository import PostRepository

logger = logging.getLogger(__name__)

__all__ = ["NOT_APPROVED_MESSAGE", "PublishApprovedPostUseCase"]

_PREFIX = "[네이버 자동 발행]"


class SelectedPublisher(Protocol):
    def execute(
        self, row_index: int, require_auto_publish_approval: bool = False,
    ) -> ManualPublishResult: ...


class PublishApprovedPostUseCase:
    def __init__(
        self,
        repo: PostRepository,
        publisher: SelectedPublisher,
        notifier: NotificationPort,
        dashboard_url: str = "",
        photo_gate: PhotoGate | None = None,
    ):
        self._repo = repo
        self._publisher = publisher
        self._notifier = notifier
        self._dashboard_url = dashboard_url
        self._photo_gate = photo_gate  # 사진 빠짐이 남은 글은 고르지 않는다(#20)

    def execute(self) -> ManualPublishResult | None:
        """발행할 글이 없으면 None(브라우저를 열지 않는다). 있으면 1건의 결과."""
        approved = [p for p in self._repo.find_all() if p.is_auto_publish_approved()]
        ready = [p for p in approved if not self._blockers(p)]
        for post in approved:
            if post not in ready:
                self._warn_blocked(post)
        if not ready:
            logger.info(f"자동 발행 대상 없음 (승인 {len(approved)}건, 발행 가능 0건)")
            return None

        target = min(ready, key=_approved_at)
        logger.info(f"자동 발행 대상: row={target.row_index} keyword={target.keyword}")
        result = self._publisher.execute(target.row_index, require_auto_publish_approval=True)
        self._notify(target, result, self._still_approved(target.row_index))
        return result

    def _blockers(self, post: Post) -> list[str]:
        blockers = post.publish_blockers()
        if self._photo_gate is not None:
            blockers += self._photo_gate.blockers(post)
        return blockers

    def _still_approved(self, row_index: int) -> bool | None:
        """발행 뒤 승인이 남았는지 — 알림 문구는 실제 상태를 따른다(플랫폼 한도는 남긴다).

        시트를 다시 읽지 못하면 None(모름). 발행 결과 알림이 재조회 실패에 묻히면 안 된다.
        """
        try:
            posts = self._repo.find_all()
        except Exception:
            logger.exception(f"자동 발행 뒤 승인 상태 재조회 실패: row={row_index}")
            return None
        post = next((p for p in posts if p.row_index == row_index), None)
        return post is not None and post.is_auto_publish_approved()

    def _warn_blocked(self, post: Post) -> None:
        reasons = ", ".join(self._blockers(post))
        self._send(
            f"{post.row_index}행 '{post.keyword}' 승인됐지만 발행 불가: {reasons}"
            " — 승인 유지, 고친 뒤 다음 실행 때 발행",
            "WARNING",
        )

    def _notify(
        self, post: Post, result: ManualPublishResult, still_approved: bool | None,
    ) -> None:
        where = f"{result.row_index}행 '{post.keyword}'"
        if result.outcome is ManualPublishOutcome.PUBLISHED:
            self._send(f"{where} 발행 완료 — {result.message}\n{result.url}", "INFO")
        elif result.outcome is ManualPublishOutcome.FAILED and result.message.startswith(
            LOGIN_FAILED,
        ):
            self._send(
                f"{where} 중단: 네이버 세션 만료. 대시보드에서 [네이버 다시 로그인]을 누르고"
                " 폰 네이버 앱에서 승인하세요 — 승인 유지, 다음 실행 때 발행",
                "WARNING",
            )
        elif result.outcome is ManualPublishOutcome.REJECTED:
            self._send(f"{where} 건너뜀: {result.message} — 다음 실행 때 다시 시도", "WARNING")
        elif still_approved is None:  # 재조회 실패 — 승인이 남았는지 단정하지 않는다
            self._send(
                f"{where} 실패: {result.message} — 승인 상태 확인 실패(시트 재조회 오류),"
                " 대시보드에서 확인",
                "ERROR",
            )
        elif still_approved:  # 플랫폼 일일 한도 등 — 확실히 안 올라갔고 발행대기로 돌아갔다
            self._send(f"{where} 실패: {result.message} — 승인 유지, 다음 실행 때 다시 시도",
                       "WARNING")
        else:
            self._send(
                f"{where} 실패: {result.message} — 승인 해제, 대시보드에서 확인 후 다시 승인",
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


def _approved_at(post: Post) -> datetime:
    return post.auto_publish_approved_at() or datetime.max
