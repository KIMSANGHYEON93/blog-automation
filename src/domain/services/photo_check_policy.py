"""AI 사진 점검 규칙(#20) — 발행·자동 발행을 막는 사유와 텔레그램 문구.

사용자 결정(2026-12-12): 사진은 발행 전에 미리 만들고, 빠진 자리가 남으면 자동 발행과
수동 발행을 모두 막는다. '사진 올리기'나 '사진 없이 진행'으로 풀린다. #28부터 11:00 자동 발행이
아직 안 만든 글과 일시 오류로 빠진 글의 사진을 스스로 만든다.
"""
from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence

from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot

NOT_PREPARED = "AI 사진 미리 만들기 필요 — 상세 화면에서 'AI 사진 미리 만들기'를 누르세요"
RESOLVED_BY_UPLOAD = "사진 올림"
RESOLVED_WITHOUT_PHOTO = "사진 없이 진행"


def plan_fingerprint(slots: Iterable[PhotoSlot]) -> str:
    """자리 계획의 지문 — 프롬프트(키워드·소제목·장면 설명)가 바뀔 때만 달라진다.

    본문 문장을 고쳐도 사진은 그대로라 다시 만들 필요가 없다.
    """
    joined = "\n".join(slot.prompt for slot in slots)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def current_check(slots: Sequence[PhotoSlot], check: PhotoCheck | None) -> PhotoCheck | None:
    """지금 계획에 맞는 기록만. 낡았으면 None."""
    if check is None or check.plan_fingerprint != plan_fingerprint(slots):
        return None
    return check


def photo_blockers(slots: Sequence[PhotoSlot], check: PhotoCheck | None) -> list[str]:
    if not slots:
        return []  # 템빨 글 등 — AI 사진을 넣지 않는다
    current = current_check(slots, check)
    if current is None:
        return [NOT_PREPARED]
    if current.open_gaps:
        return [
            f"AI 사진 {len(current.open_gaps)}장 빠짐 — '빠진 사진 다시 시도' 후에도 비어 있으면 "
            f"'사진 올리기' 하거나 '{RESOLVED_WITHOUT_PHOTO}'을 누르세요",
        ]
    return []


def gap_alert(row_index: int, title: str, gaps: Sequence[PhotoGap]) -> str:
    """텔레그램 문구: 제목·빠진 장수·오류 코드. 프롬프트는 넣지 않는다(대시보드에서 복사)."""
    codes = ", ".join(dict.fromkeys(gap.error_code for gap in gaps))
    return (
        f"[네이버 사진] {row_index}행 '{title}' AI 사진 {len(gaps)}장 빠짐 (오류 {codes})"
        " — 대시보드 글 화면에서 '빠진 사진 다시 시도' 후에도 비어 있으면 "
        "사진을 올리거나 '사진 없이 진행'을 누르세요"
    )


def unexpected_gaps(
    previous: PhotoCheck | None, slots: Sequence[PhotoSlot], failures: Sequence[PhotoGap],
) -> list[PhotoGap]:
    """발행 때 실패한 자리 중 사람이 이미 받아들이지 않은 것 — 새로 알리고 기록할 대상."""
    current = current_check(slots, previous)
    accepted = (
        {gap.prompt for gap in current.gaps} if current is not None and current.resolved else set()
    )
    return [gap for gap in failures if gap.prompt not in accepted]


# 다시 해 보면 될 수 있는 오류(#28): 시간 초과·연결 실패·서버 오류(5xx)·요청 과다(429).
# 기존 402·이미지 아님 같은 오류는 다시 해도 같으므로 사람이 푼다
_TRANSIENT_WORDS = frozenset({"시간 초과", "연결 실패", "요청 간격"})


def is_transient_photo_error(code: str) -> bool:
    if code in _TRANSIENT_WORDS:
        return True
    return code.isdigit() and (code.startswith("5") or code == "429")


# 일시 오류로 빠진 글을 자동으로 다시 만드는 최대 시도 수(첫 시도 포함).
# 고정 5xx면 그 뒤는 사람이 푼다(#28 N4)
MAX_PHOTO_ATTEMPTS = 3


def retryable_check(check: PhotoCheck | None) -> bool:
    """빠진 자리가 남았고(사람이 풀지 않음) 모두 일시 오류이며 시도 상한 전이면 참."""
    if check is None or not check.open_gaps or check.attempts >= MAX_PHOTO_ATTEMPTS:
        return False
    return all(is_transient_photo_error(gap.error_code) for gap in check.open_gaps)
