"""#28 독립 리뷰 #5: 일시 오류로 빠진 사진은 다음 자동 발행 때 다시 만든다."""
from __future__ import annotations

import pytest

from src.domain.services.photo_check_policy import (
    MAX_PHOTO_ATTEMPTS,
    is_transient_photo_error,
    retryable_check,
)
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap


@pytest.mark.parametrize("code", ["시간 초과", "연결 실패", "500", "502", "503", "429"])
def test_일시_오류(code):
    assert is_transient_photo_error(code)


@pytest.mark.parametrize("code", ["402", "400", "이미지 아님", "이미지 크기 이상", ""])
def test_다시_해도_같은_오류(code):
    assert not is_transient_photo_error(code)


def _check(*codes: str, resolved: str = "", attempts: int = 1) -> PhotoCheck:
    gaps = tuple(PhotoGap("h", f"p{i}", c) for i, c in enumerate(codes))
    return PhotoCheck("fp", gaps, "2026-12-21T11:00:00", resolved, attempts)


def test_빠진_자리가_모두_일시_오류면_다시_만든다():
    assert retryable_check(_check("시간 초과", "503"))


def test_하나라도_영구_오류면_다시_만들지_않는다():
    assert not retryable_check(_check("시간 초과", "402"))


def test_빠진_자리가_없거나_사람이_풀었으면_다시_만들지_않는다():
    assert not retryable_check(_check())
    assert not retryable_check(_check("503", resolved="사진 없이 진행"))
    assert not retryable_check(None)


def test_일시_오류도_시도_상한에_닿으면_다시_만들지_않는다():
    """재리뷰 N4: 고정 5xx면 같은 글을 매일 다시 만들며 뒤 글이 기회를 못 얻었다."""
    assert retryable_check(_check("503", attempts=MAX_PHOTO_ATTEMPTS - 1))
    assert not retryable_check(_check("503", attempts=MAX_PHOTO_ATTEMPTS))


def test_무료_주소_요청_간격만_일시_오류():
    assert retryable_check(_check("요청 간격", attempts=2))
    assert not retryable_check(_check("요청 간격", attempts=3))
    assert not retryable_check(_check("요청 간격", "402"))
