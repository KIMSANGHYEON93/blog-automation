"""네이버 글 카드(#43) — 원고 문구로 만드는 이미지 한 장의 내용. 그리기는 infrastructure가 한다."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from enum import Enum

# 카드 모양을 바꾸면 올린다 — 키(자리 계획 지문)가 바뀌어 준비를 다시 확인한다
CARD_VERSION = 2


class CardKind(str, Enum):
    COVER = "cover"
    LIST = "list"
    STEPS = "steps"
    NONE = "none"  # 카드로 만들 내용이 없는 자리 — 비운 채 발행한다


@dataclass(frozen=True)
class CardItem:
    name: str
    detail: str = ""
    number: str = ""  # 원고에 적힌 번호. 비면 번호 없는 항목


@dataclass(frozen=True)
class ContentCard:
    kind: CardKind
    keyword: str
    heading: str = ""  # 카드가 붙는 소제목. 대표 카드는 빈 문자열
    title: str = ""  # 대표 카드의 글 제목
    items: tuple[CardItem, ...] = ()
    note: str = ""  # 목록 밖 줄글과 '※' 단서 줄
    reason: str = ""  # NONE일 때 카드를 만들지 않은 이유

    def key(self) -> str:
        """카드 내용 전체를 담은 문자열 — 준비·발행기·미리보기가 이 키 하나로 같은 카드를 그린다."""
        return json.dumps(
            {"v": CARD_VERSION, **asdict(self)}, ensure_ascii=False, separators=(",", ":"),
        )

    @classmethod
    def from_key(cls, key: str) -> ContentCard:
        raw = json.loads(key)
        return cls(
            CardKind(raw["kind"]), raw["keyword"], raw["heading"], raw["title"],
            tuple(CardItem(**item) for item in raw["items"]), raw["note"], raw["reason"],
        )

    @property
    def slot_id(self) -> str:
        """사람이 올린 사진을 찾는 이름. 본문 문구를 고쳐도 같은 소제목이면 그대로다."""
        return json.dumps([self.keyword, self.heading], ensure_ascii=False)
