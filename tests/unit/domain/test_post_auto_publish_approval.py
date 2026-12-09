"""자동 발행 승인(#16) — Post 엔티티 규칙.

승인은 '지금 본문'에만 유효하다(지문). 발행을 막는 사유가 있으면 승인 자체를 거부한다 —
[[직접 해 보니]] 미입력·품질 점수 미달 글은 승인할 수 없다. 점수는 바꾸지 않는다.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from src.domain.entities.post import Post, body_fingerprint
from src.domain.exceptions import AutoPublishNotAllowedError
from src.domain.services.experience_note import EXPERIENCE_PLACEHOLDER
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus

BODY = "## 본문\n" + "가" * 3000
NOW = datetime(2026, 12, 9, 16, 30, 5)


def _pending(body: str = BODY, score: int = 85) -> Post:
    return Post(row_index=5, keyword="OAuth 개념", status=PostStatus.PENDING,
                content=PostContent(title="제목", body_markdown=body), quality_score=score)


class TestApprove:
    def test_발행_가능한_글은_승인되고_지문과_시각이_남는다(self):
        post = _pending()

        post.approve_for_auto_publish(NOW)

        assert post.is_auto_publish_approved()
        assert post.auto_publish_approval == f"{body_fingerprint(BODY)}|2026-12-09T16:30:05"
        assert post.auto_publish_approved_at() == NOW

    def test_직접_해_보니_미입력_글은_승인_거부(self):
        post = _pending(body=BODY + f"\n\n{EXPERIENCE_PLACEHOLDER} 써 보니 어땠나요?")

        with pytest.raises(AutoPublishNotAllowedError) as e:
            post.approve_for_auto_publish(NOW)

        assert EXPERIENCE_PLACEHOLDER in str(e.value)
        assert not post.is_auto_publish_approved()
        assert post.auto_publish_approval == ""

    def test_품질_점수_미달_수동_원고는_승인_거부하고_점수를_바꾸지_않는다(self):
        post = _pending(score=0)

        with pytest.raises(AutoPublishNotAllowedError, match="품질 점수 0"):
            post.approve_for_auto_publish(NOW)

        assert post.quality_score == 0

    def test_발행대기가_아니면_승인_거부(self):
        post = _pending()
        post.status = PostStatus.PUBLISHED

        with pytest.raises(AutoPublishNotAllowedError, match="발행대기 상태가 아님"):
            post.approve_for_auto_publish(NOW)


class TestApprovalValidity:
    def test_승인_뒤_본문을_고치면_승인이_무효(self):
        post = _pending()
        post.approve_for_auto_publish(NOW)

        post.content = PostContent(title="제목", body_markdown=BODY + "\n추가 문단")

        assert not post.is_auto_publish_approved()

    def test_사진_표시만_더하면_승인_유지(self):
        post = _pending()
        post.approve_for_auto_publish(NOW)

        post.content = PostContent(title="제목", body_markdown=BODY + "\n\n[[사진:a1.jpg]]\n")

        assert post.is_auto_publish_approved()

    def test_발행대기가_아니면_승인으로_보지_않는다(self):
        post = _pending()
        post.approve_for_auto_publish(NOW)

        post.status = PostStatus.HOLD

        assert not post.is_auto_publish_approved()

    @pytest.mark.parametrize("raw", ["", "abc", "zzz|not-a-date", "|2026-12-09T16:30:05"])
    def test_비었거나_깨진_값은_미승인(self, raw):
        post = _pending()
        post.auto_publish_approval = raw

        assert not post.is_auto_publish_approved()

    def test_깨진_시각은_None(self):
        post = _pending()
        post.auto_publish_approval = f"{body_fingerprint(BODY)}|not-a-date"

        assert post.auto_publish_approved_at() is None
        assert not post.is_auto_publish_approved()

    def test_승인_취소(self):
        post = _pending()
        post.approve_for_auto_publish(NOW)

        post.revoke_auto_publish()

        assert post.auto_publish_approval == ""
        assert not post.is_auto_publish_approved()


class TestApprovalClearedByOutcome:
    def _publishing(self) -> Post:
        post = _pending()
        post.approve_for_auto_publish(NOW)
        post.mark_publishing()
        return post

    def test_발행_성공하면_승인을_비운다(self):
        post = self._publishing()
        post.mark_published("https://blog.naver.com/x/1")
        assert post.auto_publish_approval == ""

    def test_확실한_실패면_승인을_비운다(self):
        post = self._publishing()
        post.mark_failed("에디터 오류")
        assert post.auto_publish_approval == ""

    def test_결과_불명이면_승인을_비운다(self):
        post = self._publishing()
        post.mark_publish_unconfirmed("TimeoutException")
        assert post.auto_publish_approval == ""

    def test_플랫폼_거부로_발행대기로_되돌리면_승인_유지(self):
        post = self._publishing()
        post.reset_to_pending()
        assert post.is_auto_publish_approved()

    def test_다시_생성하면_승인을_비운다(self):
        post = _pending()
        post.approve_for_auto_publish(NOW)
        post.reset_for_regeneration()
        assert post.auto_publish_approval == ""
