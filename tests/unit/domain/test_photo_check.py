"""AI 사진 미리 만들기 기록(#20) — 빠진 자리·해제·발행 차단 사유·알림 문구."""
from __future__ import annotations

from src.domain.services.photo_check_policy import (
    NOT_PREPARED,
    gap_alert,
    photo_blockers,
    plan_fingerprint,
    unexpected_gaps,
)
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot

SLOTS = [PhotoSlot("", "cover prompt"), PhotoSlot("설치", "install prompt")]
GAP = PhotoGap("설치", "install prompt", "402")


def _check(gaps=(), resolved="", slots=SLOTS):
    return PhotoCheck(plan_fingerprint(slots), tuple(gaps), "2026-12-12T11:00:00", resolved)


class TestPlanFingerprint:
    def test_프롬프트가_같으면_같은_지문(self):
        assert plan_fingerprint(SLOTS) == plan_fingerprint(list(SLOTS))

    def test_프롬프트가_바뀌면_다른_지문(self):
        changed = [SLOTS[0], PhotoSlot("설치", "other prompt")]
        assert plan_fingerprint(SLOTS) != plan_fingerprint(changed)


class TestPhotoCheck:
    def test_해제_전에는_빠진_자리가_열려_있다(self):
        assert _check([GAP]).open_gaps == (GAP,)

    def test_해제하면_열린_자리가_없고_원본은_그대로(self):
        check = _check([GAP])
        resolved = check.resolve("사진 없이 진행")
        assert resolved.open_gaps == ()
        assert resolved.resolved == "사진 없이 진행"
        assert check.open_gaps == (GAP,)

    def test_빠진_자리_없으면_해제할_것도_없다(self):
        assert _check().resolve("사진 올림").resolved == ""

    def test_오류_코드_목록은_중복_없이_순서대로(self):
        gaps = [GAP, PhotoGap("요금", "p2", "402"), PhotoGap("정리", "p3", "연결 실패")]
        assert _check(gaps).error_codes == ("402", "연결 실패")


class TestPhotoBlockers:
    def test_AI_사진_자리가_없으면_막지_않는다(self):
        assert photo_blockers([], None) == []

    def test_미리_만들지_않았으면_막는다(self):
        assert photo_blockers(SLOTS, None) == [NOT_PREPARED]

    def test_소제목이_바뀌어_계획이_달라졌으면_다시_만들어야_한다(self):
        stale = _check(slots=[PhotoSlot("", "old")])
        assert photo_blockers(SLOTS, stale) == [NOT_PREPARED]

    def test_모두_만들어졌으면_통과(self):
        assert photo_blockers(SLOTS, _check()) == []

    def test_빠진_자리가_남으면_장수와_함께_막는다(self):
        reasons = photo_blockers(SLOTS, _check([GAP]))
        assert len(reasons) == 1
        assert "AI 사진 1장 빠짐" in reasons[0]
        assert "사진 없이 진행" in reasons[0]

    def test_해제했으면_통과(self):
        assert photo_blockers(SLOTS, _check([GAP], "사진 올림")) == []


class TestGapAlert:
    def test_제목_장수_오류코드가_들어가고_프롬프트는_없다(self):
        text = gap_alert(12, "AI 보안 점검 방법", [GAP, PhotoGap("요금", "p2", "402")])
        assert "AI 보안 점검 방법" in text
        assert "12행" in text
        assert "2장" in text
        assert "402" in text
        assert "install prompt" not in text  # 프롬프트는 대시보드에서만 본다


class TestUnexpectedGaps:
    def test_이미_해제한_자리의_실패는_새로_알리지_않는다(self):
        previous = _check([GAP], "사진 없이 진행")
        assert unexpected_gaps(previous, SLOTS, [GAP]) == []

    def test_미리_만든_자리가_발행_때_실패하면_새로_알린다(self):
        cover_gap = PhotoGap("", "cover prompt", "500")
        assert unexpected_gaps(_check(), SLOTS, [cover_gap]) == [cover_gap]

    def test_계획이_바뀐_기록은_무시한다(self):
        stale = _check([GAP], "사진 없이 진행", slots=[PhotoSlot("", "old")])
        assert unexpected_gaps(stale, SLOTS, [GAP]) == [GAP]


class TestFillGap:
    """빈 자리마다 사진 올리기 — 채운 자리는 빠진 자리에서 빠진다."""

    def test_채운_자리만_빠진_자리에서_빠진다(self):
        cover = PhotoGap("", "cover prompt", "402")
        check = _check([cover, GAP]).fill("install prompt")
        assert check.open_gaps == (cover,)

    def test_모두_채우면_발행을_막지_않는다(self):
        check = _check([GAP]).fill("install prompt")
        assert check.open_gaps == ()
        assert photo_blockers(SLOTS, check) == []

    def test_없는_자리는_그대로(self):
        check = _check([GAP])
        assert check.fill("other prompt") == check
