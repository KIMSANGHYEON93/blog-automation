"""PhotoCheckPort — 글별 AI 사진 점검 기록 저장소(#20). 시트가 아니라 로컬에 둔다."""
from __future__ import annotations

from abc import ABC, abstractmethod

from src.domain.value_objects.photo_check import PhotoCheck


class PhotoCheckPort(ABC):
    @abstractmethod
    def get(self, row_index: int) -> PhotoCheck | None: ...

    @abstractmethod
    def save(self, row_index: int, check: PhotoCheck) -> None: ...
