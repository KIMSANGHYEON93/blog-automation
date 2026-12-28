"""네이버 글의 카드 자리 계획(#43) — 준비·발행기·미리보기가 이 함수 하나를 함께 쓴다."""
from __future__ import annotations

from dataclasses import replace

from src.domain.services.content_cards import build_card, build_cover
from src.domain.services.experience_marker import strip_experience_placeholder
from src.domain.value_objects.content_card import CardItem, CardKind, ContentCard
from src.domain.value_objects.photo_check import PhotoSlot
from src.infrastructure.browser.naver.card_renderer import is_invisible, missing_glyphs
from src.infrastructure.browser.naver.content import split_sections

MAX_IMAGES = 5  # 대표 1장 + 앞쪽 소제목 4곳


def plan_cards(keyword: str, title: str, markdown: str, allowed: bool) -> list[PhotoSlot]:
    """앞쪽 구간마다 자리 하나. 카드로 만들 내용이 없으면 empty_reason을 남기고 비운다."""
    if not allowed:
        return []
    slots = []
    for index, (heading, body) in enumerate(
        split_sections(strip_experience_placeholder(markdown))[:MAX_IMAGES],
    ):
        card = build_card(keyword, heading, body) if index else build_cover(keyword, title)
        card = _drawable(card)
        slots.append(PhotoSlot(card.heading, card.key(), card.reason))
    return slots


def _drawable(card: ContentCard) -> ContentCard:
    """글꼴에 없는 글자가 있으면 카드를 만들지 않는다. ❌·🚫처럼 지우면 뜻이 뒤집히는 기호와
    장식 이모지를 가리지 않는다. 보이지 않는 결합 문자만 뺀다."""
    if card.kind is CardKind.NONE:
        return card
    texts = [card.keyword, card.title, card.heading, card.note]
    texts += [part for item in card.items for part in (item.name, item.detail)]
    missing = missing_glyphs("".join(texts))
    if not missing:
        return card
    if not all(is_invisible(ch) for ch in missing):
        return ContentCard(
            CardKind.NONE, card.keyword, card.heading, reason="글꼴에 없는 글자가 있음",
        )

    def clean(text: str) -> str:
        return " ".join("".join(ch for ch in text if ch not in missing).split())

    return replace(
        card, keyword=clean(card.keyword), title=clean(card.title), heading=clean(card.heading),
        note=clean(card.note),
        items=tuple(CardItem(clean(i.name), clean(i.detail), i.number) for i in card.items),
    )
