"""PhotoGate — 글의 카드 이미지 점검 상태와 발행·자동 발행 차단 사유(#20)."""
from __future__ import annotations

from dataclasses import dataclass

from src.domain.entities.post import Post
from src.domain.ports.ai_photo_port import AiPhotoPort
from src.domain.ports.photo_check_port import PhotoCheckPort
from src.domain.services.photo_check_policy import current_check, photo_blockers, plan_fingerprint
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot


@dataclass(frozen=True)
class PhotoStatus:
    slot_count: int  # 0이면 카드 이미지를 넣지 않는 글(템빨 등)
    check: PhotoCheck | None  # 지금 계획에 맞는 기록만 — 낡았거나 없으면 None
    blockers: tuple[str, ...]
    # 계획이 달라 무효인 기록과 처음부터 없는 기록도 구별해 변경을 감지한다.
    stored: PhotoCheck | None = None
    plan: str = ""
    empty: tuple[PhotoSlot, ...] = ()  # 카드로 만들 내용이 없어 비우는 자리(막지 않는다)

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
        title, markdown = _title_and_body(post)
        return self._photos.plan(post.keyword, title, markdown, post.allows_ai_photos)

    def status_of(
        self, row_index: int, keyword: str, title: str, markdown: str, allows_ai_photos: bool,
    ) -> PhotoStatus:
        slots = self._photos.plan(keyword, title, markdown, allows_ai_photos)
        stored = self._checks.get(row_index) if slots else None
        empty = tuple(slot for slot in slots if slot.empty_reason)
        return PhotoStatus(
            len(slots) - len(empty), current_check(slots, stored),
            tuple(photo_blockers(slots, stored)),
            stored, plan_fingerprint(slots), empty,
        )

    def status(self, post: Post) -> PhotoStatus:
        title, markdown = _title_and_body(post)
        return self.status_of(
            post.row_index, post.keyword, title, markdown, post.allows_ai_photos,
        )

    def blockers(self, post: Post) -> list[str]:
        return list(self.status(post).blockers)


def _title_and_body(post: Post) -> tuple[str, str]:
    if post.content is None:
        return post.keyword, ""
    return post.content.title_or_fallback(post.keyword), post.content.body_markdown or ""
