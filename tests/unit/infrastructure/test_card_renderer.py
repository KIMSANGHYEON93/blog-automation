"""카드 그리기(#43) — 넘침·겹침 없음, 높이 자동 조절, 남색·노랑, 같은 내용이면 같은 파일."""
import io

import pytest
from PIL import Image

from src.domain.value_objects.content_card import CardItem, CardKind, ContentCard
from src.infrastructure.browser.naver import card_renderer as cr

SENTENCE = "앱스토어 결제는 수수료가 더 많이 발생할 수 있으니 반드시 웹 브라우저에서 결제하세요."


def _card(count=3, name="운영체제 및 시스템 사양", detail="", kind=CardKind.LIST, **kw):
    items = tuple(CardItem(name, detail, str(i + 1) if kind is CardKind.STEPS else "")
                  for i in range(count))
    return ContentCard(kind, "커서 AI", "시작하기 전에 확인할 것", items=items, **kw)


CARDS = [
    ContentCard(CardKind.COVER, "커서 AI", title="커서 AI 설치부터 프로젝트 생성까지"),
    ContentCard(CardKind.COVER, "아주 긴 키워드 " * 6, title="아주 긴 제목이에요 " * 12),
    ContentCard(CardKind.COVER, "k", title="띄어쓰기없는제목" * 12),
    _card(2), _card(8, name=SENTENCE * 2, detail=SENTENCE * 2, note="※ " + SENTENCE),
    _card(3, name="https://example.com/" + "a" * 90),
    _card(8, kind=CardKind.STEPS, name="에이전트 모드로 여러 파일 동시에 생성 및 수정하기"),
]


@pytest.mark.parametrize("card", CARDS)
def test_글자가_캔버스를_넘거나_서로_겹치지_않는다(card):
    layout = cr.layout_card(card, brand="상피디아")
    boxes = [text.box() for text in layout.texts]
    for left, top, right, bottom in boxes:
        assert left >= cr.EDGE and top >= cr.EDGE
        assert right <= cr.WIDTH - cr.EDGE and bottom <= layout.height - cr.EDGE
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]


@pytest.mark.parametrize("card", CARDS)
def test_카드_문구가_하나도_빠지지_않는다(card):
    drawn = "".join(t.text for t in cr.layout_card(card).texts).replace(" ", "")
    wanted = [card.title or card.heading, card.note]
    wanted += [part for item in card.items for part in (item.name, item.detail, item.number)]
    for part in wanted:
        assert part.replace(" ", "") in drawn


@pytest.mark.parametrize("card", CARDS)
def test_휴대전화_너비에서_읽히는_크기(card):
    assert min(t.font.size for t in cr.layout_card(card).texts) * 360 / cr.WIDTH >= 12


def test_내용이_길면_높이가_늘어난다():
    assert cr.layout_card(_card(6)).height > cr.layout_card(_card(2)).height


@pytest.mark.parametrize("card", [CARDS[0], CARDS[3], CARDS[6]])
def test_남색_배경의_JPEG이고_같은_내용이면_같은_파일이다(card):
    data = cr.render_card(card)
    image = Image.open(io.BytesIO(data))
    assert image.format == "JPEG" and image.width == cr.WIDTH
    assert all(abs(a - b) <= 3 for a, b in zip(image.getpixel((4, 4)), (0x14, 0x21, 0x3D)))
    assert not image.getexif()
    assert cr.render_card(card) == data


def _contrast(a, b):
    def lum(color):
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    high, low = sorted((lum(a), lum(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_글자_대비는_7대_1_이상():
    for fg, bg in ((cr.WHITE, cr.NAVY), (cr.WHITE, cr.PANEL), (cr.SOFT, cr.PANEL),
                   (cr.SOFT, cr.NAVY), (cr.NAVY, cr.YELLOW)):
        assert _contrast(fg, bg) >= 7


def test_글꼴에_없는_글자를_찾는다():
    assert cr.missing_glyphs("한글 ABC 123 ※ → ·") == ""
    assert cr.missing_glyphs("좋아요 😀") == "😀"


def test_내용이_없는_카드는_그리지_않는다():
    with pytest.raises(ValueError):
        cr.render_card(ContentCard(CardKind.NONE, "k", "정리", reason="줄글"))


def test_글꼴과_라이선스가_저장소에_있다():
    assert "SIL OPEN FONT LICENSE" in (cr.FONT_DIR / "OFL.txt").read_text(encoding="utf-8").upper()
    assert cr.BOLD.is_file() and cr.EXTRA_BOLD.is_file()
