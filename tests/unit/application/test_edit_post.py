"""EditPostUseCase — 대시보드 게시물 편집과 상태 복구."""
import pytest

from src.application.use_cases.edit_post import (
    DocCaptureNotAllowedError,
    EditPostUseCase,
    PostNotEditableError,
)
from src.domain.entities.post import Post
from src.domain.exceptions import InvalidStatusTransitionError
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository


def _repo(status=PostStatus.PENDING):
    post = Post(
        row_index=5, keyword="감마", status=status, category="TechNova", quality_score=92,
        content=PostContent(title="옛 제목", body_markdown="옛 본문", tags="a, b",
                            meta_description="요약"),
    )
    return InMemoryPostRepository([post])


def _get(repo, row=5):
    return next(p for p in repo.find_all() if p.row_index == row)


def test_제목_본문_태그_카테고리를_고친다():
    repo = _repo()
    EditPostUseCase(repo).edit(5, title="새 제목", body="새 본문", tags="x, y", category="꿀팁")
    post = _get(repo)
    assert (post.content.title, post.content.body_markdown, post.content.tags) == (
        "새 제목", "새 본문", "x, y",
    )
    assert post.category == "꿀팁"
    assert post.content.meta_description == "요약"  # 폼에 없는 필드는 그대로
    assert post.status == PostStatus.PENDING


@pytest.mark.parametrize("status", [PostStatus.HOLD, PostStatus.FAILED])
def test_보류와_실패_글도_고칠_수_있다(status):
    repo = _repo(status)
    EditPostUseCase(repo).edit(5, title="t", body="b", tags="", category="")
    assert _get(repo).content.title == "t"


@pytest.mark.parametrize("status", [PostStatus.PUBLISHING, PostStatus.REVISING])
def test_발행_중이거나_수정_중인_글은_고칠_수_없다(status):
    repo = _repo(status)
    with pytest.raises(PostNotEditableError):
        EditPostUseCase(repo).edit(5, title="t", body="b", tags="", category="")
    assert _get(repo).content.title == "옛 제목"


def test_브라우저가_보낸_CRLF_줄바꿈은_LF로_저장한다():
    # 아이폰 textarea는 \r\n을 보낸다 — 그대로 두면 [[사진:…]] 줄을 못 알아본다(2026-10-06)
    repo = _repo()
    EditPostUseCase(repo).edit(5, title="t", body="가.\r\n\r\n[[사진:a1.jpg]]\r\n", tags="",
                               category="c")
    assert _get(repo).content.body_markdown == "가.\n\n[[사진:a1.jpg]]\n"


def test_사진을_올리면_본문에_표시를_넣는다():
    repo = _repo()
    EditPostUseCase(repo).add_photo(5, "a1.jpg")
    post = _get(repo)
    assert post.content.body_markdown == "옛 본문\n\n[[사진:a1.jpg]]"
    assert post.content.title == "옛 제목"  # 다른 필드는 그대로


def test_발행된_글에_사진을_올리면_수정대기가_된다():
    repo = _repo(PostStatus.PUBLISHED)
    EditPostUseCase(repo).add_photo(5, "a1.jpg")
    assert _get(repo).status == PostStatus.REVISION_PENDING


def test_발행된_글을_고치면_수정대기가_된다():
    # 시트만 고치면 블로그 글과 어긋난다 — 수정대기로 돌려 '수정 발행'을 기다린다
    repo = _repo(PostStatus.PUBLISHED)
    EditPostUseCase(repo).edit(5, title="새 제목", body="b", tags="", category="꿀팁")
    post = _get(repo)
    assert post.status == PostStatus.REVISION_PENDING
    assert (post.content.title, post.category) == ("새 제목", "꿀팁")


def test_수정대기_글은_다시_고쳐도_수정대기():
    repo = _repo(PostStatus.REVISION_PENDING)
    EditPostUseCase(repo).edit(5, title="t", body="b", tags="", category="")
    assert _get(repo).status == PostStatus.REVISION_PENDING


def test_발행했던_글의_실패는_수정대기로_되돌린다():
    # 발행대기로 되돌리면 새 글로 한 번 더 발행돼 중복 글이 생긴다
    repo = _repo(PostStatus.FAILED)
    post = _get(repo)
    post.published_url, post.entry_id = "https://blog.naver.com/b/1", "1"
    EditPostUseCase(repo).restore(5)
    assert _get(repo).status == PostStatus.REVISION_PENDING


def test_없는_행은_편집_불가():
    with pytest.raises(PostNotEditableError):
        EditPostUseCase(_repo()).edit(99, title="t", body="b", tags="", category="")


@pytest.mark.parametrize("status", [PostStatus.FAILED, PostStatus.HOLD])
def test_실패와_보류는_발행대기로_되돌린다(status):
    repo = _repo(status)
    EditPostUseCase(repo).restore(5)
    assert _get(repo).status == PostStatus.PENDING


def test_발행대기는_되돌릴_게_없다():
    with pytest.raises(InvalidStatusTransitionError):
        EditPostUseCase(_repo()).restore(5)


@pytest.mark.parametrize("status", [PostStatus.PENDING, PostStatus.HOLD, PostStatus.FAILED])
def test_발행_전_글은_다시_생성하도록_대기로_돌린다(status):
    repo = _repo(status)
    EditPostUseCase(repo).regenerate(5)
    assert _get(repo).status == PostStatus.WAITING


def test_발행된_적_있는_글은_다시_생성하지_않는다():
    # 대기로 돌리면 n8n이 새 글을 만들고 또 발행돼 중복 글이 생긴다
    repo = _repo(PostStatus.FAILED)
    _get(repo).published_url = "https://blog.naver.com/b/1"
    with pytest.raises(InvalidStatusTransitionError):
        EditPostUseCase(repo).regenerate(5)
    with pytest.raises(InvalidStatusTransitionError):
        EditPostUseCase(_repo(PostStatus.PUBLISHED)).regenerate(5)


def test_발행대기는_보관하면_보류():
    repo = _repo()
    EditPostUseCase(repo).archive(5)
    assert _get(repo).status == PostStatus.HOLD
    with pytest.raises(InvalidStatusTransitionError):
        EditPostUseCase(repo).archive(5)


def test_공식_문서_캡처를_출처와_함께_넣는다():
    repo = _repo()
    post = _get(repo)
    post.content = PostContent(title="t", body_markdown="본문", references='["https://a.com/doc","https://b.com","https://c.com"]')
    seen: list[list[str]] = []

    def capture(urls):
        seen.append(urls)
        return [("https://a.com/doc", "a.jpg")]  # b.com은 열리지 않아 빠졌다

    added = EditPostUseCase(repo).add_doc_captures(5, capture, today="2026-10-08")
    assert added == 1
    assert seen == [["https://a.com/doc", "https://b.com"]]  # 최대 2개만 시도
    assert _get(repo).content.body_markdown == (
        "본문\n\n[[사진:a.jpg]]\n\n출처: https://a.com/doc (캡처 2026-10-08)"
    )


def test_캡처할_참고자료가_없으면_본문을_바꾸지_않는다():
    repo = _repo()
    added = EditPostUseCase(repo).add_doc_captures(5, lambda urls: [], today="2026-10-08")
    assert added == 0
    assert _get(repo).content.body_markdown == "옛 본문"


def test_직접_넣은_주소를_참고자료보다_먼저_캡처한다():
    repo = _repo()
    post = _get(repo)
    post.content = PostContent(title="t", body_markdown="본문",
                               references='["https://a.com/doc","https://b.com"]')
    seen: list[list[str]] = []
    EditPostUseCase(repo).add_doc_captures(
        5, lambda urls: seen.append(urls) or [], today="2026-10-14",
        extra_urls=["https://x.com/help", "https://a.com/doc"],
    )
    assert seen == [["https://x.com/help", "https://a.com/doc"]]  # 중복 없이 최대 2개
    assert EditPostUseCase(repo).capture_targets(5) == ["https://a.com/doc", "https://b.com"]


def test_템빨_글은_공식_문서_캡처를_거부하고_본문을_바꾸지_않는다():
    repo = _repo()
    post = _get(repo)
    post.content_type = "템빨"
    post.content = PostContent(title="t", body_markdown="본문",
                               references='["https://temppal.nexon.com/guide"]')
    seen: list[list[str]] = []
    with pytest.raises(DocCaptureNotAllowedError):
        EditPostUseCase(repo).add_doc_captures(
            5, lambda urls: seen.append(urls) or [], today="2026-12-09",
        )
    with pytest.raises(DocCaptureNotAllowedError):
        EditPostUseCase(repo).capture_targets(5)
    assert seen == []  # 브라우저로 찍지도 않는다
    assert _get(repo).content.body_markdown == "본문"


class TestAutoPublishApproval:
    """대시보드 '자동 발행 승인'(#16) — 발행 불가 사유가 있으면 거부, 점수는 그대로."""

    NOW = __import__("datetime").datetime(2026, 12, 9, 16, 30)

    def _ready_repo(self, body="## 본문\n" + "가" * 3000, score=92):
        post = Post(row_index=5, keyword="감마", status=PostStatus.PENDING, quality_score=score,
                    content=PostContent(title="t", body_markdown=body))
        return InMemoryPostRepository([post])

    def test_발행_가능한_글은_승인을_저장한다(self):
        repo = self._ready_repo()
        EditPostUseCase(repo).approve_auto_publish(5, self.NOW)
        assert _get(repo).is_auto_publish_approved()

    def test_품질_점수_미달은_거부하고_저장하지_않는다(self):
        from src.domain.exceptions import AutoPublishNotAllowedError

        repo = self._ready_repo(score=0)
        with pytest.raises(AutoPublishNotAllowedError):
            EditPostUseCase(repo).approve_auto_publish(5, self.NOW)
        assert _get(repo).auto_publish_approval == "" and _get(repo).quality_score == 0

    def test_없는_행은_편집_불가(self):
        with pytest.raises(PostNotEditableError):
            EditPostUseCase(self._ready_repo()).approve_auto_publish(9, self.NOW)

    def test_승인_취소(self):
        repo = self._ready_repo()
        use_case = EditPostUseCase(repo)
        use_case.approve_auto_publish(5, self.NOW)
        use_case.revoke_auto_publish(5)
        assert _get(repo).auto_publish_approval == ""


class _DropsApprovalRepo(InMemoryPostRepository):
    """AN열이 없는 시트처럼 — 저장해도 승인 값이 남지 않는다(다시 읽으면 빈 값)."""

    def find_all(self):
        from dataclasses import replace as copy_with

        return [copy_with(p, auto_publish_approval="") for p in super().find_all()]


def test_승인이_시트에_저장되지_않으면_거부한다():
    """qa 반려(#16): 격자가 39열이면 AN열 쓰기를 건너뛰는데 화면은 '승인했습니다'였다."""
    from datetime import datetime

    from src.application.use_cases.edit_post import AutoPublishNotSavedError

    post = Post(row_index=5, keyword="감마", status=PostStatus.PENDING, quality_score=92,
                content=PostContent(title="t", body_markdown="## 본문\n" + "가" * 3000))
    with pytest.raises(AutoPublishNotSavedError, match="발행승인지문"):
        EditPostUseCase(_DropsApprovalRepo([post])).approve_auto_publish(
            5, datetime(2026, 12, 9, 16, 30),
        )
