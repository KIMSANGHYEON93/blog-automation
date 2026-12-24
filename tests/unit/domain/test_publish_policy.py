"""PublishPolicy domain service tests."""
from src.domain.entities.post import Post
from src.domain.services.publish_policy import PublishPolicy
from src.domain.value_objects.post_status import PostStatus


class TestPublishPolicy:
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
