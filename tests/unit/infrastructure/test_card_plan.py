"""카드 자리 계획(#43) — 글꼴에 없는 기호가 조용히 빠져 뜻이 뒤집히지 않는다."""
import pytest

from src.domain.value_objects.content_card import CardKind, ContentCard
from src.infrastructure.browser.naver import card_plan
from src.infrastructure.browser.naver.card_plan import plan_cards
from src.infrastructure.browser.naver.card_renderer import layout_card


def planned(body, title="제목"):
    markdown = f"도입이에요.\n\n## 보안 점검\n\n{body}"
    slots = plan_cards("키워드", title, markdown, True)
    return [ContentCard.from_key(slot.prompt) for slot in slots]


@pytest.mark.parametrize("symbol", ["❌", "✅", "⭕", "🚫", "⚠️", "👎", "📌"])
def test_글꼴에_없는_기호를_지우고_그리지_않는다(symbol):
    card = planned(f"- {symbol} 비밀번호를 평문으로 저장\n- 백업하기")[1]
    assert card.kind is CardKind.NONE and "글꼴" in card.reason


def test_제목의_기호도_지우고_그리지_않는다():
    assert planned("- 가\n- 나", title="❌ 이렇게 쓰지 마세요")[0].kind is CardKind.NONE


def test_보이지_않는_결합_문자는_빼고_그린다():
    card = planned("- 가\ufe0f나\u200b다\n- 라")[1]
    assert card.kind is CardKind.LIST and card.items[0].name == "가나다"


def test_글꼴에_결합_문자가_있어도_같은_카드가_된다(monkeypatch):
    monkeypatch.setattr(card_plan, "missing_glyphs", lambda text: "")
    assert planned("- 가\ufe0f나\u200b다\n- 라")[1].items[0].name == "가나다"


def test_번호_없는_항목에_권장으로_읽히는_체크를_그리지_않는다():
    card = planned("- 비밀번호를 평문으로 저장\n- 백업하지 않기")[1]
    assert {shape for shape, *_ in layout_card(card).shapes} <= {"box", "circle"}
