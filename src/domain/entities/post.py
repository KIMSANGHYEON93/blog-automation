"""Post — Aggregate Root entity with state machine."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

from src.domain.exceptions import InvalidStatusTransitionError
from src.domain.services.experience_marker import (
    leftover_placeholders,
    strip_experience_placeholder,
)
from src.domain.services.photo_markers import CAPTURE_CAPTION, strip_photo_markers
from src.domain.services.photo_policy import allows_ai_photos, allows_doc_captures
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus

MIN_CONTENT_LENGTH = 3000
# 외부 발행 결과를 확인하지 못한 실패 표시. 이 사유가 남은 글은 자동 복구·재시도 대상이
# 아니다 — 이미 올라갔을 수 있어 다시 발행하면 중복 글이 된다. 관리자가 블로그를 확인한 뒤 되돌린다
PUBLISH_UNCONFIRMED = "발행 여부 수동 확인 필요"
MIN_QUALITY_SCORE = 70


def body_fingerprint(markdown: str) -> str:
    """검증 결과를 본문에 묶는 지문. 글 내용이 아닌 변경은 뺀다:
    사진 표시([[사진:…]]·<!-- 사진: … -->), 캡처 출처 줄, CRLF, 줄 끝·빈 줄 차이.
    제목·태그·카테고리는 품질 검증 대상이 아니라 넣지 않는다."""
    text = CAPTURE_CAPTION.sub("", strip_photo_markers(markdown.replace("\r\n", "\n")))
    lines = [line.rstrip() for line in text.split("\n")]
    normalized = "\n".join(line for line in lines if line)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


# 블로그에 올라가 있거나 올라갔을 수 있는 상태 — 중복 키워드 판단의 기준
_ON_BLOG_STATUSES = frozenset({
    PostStatus.PUBLISHING, PostStatus.PUBLISHED, PostStatus.REVISION_PENDING, PostStatus.REVISING,
})


@dataclass
class Post:
    row_index: int
    keyword: str
    category: str = ""
    content: PostContent | None = None
    status: PostStatus = PostStatus.PENDING
    published_url: str = ""
    published_at: datetime | None = None
    error_message: str = ""
    entry_id: str = ""
    internal_link_map: dict[str, str] | None = None
    internal_link_keywords: list[str] = field(default_factory=list)
    quality_score: int = 0
    retry_count: int = 0
    next_retry_at: datetime | None = None
    cwv_lcp: float | None = None
    cwv_cls: float | None = None
    revision_count: int = 0
    revised_at: datetime | None = None  # 마지막 수정 발행 시각. published_at(최초 발행일)과 별개
    # 품질 점수가 어느 본문에 대한 것인지 — body_fingerprint. 비면 예전 행이라 점수를 그대로 믿는다
    verified_body_hash: str = ""
    approved_body_hash: str = ""  # 관리자가 '검수 승인'을 누른 본문의 지문 (명시적 기록)
    verification_note: str = ""  # 검증 LLM 의견 + 틀렸다고 본 문장 — 화면 표시용, 저장하지 않음
    content_type: str = ""  # 시트 D열 콘텐츠유형 — 읽기만 한다(n8n 프롬프트 분기·사진 규칙)
    verification_failure: str = ""  # 자동 검증의 명시적 실패 사유. 시트에서 읽기만 한다

    @property
    def allows_ai_photos(self) -> bool:
        """카드 이미지를 만들어 붙여도 되는 글인지(photo_policy). 직접 올린 사진과는 무관하다."""
        return allows_ai_photos(self.content_type)

    @property
    def allows_doc_captures(self) -> bool:
        """대시보드 '공식 문서 캡처 넣기'를 써도 되는 글인지(photo_policy)."""
        return allows_doc_captures(self.content_type)

    def mark_publishing(self) -> None:
        """PENDING → PUBLISHING (only from PENDING)."""
        if self.status != PostStatus.PENDING:
            raise InvalidStatusTransitionError(self.status, PostStatus.PUBLISHING)
        self.status = PostStatus.PUBLISHING

    def mark_published(self, url: str, entry_id: str = "") -> None:
        """PUBLISHING → PUBLISHED with URL and timestamp."""
        self.status = PostStatus.PUBLISHED
        self.published_url = url
        self.published_at = datetime.now()
        if entry_id:
            self.entry_id = entry_id

    def mark_failed(self, reason: str) -> None:
        """PUBLISHING → FAILED with reason (truncated to 200 chars)."""
        self.status = PostStatus.FAILED
        self.error_message = reason[:200]

    def reset_to_pending(self) -> None:
        """Ghost recovery: PUBLISHING → PENDING."""
        if self.status != PostStatus.PUBLISHING:
            return
        self.status = PostStatus.PENDING
        self.error_message = "이전 실행 중단으로 자동 복구됨"

    def reset_failed_to_pending(self) -> None:
        """Retry recovery: FAILED → PENDING. 비-FAILED에서 호출 시 에러."""
        if self.status != PostStatus.FAILED:
            raise InvalidStatusTransitionError(self.status, PostStatus.PENDING)
        self.status = PostStatus.PENDING
        self.error_message = ""

    def reset_failed_to_revision_pending(self) -> None:
        """Retry recovery for revisions: FAILED → REVISION_PENDING."""
        if self.status != PostStatus.FAILED:
            raise InvalidStatusTransitionError(self.status, PostStatus.REVISION_PENDING)
        self.status = PostStatus.REVISION_PENDING
        self.error_message = ""

    def was_previously_published(self) -> bool:
        """True if this post has been published before (has entry_id and URL)."""
        return bool(self.entry_id) and bool(self.published_url)

    def mark_hold(self, reason: str = "") -> None:
        """PENDING → HOLD. 중복 키워드 등 발행 보류 처리."""
        if self.status != PostStatus.PENDING:
            raise InvalidStatusTransitionError(self.status, PostStatus.HOLD)
        self.status = PostStatus.HOLD
        if reason:
            self.error_message = reason[:200]

    def release_hold(self) -> None:
        """HOLD → PENDING. 관리자가 보류 사유를 확인하고 발행 후보로 되돌릴 때."""
        if self.status != PostStatus.HOLD:
            raise InvalidStatusTransitionError(self.status, PostStatus.PENDING)
        self.status = PostStatus.PENDING
        self.error_message = ""

    def reset_for_regeneration(self) -> None:
        """PENDING·HOLD·FAILED → WAITING. 대시보드 '다시 생성' — n8n이 같은 키워드로 다시 쓴다.

        발행된 적 있는 글은 거부한다. 새 글로 다시 발행되면 중복 글이 생긴다.
        """
        allowed = (PostStatus.PENDING, PostStatus.HOLD, PostStatus.FAILED)
        if self.status not in allowed or self.published_url or self.entry_id:
            raise InvalidStatusTransitionError(self.status, PostStatus.WAITING)
        self.status = PostStatus.WAITING
        self.error_message = ""
        self.verified_body_hash = ""  # n8n이 새 본문과 새 점수를 쓴다
        self.approved_body_hash = ""

    def publish_tags(self, max_tags: int = 5) -> list[str]:
        """발행에 쓸 태그. n8n이 tags를 빠뜨리면 태그 없이 발행되던 문제 때문에,
        시트 태그가 비면 키워드 + 내부 링크 키워드로 대신한다(시트 태그는 그대로)."""
        if self.content is None:
            return []
        sheet_tags = self.content.tag_list()
        if sheet_tags:
            return sheet_tags
        seen: set[str] = set()
        tags: list[str] = []
        for raw in [self.keyword, *self.content.internal_keyword_list()]:
            tag = (raw or "").strip()
            if tag and tag.lower() not in seen:
                seen.add(tag.lower())
                tags.append(tag)
        return tags[:max_tags]

    def publish_blockers(self, strict_placeholders: bool = False) -> list[str]:
        """새 글 발행을 막는 사유(비면 발행 가능). 자동·수동 발행과 대시보드 표시가 같이 쓴다.

        길이는 블로그에 보이는 글자만 센다(사진 표시·예전 '직접 해 보니' 표시 줄 제외, #28).
        두 블로그 모두 발행대기 글의 명시적인 자동 검증 실패를 막는다.
        """
        reasons: list[str] = []
        if self.status != PostStatus.PENDING:
            reasons.append(f"발행대기 상태가 아님 (현재: {self.status.value})")
        reasons += self._content_blockers(strict_placeholders)
        # 네이버 상세에서는 발행대기가 아닌 글에도 기존처럼 검증 실패 사유를 표시한다.
        if self.status == PostStatus.PENDING or strict_placeholders:
            failure = self.verification_failure_blocker()
            if failure:
                reasons.append(failure)
        visible = strip_experience_placeholder(strip_photo_markers(self._body()))
        if visible.strip() and len(visible) < MIN_CONTENT_LENGTH:
            reasons.append(f"본문 {len(visible)}자 < 최소 {MIN_CONTENT_LENGTH}자")
        if self.quality_score < MIN_QUALITY_SCORE:
            reasons.append(f"품질 점수 {self.quality_score} < {MIN_QUALITY_SCORE}")
        return reasons

    def _content_blockers(self, strict_placeholders: bool = False) -> list[str]:
        """새 발행·수정 발행 모두에 적용하는 본문 규칙.

        strict_placeholders: 사진 표시가 아닌 [[…]] 자리표시가 남으면 막는다 — 네이버만(#28).
        티스토리 IT 글은 [[1]]·코드 같은 진짜 표기가 많아 넣지 않는다.
        """
        body = self._body()
        reasons: list[str] = []
        visible = strip_experience_placeholder(strip_photo_markers(body))
        if not visible.strip():
            reasons.append("본문 없음")
        leftovers = leftover_placeholders(visible) if strict_placeholders else []
        if leftovers:
            reasons.append(f"자리표시가 본문에 남음: {', '.join(leftovers[:3])}")
        if self.verification_stale():
            reasons.append("본문이 바뀌어 재검증 필요 (검수 승인 또는 다시 생성)")
        return reasons

    def _body(self) -> str:
        return (self.content.body_markdown or "") if self.content else ""

    def is_publishable(self) -> bool:
        return not self.publish_blockers()

    def may_be_on_blog(self) -> bool:
        """블로그에 올라가 있거나 올라갔을 수 있는 글 — 같은 키워드를 또 발행하면 중복."""
        return (
            self.status in _ON_BLOG_STATUSES
            or bool(self.published_url or self.entry_id)
            or self.is_publish_unconfirmed()
        )

    def mark_publish_unconfirmed(self, detail: str) -> None:
        """발행을 시도했지만 결과를 모른다 — 발행실패로 두고 관리자 확인을 요구한다."""
        self.status = PostStatus.FAILED
        self.error_message = f"{PUBLISH_UNCONFIRMED}: {detail}"[:200]

    def is_publish_unconfirmed(self) -> bool:
        return self.status == PostStatus.FAILED and PUBLISH_UNCONFIRMED in self.error_message

    def mark_revision_pending(self, reason: str = "") -> None:
        """PUBLISHED → REVISION_PENDING. reason을 error_message에 저장."""
        if self.status != PostStatus.PUBLISHED:
            raise InvalidStatusTransitionError(self.status, PostStatus.REVISION_PENDING)
        self.status = PostStatus.REVISION_PENDING
        self.error_message = reason[:200] if reason else ""

    def mark_revising(self) -> None:
        """REVISION_PENDING → REVISING."""
        if self.status != PostStatus.REVISION_PENDING:
            raise InvalidStatusTransitionError(self.status, PostStatus.REVISING)
        self.status = PostStatus.REVISING

    def mark_revised(self, url: str) -> None:
        """REVISING → PUBLISHED. 최초 발행일은 그대로 두고 수정 시각·횟수를 따로 남긴다
        (발행일을 바꾸면 수정이 '오늘 발행'으로 세어져 일일 한도를 먹는다)."""
        if self.status != PostStatus.REVISING:
            raise InvalidStatusTransitionError(self.status, PostStatus.PUBLISHED)
        self.status = PostStatus.PUBLISHED
        self.published_url = url
        self.revised_at = datetime.now()
        self.revision_count += 1

    def record_verification_baseline(self) -> None:
        """편집 직전에 부른다: 지문이 아직 없으면 지금 본문(n8n이 검증한 본문)을 기준으로 삼는다."""
        if not self.verified_body_hash and self._body().strip():
            self.verified_body_hash = body_fingerprint(self._body())

    def approve_current_body(self) -> None:
        """관리자 수동 승인 — 지금 본문에만 유효하다. 점수는 바꾸지 않는다."""
        self.approved_body_hash = body_fingerprint(self._body())

    def verification_failure_blocker(self) -> str:
        """자동 검증 실패는 같은 본문에 대한 관리자 승인으로 해제한다."""
        if self.verification_failure and self.approved_body_hash != body_fingerprint(self._body()):
            return f"자동 검증 실패: {self.verification_failure}"
        return ""

    def verification_stale(self) -> bool:
        if not self.verified_body_hash:
            return False
        current = body_fingerprint(self._body())
        return current not in (self.verified_body_hash, self.approved_body_hash)

    def reset_revising_to_revision_pending(self) -> None:
        """Ghost recovery: REVISING → REVISION_PENDING."""
        if self.status != PostStatus.REVISING:
            return
        self.status = PostStatus.REVISION_PENDING
        self.error_message = "이전 실행 중단으로 자동 복구됨"

    def revision_blockers(self, strict_placeholders: bool = False) -> list[str]:
        """수정 발행을 막는 사유. 본문 규칙은 새 발행과 같고, 길이·품질 점수는 보지 않는다
        (이미 올라간 예전 글은 점수 칸이 비어 있어 자동 수정이 모두 막힌다)."""
        reasons: list[str] = []
        if self.status != PostStatus.REVISION_PENDING:
            reasons.append(f"수정대기 상태가 아님 (현재: {self.status.value})")
        if not self.entry_id:
            reasons.append("글 번호 없음")
        return reasons + self._content_blockers(strict_placeholders)

    def is_revisable(self) -> bool:
        return not self.revision_blockers()
