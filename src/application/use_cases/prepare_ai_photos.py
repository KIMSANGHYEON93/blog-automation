"""PrepareAiPhotosUseCase — 발행 전에 네이버 글의 카드 이미지를 미리 만든다(#20, #28 자동 발행).

자리마다 카드가 그려지는지 확인하고, 실패한 자리(소제목·카드 키·오류 코드)를
로컬 기록에 남긴 뒤 텔레그램으로 한 번 알린다. 시트에는 쓰지 않는다.
빠진 자리가 남은 글은 PhotoGate가 자동 발행·수동 발행을 막는다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime

from src.application.services.photo_gate import PhotoGate, PhotoStatus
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
from src.domain.value_objects.post_status import PostStatus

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

    def execute(
        self, row_index: int, alert: bool = True,
        progress: Callable[[int, int], None] | None = None,
        *, expected: PhotoStatus | None = None,
    ) -> ManualPublishResult:
        """alert=False: 빠짐 알림은 부른 쪽(11:00 자동 발행)이 보낸다 — 2통 방지(#28)."""
        original = expected.stored if expected is not None else self._checks.get(row_index)
        changed = ManualPublishResult.rejected(
            row_index, "준비 중 사진 점검 내용이 바뀌어 작업을 멈췄습니다. 최신 결정을 유지합니다.",
        )

        post = self._find(row_index)
        if post is None:
            return ManualPublishResult.rejected(row_index, f"{row_index}행 게시물을 찾을 수 없음")
        slots = self._gate.slots(post)
        plan = plan_fingerprint(slots)
        if expected is not None and expected.plan != plan:
            return changed
        if self._checks.get(row_index) != original:
            return changed
        if not slots:
            return ManualPublishResult(
                ManualPublishOutcome.PREPARED, row_index,
                "이 글은 카드 이미지를 넣지 않습니다(템빨 유형) — 만들 사진이 없습니다",
            )

        def guard() -> AbstractContextManager[bool]:
            return self._checks.guard(row_index, original)

        empty = [slot for slot in slots if slot.empty_reason]
        cards = len(slots) - len(empty)
        gaps = []
        for number, slot in enumerate(slots, 1):
            if progress is not None:
                progress(number, len(slots))
            code = self._photos.prepare(slot)
            if self._checks.get(row_index) != original:
                return changed
            if code:
                gaps.append(PhotoGap(slot.heading, slot.prompt, code))
        latest = self._find(row_index)
        if latest is None or plan_fingerprint(self._gate.slots(latest)) != plan:
            return changed
        with guard() as unchanged:
            if not unchanged:
                return changed
            saved = self._save(row_index, PhotoCheck(
                plan, tuple(gaps), self._now(), attempts=self._attempts(original, plan, gaps),
            ))
        if not gaps and not saved:
            return ManualPublishResult.failed(
                row_index,
                f"카드 이미지 {cards}장은 확인했지만 점검 기록을 저장하지 못했습니다 — "
                "잠시 뒤 다시 시도하세요",
            )
        if not gaps:
            logger.info(f"카드 이미지 준비 완료: row={row_index} {cards}장, 비운 자리 {len(empty)}")
            return ManualPublishResult(
                ManualPublishOutcome.PREPARED, row_index,
                f"카드 이미지 {cards}장을 준비했습니다 — "
                f"글 화면에서 발행 또는 수정 발행을 진행하세요.{_empty_text(empty)}",
            )
        if alert:
            self._alert(post, gaps)
        codes = ", ".join(dict.fromkeys(gap.error_code for gap in gaps))
        return ManualPublishResult.failed(
            row_index,
            f"카드 이미지 {cards - len(gaps)}/{cards}장 준비, "
            f"{len(gaps)}장 빠짐(오류 {codes})"
            " — 글 화면에서 '다시 시도' 후에도 비어 있으면 "
            "사진을 올리거나 '사진 없이 진행'을 누르세요",
        )

    def resolve(self, row_index: int, how: str) -> bool:
        """'사진 올리기'·'사진 없이 진행' — 빠진 자리를 받아들였다. 풀 것이 없었으면 False."""
        check = self._checks.get(row_index)
        if check is None or not check.open_gaps:
            return False
        with self._checks.guard(row_index, check) as unchanged:
            if not unchanged:
                return False
            self._checks.save(row_index, check.resolve(how))
        logger.info(f"카드 이미지 빠짐 해제: row={row_index} ({how})")
        return True

    def fill_gap(self, row_index: int, number: int, data: bytes, gap_id: str) -> GapFillResult:
        """빈 자리(1부터, 화면의 남은 빈 자리 순서)에 사람이 만든 사진을 넣는다.

        사진은 그 자리 이름으로 보관해 발행 때 카드 이미지 대신 그 소제목 아래에 붙는다.
        본문은 바꾸지 않는다 — 재검증(검수 승인)이 다시 걸리지 않게.
        """
        previous = self._checks.get(row_index)
        post = self._find(row_index)
        current = current_check(self._gate.slots(post), previous) \
            if post is not None else None
        gaps = current.open_gaps if current is not None else ()
        if current is None or not 1 <= number <= len(gaps):
            return GapFillResult(False, "사진을 넣을 빈 자리가 없습니다 — 화면을 새로 고쳐 주세요")
        if gap_id != current.gap_id(number):
            return GapFillResult(False, "사진 자리가 변경됐습니다. 화면을 새로 고쳐 주세요")
        gap = gaps[number - 1]
        with self._checks.guard(row_index, current) as unchanged:
            if not unchanged:
                return GapFillResult(False, "사진 자리가 변경됐습니다. 화면을 새로 고쳐 주세요")
            if not self._photos.accept_upload(gap.prompt, data):
                return GapFillResult(False, "사진 파일(JPEG·PNG)만 올릴 수 있습니다",
                                     len(gaps))
            filled = current.fill(gap.prompt)
            if not self._save(row_index, filled):
                return GapFillResult(False, "사진은 저장했지만 점검 기록을 저장하지 못했습니다 — "
                                     "다시 올려 주세요", len(gaps))
        where = gap.heading or "대표 사진"
        logger.info(f"빈 자리 사진 올림: row={row_index} [{where}] 남은 {len(filled.open_gaps)}")
        return GapFillResult(True, f"'{where}' 자리에 사진을 넣었습니다", len(filled.open_gaps))

    def record_publish_failures(
        self, row_index: int, failures: Sequence[tuple[str, str]], *, attempt: Post | None = None,
    ) -> None:
        """발행 중 만들지 못한 사진(프롬프트, 오류 코드). 받아들이지 않은 것만 기록·알린다."""
        if not failures:
            return
        previous = self._checks.get(row_index)
        try:
            post = self._find(row_index) or attempt
        except Exception:
            logger.warning("사진 누락 기록용 시트 조회 실패: row=%s", row_index)
            post = attempt
        if post is None:
            logger.warning(f"발행 사진 실패 기록 대상 글 없음: row={row_index}")
            return
        slots = self._gate.slots(post)
        new = unexpected_gaps(previous, slots, [_gap(slots, *f) for f in failures])
        if not new:
            return
        kept = current_check(slots, previous)
        known = list(kept.open_gaps) if kept else []
        merged = known + [gap for gap in new if gap.prompt not in {k.prompt for k in known}]
        updated = PhotoCheck(plan_fingerprint(slots), tuple(merged), self._now())
        try:
            with self._checks.guard(row_index, previous) as unchanged:
                if not unchanged:
                    # 재준비된 보관본은 이미 발행한 본문의 누락을 해결하지 못한다.
                    new = unexpected_gaps(self._checks.get(row_index), slots, new)
                elif not (kept and kept.resolved):
                    self._save(row_index, updated)
        except OSError:
            logger.warning("사진 점검 잠금 또는 기록 실패: row=%s", row_index)
        if new:
            self._alert(post, new, attempt=attempt or post)

    @staticmethod
    def _attempts(previous: PhotoCheck | None, plan: str, gaps: Sequence[PhotoGap]) -> int:
        """잠금 안에서 일치가 확인된 준비 전 기록을 기준으로 계산한다."""
        if not gaps:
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

    def _alert(self, post: Post, gaps: Sequence[PhotoGap], *, attempt: Post | None = None) -> None:
        title = post.content.title_or_fallback(post.keyword) if post.content else post.keyword
        if attempt is not None:
            if attempt.status == PostStatus.PUBLISHED:
                action = "공개 글을 확인하고 사진을 준비한 뒤 수정 발행하세요."
            elif attempt.is_publish_unconfirmed() or attempt.status == PostStatus.PUBLISHING:
                action = "발행 여부를 먼저 확인하세요. 확인 전에는 다시 발행하지 마세요."
            else:
                action = "블로그에서 발행 여부를 확인한 뒤 글이 없을 때만 다시 시도하세요."
            codes = ", ".join(dict.fromkeys(gap.error_code for gap in gaps))
            text = (
                f"[네이버 사진] {post.row_index}행 '{title}' 발행 중 "
                f"카드 이미지 {len(gaps)}장 빠짐 (오류 {codes}). {action}"
            )
        else:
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


def _empty_text(empty: Sequence[PhotoSlot]) -> str:
    if not empty:
        return ""
    places = ", ".join(f"{slot.heading}({slot.empty_reason})" for slot in empty)
    return f" 카드 없이 비우는 자리: {places}"


def _gap(slots: Sequence[PhotoSlot], prompt: str, code: str) -> PhotoGap:
    heading = next((slot.heading for slot in slots if slot.prompt == prompt), "")
    return PhotoGap(heading, prompt, code)
