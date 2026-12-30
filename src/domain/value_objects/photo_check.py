"""카드 이미지 준비 기록(#20) — 자리·빠진 자리·글 하나의 점검 결과.

prompt는 카드 내용 전체를 담은 키(ContentCard.key, #43)다. 발행 본문에는 넣지 않는다.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class PhotoSlot:
    """발행 때 카드 이미지가 들어갈 자리 하나. heading이 비면 대표(도입부) 사진."""

    heading: str
    prompt: str
    empty_reason: str = ""  # 카드로 만들 내용이 없는 이유. 있으면 비운 채 발행하고 막지 않는다


@dataclass(frozen=True)
class PhotoGap:
    """만들지 못한 자리. error_code는 '카드 그리기 오류' 같은 짧은 말."""

    heading: str
    prompt: str
    error_code: str


@dataclass(frozen=True)
class PhotoCheck:
    """한 글의 마지막 점검. plan_fingerprint가 지금 자리 계획과 다르면 낡은 기록이다.

    resolved: 사람이 빠진 자리를 받아들인 방법('사진 올림'·'사진 없이 진행'). 비면 미해제.
    attempts: 같은 자리 계획으로 연달아 빠진 횟수 — 일시 오류 재시도 상한(#28 N4)의 근거.
    """

    plan_fingerprint: str
    gaps: tuple[PhotoGap, ...] = ()
    checked_at: str = ""
    resolved: str = ""
    attempts: int = 1

    @property
    def open_gaps(self) -> tuple[PhotoGap, ...]:
        return () if self.resolved else self.gaps

    def gap_id(self, number: int) -> str:
        """화면의 자리 번호를 당시 계획과 남은 자리 순서에 묶고 카드 키는 숨긴다."""
        state = (self.plan_fingerprint, self.checked_at, [g.prompt for g in self.open_gaps], number)
        return hashlib.sha256(json.dumps(state).encode()).hexdigest()

    def fill(self, prompt: str) -> PhotoCheck:
        """사람이 그 자리에 사진을 올렸다 — 빠진 자리에서 뺀다. 모두 채우면 발행을 막지 않는다."""
        kept = tuple(gap for gap in self.gaps if gap.prompt != prompt)
        return replace(self, gaps=kept) if len(kept) != len(self.gaps) else self

    def resolve(self, how: str) -> PhotoCheck:
        return replace(self, resolved=how) if self.gaps else self
