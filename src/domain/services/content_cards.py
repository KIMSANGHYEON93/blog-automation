"""원고에서 카드 내용을 뽑는 규칙(#43).

원고 문구만 쓴다. 조건이나 단서가 빠지면 뜻이 넓어지므로, 목록 카드는 그 구간의 글을 모두
싣는다 — 목록 밖 줄글은 아래쪽 안내 글로 넣는다. 다 싣지 못하면 일부만 싣지 않고 이유를
남기고 카드를 만들지 않는다(NONE). 어떤 줄글이 단서인지 낱말로 가려내지 않는다.
단계 카드는 소제목만 싣는다(글의 차례와 같다).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.domain.services.photo_markers import CAPTURE_CAPTION, strip_photo_markers
from src.domain.value_objects.content_card import CardItem, CardKind, ContentCard

MAX_ITEMS = 8
MIN_ITEMS = 2
MAX_NAME = 120
MAX_DETAIL = 140
MAX_NOTE = 160

_NO_CARD_HEADINGS = ("자주 묻는 질문", "참고 자료", "참고한 자료")
_SUBHEADS_ONLY = "막히는"  # '자주 막히는 부분'은 소제목이 있을 때만 카드로 만든다

_FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.M | re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_SUBHEAD = re.compile(r"^###[ \t]+(.+?)[ \t]*#*$", re.M)
_ITEM = re.compile(r"^([ \t]*)(?:[-*+]|(\d+)[.)])[ \t]+(.+)$")
_STEP_NUMBER = re.compile(r"^(\d+)(?:[ \t]*단계[ \t]*[:：.]?|[.)])[ \t]*(?=\S)")
_LABEL = re.compile(r"^([^:：]{1,40}?)[ \t]*[:：][ \t]+(\S.*)$")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_STATEMENT = re.compile(r"(?:요|다|죠)[.!]?$")  # 단정하는 소제목 — 본문의 조건이 카드에 없다
# 줄 단위 문구로 옮길 수 없는 표·인용
_BLOCK = re.compile(r"^[ \t]*[|>]", re.M)


@dataclass
class _Draft:
    number: str
    text: str
    children: list[str] = field(default_factory=list)


def build_cover(keyword: str, title: str) -> ContentCard:
    return ContentCard(CardKind.COVER, _plain(keyword), title=_plain(title))


def build_card(keyword: str, heading: str, body: str) -> ContentCard:
    keyword, heading = _plain(keyword), _plain(heading)

    def none(reason: str) -> ContentCard:
        return ContentCard(CardKind.NONE, keyword, heading, reason=reason)

    if any(word in heading for word in _NO_CARD_HEADINGS):
        return none("카드를 만들지 않는 구간")
    body = _COMMENT.sub("", strip_photo_markers(CAPTURE_CAPTION.sub("", body)))
    subheads = list(_SUBHEAD.finditer(_FENCE.sub("", body)))
    if subheads:
        kind = CardKind.STEPS
        items = [_step(match.group(1)) for match in subheads]
        if any(_STATEMENT.search(item.name) for item in items):
            return none("소제목이 문장이라 본문의 조건이 빠질 수 있음")
        body = _FENCE.sub("", body)[:subheads[0].start()]  # 첫 소제목 앞 줄글
        drafts, note = _read_list(body)
        if drafts:
            return none("소제목 앞에 목록이 있음")
    else:
        if _SUBHEADS_ONLY in heading:
            return none("소제목이 없음")
        kind = CardKind.LIST
        drafts, note = _read_list(_FENCE.sub("", body))
        if not drafts:
            return none("목록이나 소제목이 없음")
        if _FENCE.search(body):
            return none("코드가 섞여 있음")
        if any(draft.children for draft in drafts):
            return none("하위 목록을 카드에 실을 수 없음")
        items = [_list_item(draft) for draft in drafts]
    if _BLOCK.search(body):
        return none("표나 인용이 섞여 있음")
    if len(items) < MIN_ITEMS:
        return none("항목이 1개뿐임")
    if len(items) > MAX_ITEMS:
        return none(f"항목이 {MAX_ITEMS}개를 넘음")
    if any(len(item.name) > MAX_NAME or len(item.detail) > MAX_DETAIL for item in items):
        return none("항목이 카드에 넣기에 너무 긺")
    if len(note) > MAX_NOTE:
        return none("목록 밖 줄글이 카드에 넣기에 너무 긺")
    return ContentCard(kind, keyword, heading, items=tuple(items), note=note)


def _step(text: str) -> CardItem:
    text = _plain(text)
    match = _STEP_NUMBER.match(text)
    return CardItem(text[match.end():], number=match.group(1)) if match else CardItem(text)


def _list_item(draft: _Draft) -> CardItem:
    match = None if "://" in draft.text.split(" ")[0] else _LABEL.match(draft.text)
    if match is None:
        return CardItem(draft.text, number=draft.number)
    return CardItem(match.group(1), match.group(2), draft.number)


def _read_list(body: str) -> tuple[list[_Draft], str]:
    """(맨 바깥 항목, 원고 순서대로 이은 목록 밖 줄글)."""
    drafts: list[_Draft] = []
    prose: list[str] = []
    after_blank = True
    for line in body.splitlines():
        if not line.strip():
            after_blank = True
            continue
        match = _ITEM.match(line)
        text = _plain(match.group(3) if match else line)
        indented = line[0] in " \t"
        if match and drafts and indented:
            drafts[-1].children.append(text)
        elif match:
            drafts.append(_Draft(match.group(2) or "", text))
        elif drafts and not text.startswith("※") and (indented or not after_blank):
            # 마크다운에서 항목에 이어지는 줄. 하위 항목 뒤라면 그 하위 항목의 일부다
            if not drafts[-1].children:
                drafts[-1].text += f" {text}"
        else:
            prose.append(text)
        after_blank = False
    return drafts, " ".join(prose)


def _plain(text: str) -> str:
    """마크다운 기호를 뺀 한 줄. 문구는 바꾸지 않는다."""
    text = _LINK.sub(r"\1", text).replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split())
