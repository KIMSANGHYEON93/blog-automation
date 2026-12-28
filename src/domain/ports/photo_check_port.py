"""PhotoCheckPort — 글별 카드 이미지 점검 기록 저장소(#20). 시트가 아니라 로컬에 둔다."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager

from src.domain.value_objects.photo_check import PhotoCheck


class PhotoCheckPort(ABC):
    @abstractmethod
    def get(self, row_index: int) -> PhotoCheck | None: ...

    @abstractmethod
    def save(self, row_index: int, check: PhotoCheck) -> None: ...

    @contextmanager
    def guard(self, row_index: int, expected: PhotoCheck | None) -> Iterator[bool]:
        """같은 행의 변경 여부를 확인하고 짧은 로컬 저장까지 보호한다."""
        yield self.get(row_index) == expected
