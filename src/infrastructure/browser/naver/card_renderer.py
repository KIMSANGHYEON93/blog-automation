"""카드 그리기(#43) — ContentCard를 남색·노랑 JPEG로. 외부 요청이 없고 같은 내용이면 같은 파일이다.

먼저 글자 자리를 모두 정한 뒤(layout_card) 높이를 내용에 맞춰 그린다 — 길어도 잘리지 않는다.
글꼴은 저장소의 나눔고딕(SIL OFL 1.1, fonts/OFL.txt).
"""
from __future__ import annotations

import io
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from src.domain.value_objects.content_card import CardItem, CardKind, ContentCard

FONT_DIR = Path(__file__).parent / "fonts"
BOLD = FONT_DIR / "NanumGothic-Bold.ttf"
EXTRA_BOLD = FONT_DIR / "NanumGothic-ExtraBold.ttf"

WIDTH = 1080
EDGE = 40  # 글자는 가장자리에서 이만큼 안쪽에만 둔다
NAVY = "#14213D"
YELLOW = "#FFC857"
PANEL = "#1F3057"  # 남색보다 한 단계 밝은 칸
WHITE = "#FFFFFF"
SOFT = "#DCE4F7"

_MARGIN = 80
_LINE = 1.36
_NOTDEF = "\U0010fffe"  # 어떤 글꼴에도 없는 글자


@lru_cache(maxsize=64)
def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


@dataclass(frozen=True)
class Text:
    x: float
    y: float
    text: str
    font: ImageFont.FreeTypeFont
    fill: str
    anchor: str = "la"

    def box(self) -> tuple[float, float, float, float]:
        left, top, right, bottom = self.font.getbbox(self.text, anchor=self.anchor)
        return self.x + left, self.y + top, self.x + right, self.y + bottom


@dataclass
class Layout:
    height: int = 0
    # (모양, 좌표, 색, 모서리 반지름) — 글자보다 먼저 그린다
    shapes: list[tuple[str, tuple[float, ...], str, int]] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)

    def write(self, x: float, y: float, lines: list[str], font: ImageFont.FreeTypeFont,
              fill: str) -> float:
        for line in lines:
            self.texts.append(Text(x, y, line, font, fill))
            y += round(font.size * _LINE)
        return y


def missing_glyphs(text: str) -> str:
    """글꼴에 없어 네모로 나올 글자."""
    return "".join(ch for ch in dict.fromkeys(text) if not ch.isspace() and not _has_glyph(ch))


def is_decoration(ch: str) -> bool:
    """빼도 문구가 바뀌지 않는 그림 글자(이모지와 그 결합 문자)."""
    return unicodedata.category(ch) in {"So", "Sk", "Mn", "Cf"}


@lru_cache(maxsize=4096)
def _has_glyph(ch: str) -> bool:
    font = _font(BOLD, 24)
    return font.getmask(ch).getbbox() is not None and bytes(font.getmask(ch)) != _notdef()


@lru_cache(maxsize=1)
def _notdef() -> bytes:
    return bytes(_font(BOLD, 24).getmask(_NOTDEF))


def render_card(card: ContentCard, brand: str = "") -> bytes:
    layout = layout_card(card, brand)
    image = Image.new("RGB", (WIDTH, layout.height), NAVY)
    draw = ImageDraw.Draw(image)
    for shape, xy, fill, radius in layout.shapes:
        if shape == "box":
            draw.rounded_rectangle(xy, radius, fill=fill)
        elif shape == "circle":
            draw.ellipse(xy, fill=fill)
        else:
            draw.line(xy, fill=fill, width=radius, joint="curve")
    for text in layout.texts:
        draw.text((text.x, text.y), text.text, font=text.font, fill=text.fill, anchor=text.anchor)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=92, subsampling=0)  # 색 줄임을 끄면 글자 가장자리가 선명하다
    return out.getvalue()


def layout_card(card: ContentCard, brand: str = "") -> Layout:
    if card.kind is CardKind.COVER:
        return _cover(card, brand)
    if card.kind is CardKind.NONE:
        raise ValueError(f"카드로 만들 내용이 없음: {card.reason}")
    return _items(card)


def _cover(card: ContentCard, brand: str) -> Layout:
    layout = Layout()
    inner = WIDTH - _MARGIN * 2
    size = 104
    lines = _wrap(card.title, _font(EXTRA_BOLD, size), inner)
    while size > 64 and (len(lines) > 5 or " ".join(lines) != card.title):
        size -= 4  # 줄이 많거나 낱말이 쪼개지면 글자를 줄여 본다
        lines = _wrap(card.title, _font(EXTRA_BOLD, size), inner)
    title = _font(EXTRA_BOLD, size)
    chip = _font(EXTRA_BOLD, 44)
    chips = _wrap(card.keyword, chip, inner - 80)
    chip_height = 40 + len(chips) * round(chip.size * _LINE) if chips else 0
    block = chip_height + 60 + len(lines) * round(size * _LINE) + 70
    layout.height = max(WIDTH, block + 2 * 150)
    top = (layout.height - block) / 2
    if chips:
        chip_width = max(chip.getlength(line) for line in chips) + 80
        layout.shapes.append(
            ("box", (_MARGIN, top, _MARGIN + chip_width, top + chip_height), YELLOW, 40),
        )
    layout.write(_MARGIN + 40, top + 25, chips, chip, NAVY)
    bottom = layout.write(_MARGIN, top + chip_height + 60, lines, title, WHITE)
    layout.shapes.append(("box", (_MARGIN, bottom + 40, _MARGIN + 140, bottom + 52), YELLOW, 6))
    if brand:
        layout.texts.append(
            Text(_MARGIN, layout.height - 60, brand, _font(BOLD, 36), SOFT, "ls"),
        )
    return layout


def _items(card: ContentCard) -> Layout:
    layout = Layout()
    heading = _font(EXTRA_BOLD, 72)
    y = layout.write(_MARGIN, 76, _wrap(card.heading, heading, WIDTH - _MARGIN * 2), heading, WHITE)
    layout.shapes.append(("box", (_MARGIN, y + 8, _MARGIN + 140, y + 20), YELLOW, 6))
    y += 60
    for item in card.items:
        y = _item(layout, item, y) + 20
    if card.note:
        note = _font(BOLD, 38)
        y = layout.write(_MARGIN, y + 16, _wrap(card.note, note, WIDTH - _MARGIN * 2), note, SOFT)
    layout.height = round(y + 50)
    return layout


def _item(layout: Layout, item: CardItem, top: float) -> float:
    """항목 하나를 칸에 담고 칸의 아래쪽 위치를 돌려준다."""
    left, width = 200, 770
    long = not item.detail and not item.number and len(item.name) > 30
    name = _font(BOLD, 42) if long else _font(EXTRA_BOLD, 46)
    detail = _font(BOLD, 40)
    index = len(layout.shapes)
    y = layout.write(left, top + 34, _wrap(item.name, name, width), name, WHITE)
    if item.detail:
        y = layout.write(left, y + 6, _wrap(item.detail, detail, width), detail, SOFT)
    bottom = max(y + 20, top + 120)
    layout.shapes.insert(index, ("box", (60, top, WIDTH - 60, bottom), PANEL, 26))
    if item.number:
        middle = top + 62
        layout.shapes.append(("circle", (92, middle - 38, 168, middle + 38), YELLOW, 0))
        layout.texts.append(Text(130, middle, item.number, _font(EXTRA_BOLD, 42), NAVY, "mm"))
    else:
        layout.shapes.append(("box", (104, top + 34, 156, top + 86), YELLOW, 12))
        layout.shapes.append(
            ("line", (116, top + 60, 127, top + 72, 145, top + 48), NAVY, 7),
        )
    return bottom


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: float) -> list[str]:
    """낱말 단위로 줄을 나눈다. 한 낱말이 너비보다 길 때만 글자 단위로 쪼갠다."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if font.getlength(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        while font.getlength(word) > width:
            cut = len(word) - 1
            while font.getlength(word[:cut]) > width:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word
    return [*lines, current] if current else lines
