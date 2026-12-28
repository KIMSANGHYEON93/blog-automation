"""AiPhotoPort 구현(#20 → #43) — 원고 내용으로 카드를 그리고, 사람이 올린 사진을 먼저 쓴다.

카드는 저장하지 않는다. 외부 요청 없이 같은 원고면 늘 같은 이미지라, 준비는 그려지는지만
확인하고 발행기와 미리보기가 같은 키로 다시 그린다.
"""
from __future__ import annotations

import logging
from dataclasses import replace

from src.domain.ports.ai_photo_port import AiPhotoPort
from src.domain.ports.photo_check_port import PhotoCheckPort
from src.domain.services.photo_check_policy import RESOLVED_WITHOUT_PHOTO, current_check
from src.domain.value_objects.content_card import CardKind, ContentCard
from src.domain.value_objects.photo_check import PhotoSlot
from src.infrastructure.browser.naver.card_plan import plan_cards
from src.infrastructure.browser.naver.card_renderer import render_card
from src.infrastructure.browser.naver.images import normalize_upload, title_thumbnail
from src.infrastructure.browser.naver.photo_cache import PhotoCache

logger = logging.getLogger(__name__)

CARD_ERROR = "카드 그리기 오류"


def omitted_prompts(
    checks: PhotoCheckPort, row: int, keyword: str, title: str, markdown: str,
) -> frozenset[str]:
    """발행 직전 같은 행과 같은 카드 계획에서 명시적으로 생략한 자리만 제외한다."""
    check = checks.get(row)
    if check is None or check.resolved != RESOLVED_WITHOUT_PHOTO:
        return frozenset()
    if current_check(plan_cards(keyword, title, markdown, True), check) is None:
        return frozenset()
    return frozenset(gap.prompt for gap in check.gaps)


def _slot_id(key: str) -> str:
    return ContentCard.from_key(key).slot_id


class NaverAiPhotos(AiPhotoPort):
    def __init__(
        self, uploads: PhotoCache, brand: str = "",
        failures: list[tuple[str, str]] | None = None,
    ):
        self._uploads = uploads  # 사람이 올린 사진만 — 자리 이름(slot_id)으로 찾는다
        self._brand = brand
        self._failures = failures  # 발행 중 그리지 못한 카드(키, 오류 코드)

    def plan(
        self, keyword: str, title: str, markdown: str, allows_ai_photos: bool,
    ) -> list[PhotoSlot]:
        # 카드가 없는 자리라도 사람이 올린 사진이 있으면 비우는 자리가 아니다
        return [
            replace(slot, empty_reason="")
            if slot.empty_reason and self._uploads.path(_slot_id(slot.prompt)).is_file() else slot
            for slot in plan_cards(keyword, title, markdown, allows_ai_photos)
        ]

    def prepare(self, slot: PhotoSlot) -> str:
        card = ContentCard.from_key(slot.prompt)
        try:
            self._draw(card)
        except Exception as exc:
            logger.warning("카드 이미지 만들기 실패: %s", type(exc).__name__)
            return CARD_ERROR
        return ""

    def accept_upload(self, prompt: str, data: bytes) -> bool:
        jpeg = normalize_upload(data)
        if jpeg is None:
            return False
        self._uploads.store(_slot_id(prompt), jpeg)
        return True

    def image(self, key: str) -> bytes | None:
        """발행기와 미리보기가 붙일 JPEG. 비우는 자리와 그리지 못한 카드는 None.

        올린 사진이나 글꼴 파일을 읽지 못하면 OSError — 발행기가 발행을 멈춘다.
        """
        card = ContentCard.from_key(key)
        try:
            return self._draw(card)
        except OSError:
            raise
        except Exception as exc:
            logger.warning("카드 이미지 그리기 실패: %s", type(exc).__name__)
            if self._failures is not None:
                self._failures.append((key, CARD_ERROR))
            return None

    def _draw(self, card: ContentCard) -> bytes | None:
        uploaded = self._uploads.load(card.slot_id)
        if uploaded == b"":
            raise OSError("빈 사진 파일")
        if uploaded is None:
            return None if card.kind is CardKind.NONE else render_card(card, self._brand)
        if card.kind is CardKind.COVER:
            return title_thumbnail(card.title, uploaded, card.keyword, self._brand)
        return uploaded
