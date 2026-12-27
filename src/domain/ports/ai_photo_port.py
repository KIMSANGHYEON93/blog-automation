"""AiPhotoPort — 글의 AI 사진 자리 계획과 미리 만들기(#20)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import AbstractContextManager

from src.domain.value_objects.photo_check import PhotoSlot

SaveGuard = Callable[[], AbstractContextManager[bool]]


class AiPhotoPort(ABC):
    @abstractmethod
    def plan(self, keyword: str, markdown: str, allows_ai_photos: bool) -> list[PhotoSlot]:
        """발행 때 AI 사진이 들어갈 자리. 발행기와 같은 규칙(자리 수·프롬프트)을 쓴다."""

    @abstractmethod
    def prepare(self, slot: PhotoSlot, guard: SaveGuard | None = None) -> str:
        """자리 하나의 사진을 만들어 발행 때 쓰게 저장한다. 성공(이미 있음 포함)이면 빈 문자열,
        실패면 오류 코드('402', '연결 실패' 등)."""

    @abstractmethod
    def accept_upload(self, prompt: str, data: bytes) -> bool:
        """사람이 그 자리(prompt)에 올린 사진을 발행 때 쓰게 저장한다. 이미지가 아니면 False."""
