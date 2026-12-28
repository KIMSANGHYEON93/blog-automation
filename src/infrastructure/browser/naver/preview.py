"""네이버 발행 미리보기 — 에디터에 붙일 HTML을 사진 자리와 함께, 대시보드에서 안전하게 보이게.

발행과 같은 layout_blocks·build_naver_html을 쓰므로 미리보기와 실제 글이 어긋나지 않는다.
시트 본문은 LLM이 쓴 것이라 믿지 않는다 — 허용 태그만 남긴다.
"""
from __future__ import annotations

import base64
from collections.abc import Callable
from html import escape

import bleach  # type: ignore[import-untyped]
from bs4 import BeautifulSoup

from src.domain.value_objects.photo_check import PhotoSlot
from src.infrastructure.browser.naver.card_plan import plan_cards
from src.infrastructure.browser.naver.content import build_naver_html, layout_blocks
from src.infrastructure.browser.tistory_photos import preview_photo_tag

_TAGS = [
    "p", "br", "strong", "b", "em", "i", "u", "s", "code", "pre", "blockquote",
    "h3", "h4", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td", "a", "hr", "div",
]
_ATTRS = {"a": ["href"], "p": ["class"], "div": ["class"]}


def build_preview_html(
    keyword: str, markdown: str, ai_photos: bool = True, *,
    title: str = "", image_fn: Callable[[str], bytes | None] | None = None,
) -> str:
    """발행기와 같은 카드(image_fn)를 그대로 보여준다.

    ai_photos=False(템빨 글 등)면 발행처럼 카드 자리를 그리지 않는다.
    """
    parts = []
    photos: list[str] = []  # 사진·카드 — bleach가 data URI를 지우므로 정리 뒤에 넣는다
    slots = {s.prompt: s for s in plan_cards(keyword, title or keyword, markdown, ai_photos)}
    for kind, value in layout_blocks(markdown, list(slots)):
        if kind == "photo":
            parts.append(f"<p>NAVERPHOTO{len(photos)}</p>")
            photos.append(preview_photo_tag(value)
                          or '<div class="photo">직접 올린 사진(파일 없음)</div>')
        elif kind == "image":
            parts.append(f"<p>NAVERPHOTO{len(photos)}</p>")
            photos.append(_card_tag(slots[value], image_fn))
        else:
            parts.append(build_naver_html(value))
    soup = BeautifulSoup("".join(parts), "html.parser")
    # 대시보드 CSP가 인라인 style을 막으므로 가운데 정렬은 클래스로 옮긴다
    for paragraph in soup.find_all("p", style=True):
        if "center" in paragraph["style"]:
            paragraph["class"] = "c"
        del paragraph["style"]
    html = str(bleach.clean(
        str(soup), tags=_TAGS, attributes=_ATTRS, protocols=["http", "https"], strip=True,
    ))
    for i, tag in enumerate(photos):
        html = html.replace(f"<p>NAVERPHOTO{i}</p>", tag, 1)
    return html


def _card_tag(slot: PhotoSlot, image_fn: Callable[[str], bytes | None] | None) -> str:
    name = escape(slot.heading or "대표 사진", quote=True)
    try:
        data = image_fn(slot.prompt) if image_fn else None
    except OSError:
        return f'<div class="photo">{name} · 사진 파일을 읽지 못함 — 이대로면 발행이 멈춥니다</div>'
    if data:
        encoded = base64.b64encode(data).decode("ascii")
        return f'<img alt="카드 이미지 · {name}" src="data:image/jpeg;base64,{encoded}">'
    if slot.empty_reason:
        return f'<div class="photo">{name} · 카드 없음({escape(slot.empty_reason)})</div>'
    return f'<div class="photo">카드 이미지 · {name}</div>'
