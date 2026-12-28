"""원고에서 카드 내용을 뽑는 규칙(#43).

원고 문구만 쓴다. 문장을 중간에서 자르지 않는다 — 조건이나 단서가 빠지면 뜻이 넓어진다.
설명이 길거나 목록 밖에 단서일 수 있는 줄글이 있으면 항목 이름만 쓰고, 그것도 안전하지
않으면 이유를 남기고 카드를 만들지 않는다(NONE).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.domain.services.photo_markers import strip_photo_markers
from src.domain.value_objects.content_card import CardItem, CardKind, ContentCard

MAX_ITEMS = 8
MIN_ITEMS = 2
MAX_NAME = 120
MAX_DETAIL = 80

_NO_CARD_HEADINGS = ("자주 묻는 질문", "참고 자료", "참고한 자료")
_SUBHEADS_ONLY = "막히는"  # '자주 막히는 부분'은 소제목이 있을 때만 카드로 만든다

_FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.M | re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_SUBHEAD = re.compile(r"^###[ \t]+(.+?)[ \t]*#*$", re.M)
_ITEM = re.compile(r"^([ \t]*)(?:[-*+]|(\d+)[.)])[ \t]+(.+)$")
_STEP_NUMBER = re.compile(r"^(\d+)(?:[ \t]*단계[ \t]*[:：.]?|[.)])[ \t]*(?=\S)")
_LABEL = re.compile(r"^([^:：]{1,40}?)[ \t]*[:：][ \t]+(\S.*)$")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
# 목록 밖 줄글이 항목 문장의 범위를 좁히는 말 — 카드에는 그 줄글이 실리지 않는다
_LIMIT = re.compile(r"(?:^|\s)(?:단,|다만|단 )|에만|에게만|만 해당|제외|한해서?|한정|경우에")
_SENTENCE = re.compile(r"[.!?。]$")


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
    body = _FENCE.sub("", _COMMENT.sub("", strip_photo_markers(body)))
    note = ""
    kind = CardKind.STEPS
    items = [_step(match.group(1)) for match in _SUBHEAD.finditer(body)]
    if not items:
        if _SUBHEADS_ONLY in heading:
            return none("소제목이 없음")
        kind = CardKind.LIST
        drafts, notes, prose = _read_list(body)
        if not drafts:
            return none("목록이나 소제목이 없음")
        if any(d.children and _is_sentence(d.text) for d in drafts):
            return none("하위 목록에 단서가 있을 수 있음")
        if _LIMIT.search(prose) and any(_is_sentence(d.text) for d in drafts):
            return none("목록 밖에 단서가 있음")
        items = [_list_item(d, names_only=bool(prose)) for d in drafts]
        note = " ".join(notes)
    if len(items) < MIN_ITEMS:
        return none("항목이 1개뿐임")
    if len(items) > MAX_ITEMS:
        return none(f"항목이 {MAX_ITEMS}개를 넘음")
    if any(len(item.name) > MAX_NAME for item in items) or len(note) > MAX_NAME:
        return none("문장이 카드에 넣기에 너무 긺")
    return ContentCard(kind, keyword, heading, items=tuple(items), note=note)


def _step(text: str) -> CardItem:
    text = _plain(text)
    match = _STEP_NUMBER.match(text)
    return CardItem(text[match.end():], number=match.group(1)) if match else CardItem(text)


def _list_item(draft: _Draft, names_only: bool) -> CardItem:
    match = None if "://" in draft.text.split(" ")[0] else _LABEL.match(draft.text)
    if match is None:
        return CardItem(draft.text, number=draft.number)
    name, detail = match.group(1), match.group(2)
    if names_only or draft.children or len(detail) > MAX_DETAIL:
        detail = ""
    return CardItem(name, detail, draft.number)


def _is_sentence(text: str) -> bool:
    return _LABEL.match(text) is None and bool(_SENTENCE.search(text))


def _read_list(body: str) -> tuple[list[_Draft], list[str], str]:
    """(맨 바깥 항목, '※' 단서 줄, 목록 밖 줄글)."""
    drafts: list[_Draft] = []
    notes: list[str] = []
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
        elif text.startswith("※"):
            notes.append(text)
        elif drafts and (indented or not after_blank):
            # 마크다운에서 항목에 이어지는 줄. 하위 항목 뒤라면 그 하위 항목의 일부다
            if not drafts[-1].children:
                drafts[-1].text += f" {text}"
        else:
            prose.append(text)
        after_blank = False
    return drafts, notes, " ".join(prose)


def _plain(text: str) -> str:
    """마크다운 기호를 뺀 한 줄. 문구는 바꾸지 않는다."""
    text = _LINK.sub(r"\1", text).replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split())
