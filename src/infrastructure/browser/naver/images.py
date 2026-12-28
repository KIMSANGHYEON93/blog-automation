"""사람이 올린 네이버 사진 — EXIF를 빼고, 대표 자리면 제목을 얹는다. 카드는 card_renderer가 그린다.

네이버 에디터는 이미지 URL을 버리고 파일 붙여넣기만 받으므로 URL이 아니라 바이트가 필요하다.
"""
from __future__ import annotations

import io
import logging
import uuid
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.infrastructure.browser.naver.card_renderer import EXTRA_BOLD, NAVY, SOFT, YELLOW

logger = logging.getLogger(__name__)

# 올린 사진 픽셀 상한(폰 사진 약 1,200만 화소의 3배) — 넘으면 디코딩하지 않는다(압축 폭탄)
MAX_PHOTO_PIXELS = 40_000_000
# 외부에서 받은 사진은 이 형식 파서로만 연다 — Pillow 취약점 대부분이 TIFF·PSD·EPS·PDF·GIF 등
# 다른 형식 파서에 있다(pip-audit 2026-10-29)
UPLOAD_FORMATS = ("JPEG", "PNG")


def wrap_title(title: str, fits: Callable[[str], bool], max_lines: int = 3) -> list[str] | None:
    """제목을 너비에 맞춰 줄로 나눈다. 콜론 뒤에서 먼저 끊는다. max_lines를 넘으면 None."""
    head, colon, tail = title.partition(":")
    parts = [head + colon, tail] if colon else [title]
    lines: list[str] = []
    for part in parts:
        current = ""
        for word in part.split():
            candidate = f"{current} {word}".strip()
            if fits(candidate) or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    if len(lines) > max_lines or not all(fits(line) for line in lines):
        return None
    return lines


def title_thumbnail(
    title: str, background: bytes, keyword: str = "", brand: str = "",
    font_path: str = str(EXTRA_BOLD),
) -> bytes:
    """대표 썸네일: 왼쪽 짙은 판에 키워드 칩과 제목, 오른쪽에 생성 그림을 선명하게.

    처음엔 그림 전체를 어둡게 깔고 가운데에 제목을 얹었는데, 파스텔 그림이 탁해지고 밋밋했다
    (2026-09-28 실제 제목 3개로 확인). 글꼴이 없으면 배경을 그대로 쓴다.
    """
    # 글꼴이 없어도 손상된 보관본이 편집기로 넘어가지 않게 먼저 디코딩한다.
    art = Image.open(io.BytesIO(background)).convert("RGBA")
    try:
        ImageFont.truetype(font_path, 10)
    except OSError:
        logger.warning(f"썸네일 글꼴 없음({font_path}) — 제목 없이 사진만 씀")
        return background
    width, height = art.size
    canvas = Image.new("RGBA", (width, height), NAVY)  # 카드와 같은 남색 판

    # 오른쪽 그림: 왼쪽 가장자리를 투명하게 번지게 해 판과 이어 붙인다
    # 생성 그림은 주제가 가운데 있다 — 오른쪽 절반이 아니라 가운데를 잘라 온다
    art_left = int(width * 0.46)
    crop_width = width - art_left
    crop_left = (width - crop_width) // 2
    right = art.crop((crop_left, 0, crop_left + crop_width, height))
    fade = int(crop_width * 0.28)
    mask = Image.new("L", right.size, 255)
    mask_draw = ImageDraw.Draw(mask)
    for x in range(fade):
        # 완만하게 시작하는 곡선 — 직선이면 가운데에 탁한 회색 띠가 생긴다
        mask_draw.line([(x, 0), (x, height)], fill=int(255 * (x / max(1, fade)) ** 2))
    canvas.paste(right, (art_left, 0), mask)

    draw = ImageDraw.Draw(canvas)
    margin = width * 0.065
    max_width = width * 0.56
    size = max(1, int(width * 0.058))
    min_size = max(1, int(width * 0.038))

    def fits(text: str) -> bool:
        return draw.textlength(text, font=font) <= max_width

    while True:
        font = ImageFont.truetype(font_path, size)
        lines = wrap_title(title, fits, max_lines=4)
        if lines or size <= min_size:
            break
        size -= 2
    if not lines:
        # 가장 작은 글씨로도 네 줄을 넘으면 네 번째 줄에서 자른다
        lines = (wrap_title(title, fits, max_lines=99) or [title])[:4]
        lines[-1] = lines[-1].rstrip() + "…"

    line_height = size * 1.28
    chip_font = ImageFont.truetype(font_path, max(1, int(size * 0.46)))
    chip_height = chip_font.size * 1.9 if keyword else 0
    block = chip_height + (size * 0.6 if keyword else 0) + line_height * len(lines)
    y = (height - block) / 2
    if keyword:
        pad = chip_font.size * 0.9
        chip_width = draw.textlength(keyword, font=chip_font) + pad * 2
        draw.rounded_rectangle(
            [margin, y, margin + chip_width, y + chip_height],
            radius=chip_height / 2, fill=YELLOW,
        )
        draw.text((margin + pad, y + chip_height / 2), keyword, font=chip_font,
                  fill=NAVY, anchor="lm")
        y += chip_height + size * 0.6
    for line in lines:
        draw.text((margin, y), line, font=font, fill=(255, 255, 255, 255))
        y += line_height
    if brand:
        small = ImageFont.truetype(font_path, max(1, int(width * 0.02)))
        draw.text((margin, height - margin * 0.8), brand, font=small,
                  fill=SOFT, anchor="ls")

    out = io.BytesIO()
    canvas.convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def save_photo(data: bytes, directory: str | Path) -> str | None:
    """대시보드에서 올린 사진을 저장하고 파일 이름을 돌려준다. 이미지가 아니면 None.

    폰 사진은 EXIF에 위치(GPS)가 있을 수 있어 빼고 저장한다. 회전 정보도 함께 사라지므로
    먼저 픽셀에 반영한다(안 하면 아이폰 사진이 옆으로 누운 채 올라간다).
    """
    jpeg = normalize_upload(data)
    if jpeg is None:
        return None
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.jpg"  # 서버가 정한 이름 — 사용자 입력은 경로에 쓰지 않는다
    (folder / name).write_bytes(jpeg)
    return name


def normalize_upload(data: bytes) -> bytes | None:
    """사람이 올린 사진(JPEG·PNG)을 EXIF 없는 바로 선 JPEG로. 이미지가 아니거나 너무 크면 None.

    폰 사진은 EXIF에 위치(GPS)가 있을 수 있어 뺀다. 회전 정보도 함께 사라지므로 먼저 픽셀에
    반영한다(안 하면 아이폰 사진이 옆으로 누운 채 올라간다).
    """
    try:
        image = Image.open(io.BytesIO(data), formats=UPLOAD_FORMATS)
        if image.width * image.height > MAX_PHOTO_PIXELS:
            return None
        upright = ImageOps.exif_transpose(image).convert("RGB")
    except Exception:
        return None
    out = io.BytesIO()
    upright.save(out, "JPEG", quality=90)
    return out.getvalue()
