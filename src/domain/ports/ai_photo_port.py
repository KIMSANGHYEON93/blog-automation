"""AiPhotoPort — 글의 카드 이미지 자리 계획과 미리 만들기(#20)."""
from __future__ import annotations

from abc import ABC, abstractmethod

from src.domain.value_objects.photo_check import PhotoSlot


class AiPhotoPort(ABC):
    @abstractmethod
    def plan(
        self, keyword: str, title: str, markdown: str, allows_ai_photos: bool,
    ) -> list[PhotoSlot]:
        """발행 때 카드 이미지가 들어갈 자리. 발행기와 같은 규칙(자리 수·카드 키)을 쓴다."""

    @abstractmethod
    def prepare(self, slot: PhotoSlot) -> str:
        """자리 하나를 발행 때 그릴 수 있는지 확인한다. 되면(비우는 자리 포함) 빈 문자열,
        안 되면 짧은 오류 코드."""

    @abstractmethod
    def accept_upload(self, prompt: str, data: bytes) -> bool:
        """사람이 그 자리(prompt)에 올린 사진을 발행 때 쓰게 저장한다. 이미지가 아니면 False."""
