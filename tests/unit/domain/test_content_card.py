"""원고 → 카드 추출(#43). 원고 문구만 쓰고, 조건을 버려 뜻을 넓히지 않는다."""
import pytest

from src.domain.services.content_cards import (
    MAX_DETAIL,
    MAX_ITEMS,
    MAX_NOTE,
    build_card,
    build_cover,
)
from src.domain.value_objects.content_card import CardItem, CardKind, ContentCard


def card(body, heading="시작하기 전에 확인할 것"):
    return build_card("키워드", heading, body)


def test_대표_카드는_제목과_키워드():
    cover = build_cover("커서 AI", "**커서 AI** 설치 가이드")
    assert cover.kind is CardKind.COVER
    assert (cover.title, cover.keyword) == ("커서 AI 설치 가이드", "커서 AI")


@pytest.mark.parametrize("line", [
    "- 네트워크 연결: 인터넷이 필요해요.",
    "* **네트워크 연결:** 인터넷이 필요해요.",
    "- **네트워크 연결**: 인터넷이 필요해요.",
])
def test_이름과_설명을_나눈다(line):
    made = card(f"{line}\n- 계정: 계정이 필요해요.")
    assert made.kind is CardKind.LIST
    assert made.items[0] == CardItem("네트워크 연결", "인터넷이 필요해요.")


def test_설명은_조건까지_문장_전체를_넣는다():
    full = "기존에 비주얼 스튜디오 코드를 사용하던 분은 설정을 클릭 한 번으로 가져올 수 있어요."
    assert card(f"- 백업: {full}\n- 계정: 필요해요.").items[0].detail == full


def test_긴_설명은_이름만_남기지_않고_카드를_비운다():
    """이름만 남으면 '모든 기능 무료'처럼 설명 속 조건이 사라진다."""
    detail = "가" * MAX_DETAIL
    assert card(f"- 계정: {detail}\n- 연결: 필요해요.").items[0].detail == detail
    made = card(f"- 모든 기능 무료: {detail}가\n- 연결: 필요해요.")
    assert made.kind is CardKind.NONE and made.reason


@pytest.mark.parametrize("prose", [
    "위 내용은 첫 1개월 동안만 해당돼요.", "유료 사용자일 때만 써요.", "관리자가 켜야 해요.",
    "학생이라면 가능해요.", "베타 기간 기준이에요.",
])
@pytest.mark.parametrize("items", [
    "- 모든 기능을 무료로\n- 저장도 무제한", "- 요금: 모든 기능이 무료예요.\n- 저장: 무제한이에요.",
])
@pytest.mark.parametrize("order", ["{prose}\n\n{items}", "{items}\n\n{prose}"])
def test_목록_밖_줄글은_낱말을_가리지_않고_카드에_함께_싣는다(prose, items, order):
    made = card(order.format(prose=prose, items=items))
    assert made.kind is CardKind.LIST and made.note == prose


def test_목록_밖_줄글이_길어_못_실으면_카드를_비운다():
    items = "- 모든 기능을 무료로\n- 저장도 무제한"
    assert card(f"{items}\n\n{'가' * MAX_NOTE}").kind is CardKind.LIST
    assert card(f"{items}\n\n{'가' * (MAX_NOTE + 1)}").kind is CardKind.NONE


@pytest.mark.parametrize("extra", [
    "| 조건 | 첫 달 |\n|---|---|", "> 첫 달만 무료예요.", "```\n첫 달만 무료\n```",
])
def test_카드에_옮길_수_없는_표나_인용이_섞이면_비운다(extra):
    assert card(f"- 모든 기능을 무료로\n- 저장도 무제한\n\n{extra}").kind is CardKind.NONE


def test_단계_앞_줄글도_카드에_싣고_길면_비운다():
    steps = "### 1단계 무료로 만들기\n글\n### 2단계 내보내기\n글"
    made = card(f"첫 달 동안만 되는 방법이에요.\n\n{steps}", "단계별로 따라하기")
    assert made.kind is CardKind.STEPS and made.note == "첫 달 동안만 되는 방법이에요."
    assert card("가" * (MAX_NOTE + 1) + f"\n\n{steps}", "단계별").kind is CardKind.NONE


def test_문장으로_단정하는_소제목은_본문_조건이_빠지므로_비운다():
    assert card("### 모든 기능이 무료예요\n첫 달만요.\n### 저장도 돼요\n글").kind is CardKind.NONE


def test_캡처_출처_줄은_카드에_싣지_않는다():
    made = card("- 가\n- 나\n\n[[사진:a.jpg]]\n출처: https://a.b/c (캡처 2026-12-28)")
    assert made.kind is CardKind.LIST and made.note == ""


def test_기준일_단서는_카드에_함께_싣는다():
    note = "※ 작성 기준일: 2026년 12월, 요금은 공식 페이지에서 다시 확인하세요."
    made = card(f"{note}\n\n- 카드: 해외 결제가 돼야 해요.\n- 경로: 웹이에요.")
    assert made.note == note
    assert made.items[0].detail == "해외 결제가 돼야 해요."


def test_설명_없는_문장_항목은_전체를_쓴다():
    made = card("1. 앱스토어 결제는 수수료가 붙어요.\n2. 회사는 Business가 안전해요.", "정리")
    assert made.items == (
        CardItem("앱스토어 결제는 수수료가 붙어요.", number="1"),
        CardItem("회사는 Business가 안전해요.", number="2"),
    )


@pytest.mark.parametrize("item", [
    "- 주요 요금제 옵션\n  - Basic: 월 10달러", "- 무료로 쓸 수 있어요.\n  - 단, 하루 3회까지예요.",
])
def test_하위_목록은_카드에_실을_수_없어_비운다(item):
    made = card(f"{item}\n- 계정: 필요해요.")
    assert made.kind is CardKind.NONE and made.reason


def test_이어_쓴_줄은_같은_항목이다():
    made = card("- 무료로 써요.\n  단, 하루 3회까지예요.\n- 계정: 필요해요.")
    assert made.items[0].name == "무료로 써요. 단, 하루 3회까지예요."


@pytest.mark.parametrize("line,item", [
    ("### 1단계 프로그램 설치하기", CardItem("프로그램 설치하기", number="1")),
    ("### 1단계: 프로그램 설치하기", CardItem("프로그램 설치하기", number="1")),
    ("### 1. 프로그램 설치하기", CardItem("프로그램 설치하기", number="1")),
    ("### 비교하기 (작성 기준일 기준)", CardItem("비교하기 (작성 기준일 기준)")),
])
def test_소제목은_단계_카드(line, item):
    made = card(f"{line}\n설명\n- 목록\n### 2단계 로그인하기\n설명", "단계별로 따라하기")
    assert made.kind is CardKind.STEPS
    assert made.items[0] == item


def test_막히는_부분은_소제목이_있을_때만():
    listed = "- 화질: 깨져요.\n- 크레딧: 줄어요."
    assert card(listed, "자주 막히는 부분").kind is CardKind.NONE
    assert card("### 화질 문제\n글\n### 크레딧\n글", "자주 막히는 부분").kind is CardKind.STEPS


@pytest.mark.parametrize("body", [
    "줄글이에요.", "", "- 하나뿐", "| a | b |\n|---|---|", "```\n- 코드\n- 코드\n```",
    "\n".join(f"- 항목 {i}" for i in range(MAX_ITEMS + 1)),
    "- " + "가" * 200 + "\n- 나",
])
def test_만들_내용이_없거나_너무_길면_이유를_남기고_비운다(body):
    made = card(body)
    assert made.kind is CardKind.NONE and made.reason and not made.items


@pytest.mark.parametrize("heading", ["자주 묻는 질문", "참고 자료"])
def test_FAQ와_참고_자료는_카드를_만들지_않는다(heading):
    assert card("### Q1. 되나요?\n네\n### Q2. 왜요?\n그래요", heading).kind is CardKind.NONE


def test_마크다운_기호와_주석과_사진_표시는_뺀다():
    made = card("<!-- 사진: a desk -->\n[[사진:a.jpg]]\n"
                "- **접속**: [공식 사이트](https://a.b/c)에서 `@Voice`를 써요.\n- 계정")
    assert made.items[0] == CardItem("접속", "공식 사이트에서 @Voice를 써요.")


def test_주소의_콜론은_이름으로_나누지_않는다():
    assert card("- https://a.b 를 열어요\n- 10:30 시작").items[0].name == "https://a.b 를 열어요"


def test_키로_바꿨다_되돌려도_같고_내용이_바뀌면_키도_바뀐다():
    made = card("- 가: 나예요.\n- 다")
    assert ContentCard.from_key(made.key()) == made
    assert made.key() != card("- 가: 라예요.\n- 다").key()


def test_올린_사진_자리는_본문을_고쳐도_그대로다():
    assert card("- 가\n- 나").slot_id == card("- 다\n- 라").slot_id
    assert card("- 가\n- 나").slot_id != card("- 가\n- 나", "정리").slot_id
