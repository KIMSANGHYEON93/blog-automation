"""AiPhotoPort 구현(#20) — 네이버 발행기와 같은 규칙으로 자리를 정하고 사진을 미리 만든다.

자리(layout_blocks)와 프롬프트(image_prompt, 첫 자리는 대표 썸네일용 cover)를 발행기와 공유해야
미리 만든 사진이 발행 때 그대로 쓰인다 — test_naver_ai_photos.py가 둘을 대조한다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from src.domain.ports.ai_photo_port import AiPhotoPort
from src.domain.value_objects.photo_check import PhotoSlot
from src.infrastructure.browser.naver.adapter import MAX_IMAGES
from src.infrastructure.browser.naver.content import layout_blocks
from src.infrastructure.browser.naver.images import image_prompt, normalize_upload
from src.infrastructure.browser.naver.photo_cache import PhotoCache
from src.infrastructure.image.pollinations_adapter import ImageFetchError

logger = logging.getLogger(__name__)

_HEADING = "## "


def plan_ai_photos(keyword: str, markdown: str, allows_ai_photos: bool) -> list[PhotoSlot]:
    """발행 때 AI 사진이 들어갈 자리. heading은 그 자리 위 소제목(대표·도입부는 빈 문자열)."""
    slots: list[PhotoSlot] = []
    heading = ""
    for kind, value in layout_blocks(markdown, MAX_IMAGES if allows_ai_photos else 0):
        if kind == "text" and value.startswith(_HEADING):
            heading = value[len(_HEADING):]
        elif kind == "image":
            # 발행기: 첫 사진만 대표 썸네일(cover) — 제목을 얹는 꽉 찬 장면
            slots.append(PhotoSlot(heading, image_prompt(keyword, value, cover=not slots)))
    return slots


class NaverAiPhotos(AiPhotoPort):
    def __init__(self, fetch: Callable[[str], bytes], cache: PhotoCache):
        self._fetch = fetch  # 실패는 ImageFetchError(오류 코드)
        self._cache = cache

    def plan(self, keyword: str, markdown: str, allows_ai_photos: bool) -> list[PhotoSlot]:
        return plan_ai_photos(keyword, markdown, allows_ai_photos)

    def prepare(self, slot: PhotoSlot) -> str:
        if self._cache.load(slot.prompt) is not None:
            return ""
        try:
            data = self._fetch(slot.prompt)
        except ImageFetchError as e:
            logger.warning(f"AI 사진 미리 만들기 실패({e.code}) [{slot.heading or '대표'}]: {e}")
            return e.code
        self._cache.store(slot.prompt, data)
        return ""

    def accept_upload(self, prompt: str, data: bytes) -> bool:
        jpeg = normalize_upload(data)
        if jpeg is None:
            return False
        self._cache.store(prompt, jpeg)  # 발행은 이 프롬프트 자리에서 보관한 사진을 먼저 쓴다
        return True
