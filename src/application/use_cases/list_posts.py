"""ListPostsUseCase — 관리자 대시보드용 게시물 목록/상세 조회 (읽기 전용)."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable

from src.application.use_cases.edit_post import EDITABLE_STATUSES
from src.application.use_cases.publish_selected_post import publish_blockers
from src.domain.entities.post import Post
from src.domain.ports.post_repository import PostRepository
from src.domain.services.ai_tell import find_ai_tells
from src.domain.services.experience_note import experience_questions
from src.domain.services.photo_markers import SCENE_COMMENT
from src.domain.services.photo_policy import allows_ai_photos, allows_doc_captures
from src.domain.value_objects.post_status import PostStatus

RECENT_PUBLISHED = 5


@dataclass(frozen=True)
class PostQuery:
    status: PostStatus | None = None
    search: str = ""
    page: int = 1  # 1부터. 범위를 벗어나면 가까운 쪽으로
    per_page: int = 0  # 0이면 전부
    hidden: frozenset[PostStatus] = frozenset()  # 목록·matched에서 뺄 상태(집계 타일은 그대로)


@dataclass(frozen=True)
class PostSummary:
    row_index: int
    keyword: str
    status: PostStatus
    title: str
    category: str
    body_length: int
    quality_score: int
    published_url: str
    published_at: str
    error_message: str
    meta_description: str
    blockers: tuple[str, ...]
    body_markdown: str = ""
    tags: str = ""
    needs_approval: bool = False  # 검증 뒤 본문이 바뀜 — '검수 승인' 버튼 표시
    verification_note: str = ""  # 검증 LLM 의견 — 65점이면 무엇을 고칠지
    reference_urls: tuple[str, ...] = ()  # 참고자료(시트 O열) — 공식 문서 캡처가 여는 주소
    content_type: str = ""  # 시트 D열 — 템빨 글은 AI 사진 없이 발행(미리보기도 같게)
    auto_publish_approved_at: str = ""  # 자동 발행 승인 시각(#16) — 비면 미승인·무효

    @property
    def ai_photos(self) -> bool:
        return allows_ai_photos(self.content_type)

    @property
    def doc_captures(self) -> bool:
        return allows_doc_captures(self.content_type)

    @property
    def keyword_count(self) -> int:
        """글 전체(소제목 포함)의 키워드 횟수 — 네이버 구조 검사와 같은 셈. 사진 설명은 뺀다."""
        needle = self.keyword.strip().lower()
        return SCENE_COMMENT.sub("", self.body_markdown).lower().count(needle) if needle else 0

    @property
    def ai_tells(self) -> tuple[str, ...]:
        """본문의 AI 티 — 상세 화면에서만 쓰므로 목록 조회 때는 계산하지 않는다."""
        return find_ai_tells(self.body_markdown)

    @property
    def experience_questions(self) -> tuple[str, ...]:
        """'직접 해 보니' 자리의 확인 질문 — 비면 빠른 입력을 보이지 않는다."""
        return tuple(experience_questions(self.body_markdown))

    @property
    def can_publish(self) -> bool:
        return not self.blockers

    @property
    def can_edit(self) -> bool:
        return self.status in EDITABLE_STATUSES

    @property
    def can_restore(self) -> bool:
        return self.status in (PostStatus.FAILED, PostStatus.HOLD)

    @property
    def can_regenerate(self) -> bool:
        statuses = (PostStatus.PENDING, PostStatus.HOLD, PostStatus.FAILED)
        return self.status in statuses and not self.published_url

    @property
    def auto_publish_approved(self) -> bool:
        return bool(self.auto_publish_approved_at)

    @property
    def can_archive(self) -> bool:
        return self.status == PostStatus.PENDING


@dataclass(frozen=True)
class PostPage:
    items: tuple[PostSummary, ...]
    counts: dict[PostStatus, int] = field(default_factory=dict)
    total: int = 0
    published_today: int = 0
    recent_published: tuple[PostSummary, ...] = ()  # 필터와 무관하게 최신 발행 순
    matched: int = 0  # 필터·검색에 맞는 글 수(쪽 나누기 전)
    page: int = 1
    pages: int = 1


def summarize(post: Post) -> PostSummary:
    content = post.content
    return PostSummary(
        row_index=post.row_index,
        keyword=post.keyword,
        status=post.status,
        title=content.title_or_fallback(post.keyword) if content else post.keyword,
        category=post.category,
        body_length=len(content.body_markdown or "") if content else 0,
        quality_score=post.quality_score,
        published_url=post.published_url,
        published_at=post.published_at.strftime("%Y.%m.%d %H:%M") if post.published_at else "",
        error_message=post.error_message,
        meta_description=content.meta_description if content else "",
        blockers=tuple(publish_blockers(post)),
        body_markdown=(content.body_markdown or "") if content else "",
        tags=content.tags if content else "",
        needs_approval=post.status in EDITABLE_STATUSES and post.verification_stale(),
        verification_note=post.verification_note,
        reference_urls=tuple(content.reference_urls()) if content else (),
        content_type=post.content_type,
        auto_publish_approved_at=_approved_at_label(post),
    )


def _approved_at_label(post: Post) -> str:
    """유효한 자동 발행 승인만 시각으로 — 본문이 바뀐 승인은 화면에서도 승인으로 보이지 않게."""
    at = post.auto_publish_approved_at() if post.is_auto_publish_approved() else None
    return at.strftime("%m.%d %H:%M") if at else ""


def _matches(post: Post, query: PostQuery) -> bool:
    if query.status is not None and post.status != query.status:
        return False
    needle = query.search.strip().lower()
    if not needle:
        return True
    title = (post.content.title or "") if post.content else ""
    return needle in post.keyword.lower() or needle in title.lower()


def _page_slice(matched: list[Post], query: PostQuery) -> tuple[list[Post], int, int]:
    """(이 쪽의 글, 쪽 번호, 전체 쪽 수). per_page가 0이면 한 쪽에 전부."""
    if query.per_page <= 0:
        return matched, 1, 1
    pages = max(1, -(-len(matched) // query.per_page))
    page = min(max(1, query.page), pages)
    start = (page - 1) * query.per_page
    return matched[start:start + query.per_page], page, pages


class ListPostsUseCase:
    """목록(execute)은 snapshot에서, 단건(get)은 늘 저장소에서 읽는다.

    snapshot은 대시보드가 시트 읽기를 잠깐 들고 있는 캐시다 — 목록은 몇십 초 늦어도 되지만
    상세 화면과 발행 판단은 최신 시트를 봐야 한다.
    """

    def __init__(self, repo: PostRepository, snapshot: Callable[[], list[Post]] | None = None):
        self._repo = repo
        self._snapshot = snapshot or repo.find_all

    def execute(self, query: PostQuery) -> PostPage:
        posts = self._snapshot()
        counts = Counter(p.status for p in posts)
        # 시트 아래 행이 나중에 등록된 글 — 최신순
        matched = sorted(
            (p for p in posts if p.status not in query.hidden and _matches(p, query)),
            key=lambda p: p.row_index, reverse=True,
        )
        shown, page_no, pages = _page_slice(matched, query)
        items = tuple(summarize(p) for p in shown)  # 요약(발행 가능 판단)은 이 쪽만
        published = sorted(
            (p for p in posts if p.status == PostStatus.PUBLISHED and p.published_at),
            key=lambda p: p.published_at or datetime.min, reverse=True,
        )
        today = date.today()
        return PostPage(
            items=items, counts=dict(counts), total=len(posts),
            published_today=sum(
                1 for p in published if p.published_at and p.published_at.date() == today
            ),
            recent_published=tuple(summarize(p) for p in published[:RECENT_PUBLISHED]),
            matched=len(matched), page=page_no, pages=pages,
        )

    def get(self, row_index: int) -> PostSummary | None:
        post = next((p for p in self._repo.find_all() if p.row_index == row_index), None)
        return summarize(post) if post else None
