"""PublishPolicy domain service tests."""
from src.domain.entities.post import Post
from src.domain.services.publish_policy import PublishPolicy
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus


def _make_publishable_post(idx: int) -> Post:
    return Post(
        row_index=idx,
        keyword=f"keyword_{idx}",
        content=PostContent(title=f"Title {idx}", body_markdown="x" * 3000),
        quality_score=80,
    )


def _make_unpublishable_post(idx: int) -> Post:
    return Post(row_index=idx, keyword=f"keyword_{idx}")


class TestPublishPolicy:
    def test_filter_publishable_returns_only_eligible(self):
        policy = PublishPolicy(max_posts=5)
        posts = [
            _make_publishable_post(1),
            _make_unpublishable_post(2),
            _make_publishable_post(3),
        ]
        result = policy.filter_publishable(posts)
        assert len(result) == 2
        assert result[0].row_index == 1
        assert result[1].row_index == 3

    def test_filter_respects_max_posts(self):
        policy = PublishPolicy(max_posts=2)
        posts = [_make_publishable_post(i) for i in range(5)]
        result = policy.filter_publishable(posts)
        assert len(result) == 2

    def test_filter_empty_list(self):
        policy = PublishPolicy()
        assert policy.filter_publishable([]) == []

    def test_should_continue_under_threshold(self):
        policy = PublishPolicy()
        assert policy.should_continue_after_failure(0) is True
        assert policy.should_continue_after_failure(2) is True

    def test_should_stop_at_threshold(self):
        policy = PublishPolicy()
        assert policy.should_continue_after_failure(3) is False
        assert policy.should_continue_after_failure(5) is False



def test_확정_키워드는_블로그에_확실히_있는_글만():
    """재리뷰 N1: 발행중·결과 불명은 일시 상태라 보관 근거로 쓰지 않는다."""
    from src.domain.services.publish_policy import confirmed_keywords

    def mk(row, status, kw):
        return Post(row_index=row, keyword=kw, status=status)

    posts = [mk(1, PostStatus.PUBLISHED, "가"), mk(2, PostStatus.PUBLISHING, "나"),
             mk(3, PostStatus.REVISION_PENDING, "다"), mk(4, PostStatus.REVISING, "라"),
             mk(5, PostStatus.PENDING, "마")]
    assert confirmed_keywords(posts) == {1: "가", 3: "다", 4: "라"}
