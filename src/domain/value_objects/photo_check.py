"""AI 사진 미리 만들기 기록(#20) — 자리·빠진 자리·글 하나의 점검 결과.

프롬프트는 대시보드(복사 버튼)에만 쓴다. 발행 본문에는 넣지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class PhotoSlot:
    """발행 때 AI 사진이 들어갈 자리 하나. heading이 비면 대표(도입부) 사진."""

    heading: str
    prompt: str


@dataclass(frozen=True)
class PhotoGap:
    """만들지 못한 자리. error_code는 '402' 같은 HTTP 상태 또는 '연결 실패' 같은 짧은 말."""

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

    @property
    def error_codes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(gap.error_code for gap in self.gaps))

    def fill(self, prompt: str) -> PhotoCheck:
        """사람이 그 자리에 사진을 올렸다 — 빠진 자리에서 뺀다. 모두 채우면 발행을 막지 않는다."""
        kept = tuple(gap for gap in self.gaps if gap.prompt != prompt)
        return replace(self, gaps=kept) if len(kept) != len(self.gaps) else self

    def resolve(self, how: str) -> PhotoCheck:
        return replace(self, resolved=how) if self.gaps else self
