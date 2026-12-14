"""EditPostUseCase — 관리자가 발행 전 글을 고치고, 실패·보류 글을 발행대기로 되돌린다."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime

from src.application.services.photo_gate import PhotoGate
from src.domain.entities.post import Post
from src.domain.exceptions import AutoPublishNotAllowedError, InvalidStatusTransitionError
from src.domain.ports.post_repository import PostRepository
from src.domain.services.experience_note import (
    ExperienceInputError,
    ExperienceResult,
    compose_experience_paragraph,
    experience_questions,
    fill_experience,
)
from src.domain.services.photo_markers import insert_photo_marker
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus

# 발행·수정 중인 글은 막는다. 발행된 글은 고치면 수정대기가 되어 '수정 발행'을 기다린다
# (시트만 고친 채 두면 블로그 글과 어긋난다)
EDITABLE_STATUSES = frozenset({
    PostStatus.PENDING, PostStatus.HOLD, PostStatus.FAILED,
    PostStatus.PUBLISHED, PostStatus.REVISION_PENDING,
})


# 공식 문서 캡처는 글 하나에 2장까지 — 더 넣으면 사진이 본문을 덮는다
MAX_DOC_CAPTURES = 2


class PostNotEditableError(Exception):
    pass


class DocCaptureNotAllowedError(Exception):
    """템빨 글처럼 공식 문서 캡처가 금지된 유형(photo_policy)."""


class AutoPublishNotSavedError(Exception):
    """자동 발행 승인을 썼지만 다시 읽으니 없다 — 시트에 AN열(발행승인지문)이 없을 때(#16)."""

    def __init__(self) -> None:
        super().__init__(
            "승인을 저장하지 못했습니다 — 시트 naver_calendar 탭에 AN열 '발행승인지문' 머리글이 "
            "없습니다. AN1에 머리글을 추가한 뒤 다시 승인하세요."
        )


class EditPostUseCase:
    def __init__(self, repo: PostRepository, photo_gate: PhotoGate | None = None):
        self._repo = repo
        self._photo_gate = photo_gate  # 네이버(#20): 사진 점검이 끝나야 자동 발행 승인

    def edit(self, row_index: int, *, title: str, body: str, tags: str, category: str) -> Post:
        post = self._find(row_index)
        if post is None or post.status not in EDITABLE_STATUSES:
            raise PostNotEditableError(f"{row_index}행은 편집할 수 없는 상태입니다")
        # 브라우저 textarea는 \r\n을 보낸다 — 줄 단위 표시([[사진:…]])를 알아보도록 \n으로 통일
        body = body.replace("\r\n", "\n")
        # 품질 점수는 n8n이 검증한 본문의 것이다 — 그 본문 지문을 남겨 두면, 바뀐 본문은
        # 재검증(다시 생성)이나 관리자 승인 전까지 발행이 막힌다(Post.verification_stale)
        post.record_verification_baseline()
        post.content = replace(
            post.content or PostContent(), title=title, body_markdown=body, tags=tags,
        )
        post.category = category
        self._repo.save_content(post)
        if post.status == PostStatus.PUBLISHED:
            post.mark_revision_pending("대시보드에서 수정 — 수정 발행 대기")
        self._repo.save(post)  # 상태·검증 지문
        return post

    def approve(self, row_index: int) -> Post:
        """관리자 검수 승인 — 바뀐 본문을 사람이 확인했다는 명시적 기록. 점수는 그대로."""
        post = self._find(row_index)
        if post is None or post.status not in EDITABLE_STATUSES or post.content is None:
            raise PostNotEditableError(f"{row_index}행은 승인할 수 없는 상태입니다")
        post.approve_current_body()
        self._repo.save(post)
        return post

    def approve_auto_publish(self, row_index: int, now: datetime) -> Post:
        """'자동 발행 승인'(#16). 발행 불가 사유가 있으면 AutoPublishNotAllowedError(저장 안 함).

        시트 격자에 AN열이 없으면 저장소가 그 열 쓰기를 조용히 건너뛴다 — 다시 읽어 실제로
        기록됐는지 확인하고, 없으면 AutoPublishNotSavedError로 알린다.
        """
        post = self._find(row_index) if self._photo_gate is not None else None
        if post is not None and self._photo_gate is not None:
            photo_blockers = self._photo_gate.blockers(post)
            if photo_blockers:
                raise AutoPublishNotAllowedError(post.publish_blockers() + photo_blockers)
        self._transition(row_index, lambda post: post.approve_for_auto_publish(now))
        saved = self._find(row_index)
        if saved is None or not saved.is_auto_publish_approved():
            raise AutoPublishNotSavedError()
        return saved

    def revoke_auto_publish(self, row_index: int) -> Post:
        return self._transition(row_index, lambda post: post.revoke_auto_publish())

    def add_photo(self, row_index: int, filename: str) -> Post:
        """올린 사진 표시를 본문에 넣는다. 저장 규칙(상태 검사·수정대기 전환)은 edit와 같다."""
        post = self._find(row_index)
        if post is None or post.content is None:
            raise PostNotEditableError(f"{row_index}행은 편집할 수 없는 상태입니다")
        return self.edit(
            row_index, title=post.content.title or "", tags=post.content.tags,
            body=insert_photo_marker(post.content.body_markdown or "", filename),
            category=post.category,
        )

    def preview_experience(
        self, row_index: int, result: ExperienceResult | None, answers: Sequence[str], memo: str,
    ) -> str:
        """빠른 입력으로 조립될 경험 문단(저장 안 함). 입력이 모자라면 ExperienceInputError."""
        return self._compose_experience(self._editable(row_index), result, answers, memo)

    def fill_experience(
        self, row_index: int, result: ExperienceResult | None, answers: Sequence[str], memo: str,
    ) -> Post:
        """'직접 해 보니' 자리를 조립한 문단으로 바꿔 저장한다.

        검증 뒤 본문을 고친 적이 없으면 바뀐 곳은 사람이 입력한 경험뿐이므로 그 본문을 승인해
        둔다(검수 승인을 또 요구하지 않는다). 이미 재검증이 필요한 글은 그대로 둔다.
        """
        post = self._editable(row_index)
        paragraph = self._compose_experience(post, result, answers, memo)
        content = post.content or PostContent()
        body = fill_experience(content.body_markdown or "", paragraph)
        post.record_verification_baseline()
        was_fresh = not post.verification_stale()
        updated = self.edit(row_index, title=content.title or "", body=body,
                            tags=content.tags, category=post.category)
        if was_fresh:
            updated.approve_current_body()
            self._repo.save(updated)
        return updated

    def _compose_experience(
        self, post: Post, result: ExperienceResult | None, answers: Sequence[str], memo: str,
    ) -> str:
        body = post.content.body_markdown if post.content else ""
        questions = experience_questions(body or "")
        if not questions:
            raise ExperienceInputError("이미 채워졌거나 '직접 해 보니' 표시가 없습니다")
        if len(answers) != len(questions):
            raise ExperienceInputError("질문이 바뀌었습니다 — 화면을 새로 고친 뒤 다시 입력하세요")
        return compose_experience_paragraph(result, list(zip(questions, answers)), memo)

    def _editable(self, row_index: int) -> Post:
        post = self._find(row_index)
        if post is None or post.status not in EDITABLE_STATUSES or post.content is None:
            raise PostNotEditableError(f"{row_index}행은 편집할 수 없는 상태입니다")
        return post

    def capture_targets(self, row_index: int, extra_urls: Sequence[str] = ()) -> list[str]:
        """캡처할 주소: 직접 넣은 주소 먼저, 다음 참고자료(시트 O열) — 중복 없이 최대 2개."""
        post = self._find(row_index)
        if post is not None and not post.allows_doc_captures:
            raise DocCaptureNotAllowedError(
                f"{row_index}행은 공식 문서 캡처를 쓸 수 없는 유형입니다"
            )
        refs = post.content.reference_urls() if post and post.content else []
        return list(dict.fromkeys([*extra_urls, *refs]))[:MAX_DOC_CAPTURES]

    def add_doc_captures(
        self, row_index: int, capture: Callable[[list[str]], list[tuple[str, str]]], today: str,
        extra_urls: Sequence[str] = (),
    ) -> int:
        """참고자료의 공식 문서를 앞에서 MAX_DOC_CAPTURES개까지 캡처해 출처와 함께 넣는다.

        capture는 열리지 않거나 다른 사이트로 넘어가는 주소를 빼고 (주소, 파일) 목록을 돌려준다.
        """
        post = self._find(row_index)
        if post is None or post.content is None:
            raise PostNotEditableError(f"{row_index}행은 편집할 수 없는 상태입니다")
        urls = self.capture_targets(row_index, extra_urls)  # 금지 유형이면 여기서 막힌다
        captured = capture(urls) if urls else []
        if not captured:
            return 0
        body = post.content.body_markdown or ""
        for url, filename in captured:
            body = insert_photo_marker(body, filename, caption=f"출처: {url} (캡처 {today})")
        self.edit(row_index, title=post.content.title or "", body=body,
                  tags=post.content.tags, category=post.category)
        return len(captured)

    def restore(self, row_index: int) -> Post:
        post = self._find(row_index)
        if post is None:
            raise PostNotEditableError(f"{row_index}행이 없습니다")
        if post.status == PostStatus.FAILED and post.was_previously_published():
            post.reset_failed_to_revision_pending()  # 발행대기로 돌리면 새 글로 중복 발행된다
        elif post.status == PostStatus.FAILED:
            post.reset_failed_to_pending()
        elif post.status == PostStatus.HOLD:
            post.release_hold()
        else:
            raise InvalidStatusTransitionError(post.status, PostStatus.PENDING)
        self._repo.save(post)
        return post

    def regenerate(self, row_index: int) -> Post:
        """미발행 글을 대기로 돌린다. 다음 '지금 생성'이 같은 키워드로 내용을 덮어쓴다."""
        return self._transition(row_index, lambda post: post.reset_for_regeneration())

    def archive(self, row_index: int) -> Post:
        """발행대기 글을 보류로 빼 둔다. 시트 행은 남고 '되돌리기'로 다시 살린다."""
        return self._transition(row_index, lambda post: post.mark_hold("대시보드에서 보관"))

    def _transition(self, row_index: int, change: Callable[[Post], None]) -> Post:
        post = self._find(row_index)
        if post is None:
            raise PostNotEditableError(f"{row_index}행이 없습니다")
        change(post)
        self._repo.save(post)
        return post

    def _find(self, row_index: int) -> Post | None:
        return next((p for p in self._repo.find_all() if p.row_index == row_index), None)
