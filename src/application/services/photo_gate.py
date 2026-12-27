"""PhotoGate — 글의 AI 사진 점검 상태와 발행·자동 발행 차단 사유(#20)."""
from __future__ import annotations

from dataclasses import dataclass

from src.domain.entities.post import Post
from src.domain.ports.ai_photo_port import AiPhotoPort
from src.domain.ports.photo_check_port import PhotoCheckPort
from src.domain.services.photo_check_policy import current_check, photo_blockers, plan_fingerprint
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot


@dataclass(frozen=True)
class PhotoStatus:
    slot_count: int  # 0이면 AI 사진을 넣지 않는 글(템빨 등)
    check: PhotoCheck | None  # 지금 계획에 맞는 기록만 — 낡았거나 없으면 None
    blockers: tuple[str, ...]
    # 계획이 달라 무효인 기록과 처음부터 없는 기록도 구별해 변경을 감지한다.
    stored: PhotoCheck | None = None
    plan: str = ""

    @property
    def prepared(self) -> bool:
        return self.check is not None

    @property
    def open_gaps(self) -> tuple[PhotoGap, ...]:
        return self.check.open_gaps if self.check else ()


class PhotoGate:
    def __init__(self, photos: AiPhotoPort, checks: PhotoCheckPort):
        self._photos = photos
        self._checks = checks

    def slots(self, post: Post) -> list[PhotoSlot]:
        markdown = post.content.body_markdown if post.content else ""
        return self._photos.plan(post.keyword, markdown or "", post.allows_ai_photos)

    def status_of(
        self, row_index: int, keyword: str, markdown: str, allows_ai_photos: bool,
    ) -> PhotoStatus:
        slots = self._photos.plan(keyword, markdown, allows_ai_photos)
        stored = self._checks.get(row_index) if slots else None
        return PhotoStatus(
            len(slots), current_check(slots, stored), tuple(photo_blockers(slots, stored)),
            stored, plan_fingerprint(slots),
        )

    def status(self, post: Post) -> PhotoStatus:
        markdown = post.content.body_markdown if post.content else ""
        return self.status_of(post.row_index, post.keyword, markdown or "", post.allows_ai_photos)

    def blockers(self, post: Post) -> list[str]:
        return list(self.status(post).blockers)
