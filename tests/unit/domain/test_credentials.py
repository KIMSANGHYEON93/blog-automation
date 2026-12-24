"""Credentials value object tests."""
from src.domain.value_objects.credentials import Credentials


class TestCredentials:
    def test_create_with_all_fields(self):
        c = Credentials(kakao_id="test@test.com", kakao_pw="pw", tistory_blog="myblog")
        assert c.kakao_id == "test@test.com"
        assert c.kakao_pw == "pw"
        assert c.tistory_blog == "myblog"
