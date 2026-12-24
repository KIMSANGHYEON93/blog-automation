"""자동 발행 중단 상태와 시트에 반영되지 않은 외부 발행 기록."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Callable, Protocol, Union

from src.domain.ports.post_repository import PostRepository
from src.domain.value_objects.post_status import PostStatus


@dataclass(frozen=True)
class PendingPublication:
    row: int
    day: date
    url: str = ""
    before_call: bool = False

    def confirmed_by(self, repo: PostRepository) -> bool:
        """목록 캐시가 아닌 원본 행과 실제 한도 집계를 모두 확인한다."""
        post = next((p for p in repo.find_all() if p.row_index == self.row), None)
        if self.before_call:
            return bool(post and post.status == PostStatus.PENDING and not post.published_url
                        and not post.published_at and not post.entry_id)
        return bool(
            post and post.status == PostStatus.PUBLISHED
            and post.published_at and post.published_at.date() == self.day
            and post.published_url and (not self.url or post.published_url == self.url)
            and (self.day != date.today() or repo.count_published_today() > 0)
        )


class Restore(Enum):
    PREVIOUS = "previous"


Verify = Callable[[PendingPublication], bool]
Finish = Callable[[Union[str, PendingPublication, Restore, None]], None]


class PublishPause(Protocol):
    def reason(self) -> str | None: ...
    def protect(
        self, row: int, manual: Verify | None = None,
    ) -> AbstractContextManager[Finish]: ...
    def snapshot(self) -> tuple[str | None, str | None]: ...
    def reconciled(self, verify: Verify) -> bool: ...
    def resume(self, expected: str | None = None, verify: Verify | None = None) -> bool: ...
