"""PrepareAiPhotosUseCase — 발행 전에 네이버 글의 AI 사진을 미리 만든다(#20, #28 자동 발행).

자리마다 사진을 만들어 발행 때 쓰게 저장하고, 실패한 자리(소제목·프롬프트·오류 코드)를
로컬 기록에 남긴 뒤 텔레그램으로 한 번 알린다. 시트에는 쓰지 않는다.
빠진 자리가 남은 글은 PhotoGate가 자동 발행·수동 발행을 막는다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    ManualPublishResult,
)
from src.domain.entities.post import Post
from src.domain.ports.ai_photo_port import AiPhotoPort
from src.domain.ports.notification_port import NotificationPort
from src.domain.ports.photo_check_port import PhotoCheckPort
from src.domain.ports.post_repository import PostRepository
from src.domain.services.photo_check_policy import (
    current_check,
    gap_alert,
    plan_fingerprint,
    unexpected_gaps,
)
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GapFillResult:
    """빈 자리 사진 올리기 결과. remaining은 남은 빈 자리 수."""

    ok: bool
    message: str
    remaining: int = 0


class PrepareAiPhotosUseCase:
    def __init__(
        self,
        repo: PostRepository,
        gate: PhotoGate,
        photos: AiPhotoPort,
        checks: PhotoCheckPort,
        notifier: NotificationPort,
        dashboard_url: str = "",
        clock: Callable[[], datetime] = datetime.now,
    ):
        self._repo = repo
        self._gate = gate
        self._photos = photos
        self._checks = checks
        self._notifier = notifier
        self._dashboard_url = dashboard_url
        self._clock = clock

    def execute(self, row_index: int, alert: bool = True) -> ManualPublishResult:
        """alert=False: 빠짐 알림은 부른 쪽(11:00 자동 발행)이 보낸다 — 2통 방지(#28)."""
        post = self._find(row_index)
        if post is None:
            return ManualPublishResult.rejected(row_index, f"{row_index}행 게시물을 찾을 수 없음")
        slots = self._gate.slots(post)
        if not slots:
            return ManualPublishResult(
                ManualPublishOutcome.PREPARED, row_index,
                "이 글은 AI 사진을 넣지 않습니다(템빨 유형) — 만들 사진이 없습니다",
            )
        gaps = []
        for slot in slots:
            code = self._photos.prepare(slot)
            if code:
                gaps.append(PhotoGap(slot.heading, slot.prompt, code))
        plan = plan_fingerprint(slots)
        saved = self._save(row_index, PhotoCheck(
            plan, tuple(gaps), self._now(), attempts=self._attempts(row_index, plan, gaps),
        ))
        if not gaps and not saved:
            return ManualPublishResult.failed(
                row_index,
                f"AI 사진 {len(slots)}장은 만들었지만 점검 기록을 저장하지 못했습니다 — "
                "잠시 뒤 다시 시도하세요(만든 사진은 보관돼 있어 다시 받지 않습니다)",
            )
        if not gaps:
            logger.info(f"AI 사진 미리 만들기 완료: row={row_index} {len(slots)}장")
            return ManualPublishResult(
                ManualPublishOutcome.PREPARED, row_index,
                f"AI 사진 {len(slots)}장을 미리 만들었습니다 — "
                "이제 발행할 수 있습니다(11:00 자동 발행 대상)",
            )
        if alert:
            self._alert(post, gaps)
        codes = ", ".join(dict.fromkeys(gap.error_code for gap in gaps))
        return ManualPublishResult.failed(
            row_index,
            f"AI 사진 {len(slots) - len(gaps)}/{len(slots)}장 준비, "
            f"{len(gaps)}장 빠짐(오류 {codes})"
            " — 글 화면에서 프롬프트를 복사해 사진을 올리거나 '사진 없이 진행'을 누르세요",
        )

    def resolve(self, row_index: int, how: str) -> bool:
        """'사진 올리기'·'사진 없이 진행' — 빠진 자리를 받아들였다. 풀 것이 없었으면 False."""
        check = self._checks.get(row_index)
        if check is None or not check.open_gaps:
            return False
        self._checks.save(row_index, check.resolve(how))
        logger.info(f"AI 사진 빠짐 해제: row={row_index} ({how})")
        return True

    def fill_gap(self, row_index: int, number: int, data: bytes) -> GapFillResult:
        """빈 자리(1부터, 화면의 남은 빈 자리 순서)에 사람이 만든 사진을 넣는다.

        사진은 그 자리 프롬프트로 보관해 발행 때 AI 사진 대신 그 소제목 아래에 붙는다.
        본문은 바꾸지 않는다 — 재검증(검수 승인)이 다시 걸리지 않게.
        """
        post = self._find(row_index)
        current = current_check(self._gate.slots(post), self._checks.get(row_index)) \
            if post is not None else None
        gaps = current.open_gaps if current is not None else ()
        if not 1 <= number <= len(gaps):
            return GapFillResult(False, "사진을 넣을 빈 자리가 없습니다 — 화면을 새로 고쳐 주세요")
        gap = gaps[number - 1]
        if not self._photos.accept_upload(gap.prompt, data):
            return GapFillResult(False, "사진 파일(JPEG·PNG)만 올릴 수 있습니다",
                                 len(gaps))
        filled = current.fill(gap.prompt)  # type: ignore[union-attr]
        if not self._save(row_index, filled):
            return GapFillResult(False, "사진은 저장했지만 점검 기록을 저장하지 못했습니다 — "
                                 "다시 올려 주세요", len(gaps))
        where = gap.heading or "대표 사진"
        logger.info(f"빈 자리 사진 올림: row={row_index} [{where}] 남은 {len(filled.open_gaps)}")
        return GapFillResult(True, f"'{where}' 자리에 사진을 넣었습니다", len(filled.open_gaps))

    def record_publish_failures(
        self, row_index: int, failures: Sequence[tuple[str, str]],
    ) -> None:
        """발행 중 만들지 못한 사진(프롬프트, 오류 코드). 받아들이지 않은 것만 기록·알린다."""
        if not failures:
            return
        post = self._find(row_index)
        if post is None:
            logger.warning(f"발행 사진 실패 기록 대상 글 없음: row={row_index}")
            return
        slots = self._gate.slots(post)
        previous = self._checks.get(row_index)
        new = unexpected_gaps(previous, slots, [_gap(slots, *f) for f in failures])
        if not new:
            return
        kept = current_check(slots, previous)
        known = list(kept.open_gaps) if kept else []
        merged = known + [gap for gap in new if gap.prompt not in {k.prompt for k in known}]
        self._save(row_index, PhotoCheck(plan_fingerprint(slots), tuple(merged), self._now()))
        self._alert(post, new)  # 기록을 못 남겨도 알림은 보낸다(qa ③)

    def _attempts(self, row_index: int, plan: str, gaps: Sequence[PhotoGap]) -> int:
        """같은 계획으로 또 빠지면 시도 횟수를 늘린다. 다 되거나 계획이 바뀌면 1(#28 N4)."""
        if not gaps:
            return 1
        try:
            previous = self._checks.get(row_index)
        except Exception:
            logger.exception(f"사진 점검 기록 읽기 실패: row={row_index}")
            return 1
        if previous is None or previous.plan_fingerprint != plan or not previous.open_gaps:
            return 1
        return previous.attempts + 1

    def _save(self, row_index: int, check: PhotoCheck) -> bool:
        """기록 저장 실패는 알림·작업 결과를 막지 않는다 — 오류 로그만 남기고 False."""
        try:
            self._checks.save(row_index, check)
        except Exception:
            logger.exception(f"사진 점검 기록 저장 실패: row={row_index}")
            return False
        return True

    def _alert(self, post: Post, gaps: Sequence[PhotoGap]) -> None:
        title = post.content.title_or_fallback(post.keyword) if post.content else post.keyword
        text = gap_alert(post.row_index, title, gaps)
        if self._dashboard_url:
            text += f"\n{self._dashboard_url}"
        logger.warning(text)
        try:
            self._notifier.send(text, "WARNING")
        except Exception:  # 알림 실패가 기록·작업 결과를 막지 않게
            logger.exception("사진 실패 알림 전송 실패")

    def _find(self, row_index: int) -> Post | None:
        return next((p for p in self._repo.find_all() if p.row_index == row_index), None)

    def _now(self) -> str:
        return self._clock().isoformat(timespec="seconds")


def _gap(slots: Sequence[PhotoSlot], prompt: str, code: str) -> PhotoGap:
    heading = next((slot.heading for slot in slots if slot.prompt == prompt), "")
    return PhotoGap(heading, prompt, code)
