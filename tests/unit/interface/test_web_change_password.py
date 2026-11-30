"""대시보드 비밀번호 변경(#35) — 로그인·CSRF 필수, 현재 비밀번호 확인, 두 앱 즉시 반영.

.env는 tmp_path의 임시 파일만 쓴다. 변경하면 해시와 세션 시크릿이 함께 바뀌어
(CLI reset-password와 같다) 모든 기존 로그인이 끊기고, 바꾼 본인도 새 비밀번호로 다시 로그인한다.
"""
from __future__ import annotations

import re

import pytest
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.test import Client

from src.application.use_cases.list_posts import ListPostsUseCase
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.interface.web.app import create_app
from src.interface.web.auth import AdminAuthenticator, LoginThrottle
from src.interface.web.hub import build_hub
from src.interface.web.jobs import PublishJobRunner
from src.interface.web.password_reset import PasswordChanger

OLD = "correct horse battery"
NEW = "new staple battery 42"
SECRET = "test-secret-key-0123456789"
PATH = "/account/password"


def _env(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "DASHBOARD_ADMIN_USER=admin\n"
        f"DASHBOARD_ADMIN_PASSWORD_HASH='{generate_password_hash(OLD)}'\n"
        f"DASHBOARD_SECRET_KEY={SECRET}\n"
        "KAKAO_PW=keep-me\n"
    )
    return env


def _app(tab, authenticator, throttle, changer):
    app = create_app(
        authenticator=authenticator,
        list_posts=ListPostsUseCase(InMemoryPostRepository([])),
        job_runner=PublishJobRunner(publish=lambda row: None),
        secret_key=SECRET,
        throttle=throttle,
        hub_tab=tab,
        password_changer=changer,
    )
    app.config["TESTING"] = True
    return app


class Hub:
    """허브와 같은 조립: 인증기·로그인 제한·변경기를 두 앱이 함께 쓴다."""

    def __init__(self, tmp_path, max_attempts=3):
        self.env = _env(tmp_path)
        authenticator = AdminAuthenticator("admin", generate_password_hash(OLD))
        throttle = LoginThrottle(max_attempts=max_attempts, window_seconds=600)
        changer = PasswordChanger(self.env, authenticator)
        self.wsgi = build_hub({
            tab: _app(tab, authenticator, throttle, changer) for tab in ("naver", "tistory")
        })
        self.client = Client(self.wsgi)

    def new_client(self) -> Client:
        return Client(self.wsgi)

    @staticmethod
    def csrf(client, path):
        html = client.get(path).get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        assert match, f"CSRF 토큰 없음: {path}"
        return match.group(1)

    def login(self, client=None, prefix="/naver", password=OLD):
        client = client or self.client
        return client.post(f"{prefix}/login", data={
            "username": "admin", "password": password,
            "csrf_token": self.csrf(client, f"{prefix}/login"),
        })

    def change(self, current=OLD, new=NEW, confirm=None, prefix="/naver", client=None):
        client = client or self.client
        return client.post(f"{prefix}{PATH}", data={
            "current_password": current, "new_password": new,
            "confirm_password": new if confirm is None else confirm,
            "csrf_token": self.csrf(client, f"{prefix}{PATH}"),
        })

    def env_hash(self) -> str:
        line = next(x for x in self.env.read_text().splitlines()
                    if x.startswith("DASHBOARD_ADMIN_PASSWORD_HASH="))
        return line.split("=", 1)[1].strip("'")


@pytest.fixture
def hub(tmp_path) -> Hub:
    h = Hub(tmp_path)
    assert h.login().status_code == 302
    return h


def test_메뉴에서_비밀번호_변경_화면을_찾을_수_있다(hub):
    html = hub.client.get("/naver/").get_data(as_text=True)
    assert f'href="/naver{PATH}"' in html
    page = hub.client.get(f"/naver{PATH}").get_data(as_text=True)
    for field in ("current_password", "new_password", "confirm_password", "csrf_token"):
        assert f'name="{field}"' in page


def test_성공하면_env가_바뀌고_본인도_새_비밀번호로_다시_로그인한다(hub):
    resp = hub.change()
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/naver/login")
    login_page = hub.client.get("/naver/login").get_data(as_text=True)
    assert "비밀번호를 바꿨습니다" in login_page
    assert check_password_hash(hub.env_hash(), NEW)
    text = hub.env.read_text()
    assert "KAKAO_PW=keep-me" in text
    assert f"DASHBOARD_SECRET_KEY={SECRET}" not in text  # 세션 시크릿도 교체
    assert hub.client.get("/naver/").status_code == 302  # 본인 세션도 끊김
    assert hub.login(password=OLD).status_code == 401
    assert hub.login(password=NEW).status_code == 302


def test_두_앱_모두_재시작_없이_새_비밀번호로_인증되고_다른_세션은_끊긴다(hub):
    other = hub.new_client()
    assert hub.login(other, prefix="/tistory").status_code == 302
    assert other.get("/tistory/").status_code == 200

    assert hub.change(prefix="/naver").status_code == 302

    for prefix in ("/naver", "/tistory"):
        assert other.get(f"{prefix}/").status_code == 302  # 다른 기기 로그인도 끊김
    assert hub.login(hub.new_client(), prefix="/tistory", password=OLD).status_code == 401
    fresh = hub.new_client()
    assert hub.login(fresh, prefix="/tistory", password=NEW).status_code == 302
    assert fresh.get("/naver/").status_code == 200  # 새 시크릿으로도 두 탭 세션 공유


def test_현재_비밀번호가_틀리면_거부하고_바꾸지_않는다(hub):
    before = hub.env.read_text()
    resp = hub.change(current="wrong-password-xx")
    assert resp.status_code == 401
    assert "현재 비밀번호가 올바르지 않습니다" in resp.get_data(as_text=True)
    assert hub.env.read_text() == before
    assert hub.client.get("/naver/").status_code == 200  # 로그인은 유지


def test_새_비밀번호_확인이_다르면_거부한다(hub):
    before = hub.env.read_text()
    resp = hub.change(confirm=NEW + "x")
    assert resp.status_code == 400
    assert "새 비밀번호 확인이 일치하지 않습니다" in resp.get_data(as_text=True)
    assert hub.env.read_text() == before


def test_너무_짧은_새_비밀번호는_거부한다(hub):
    before = hub.env.read_text()
    resp = hub.change(new="short-pw")
    assert resp.status_code == 400
    assert "12자 이상" in resp.get_data(as_text=True)
    assert hub.env.read_text() == before


def test_현재와_같은_새_비밀번호는_거부한다(hub):
    before = hub.env.read_text()
    resp = hub.change(new=OLD)
    assert resp.status_code == 400
    assert "현재 비밀번호와 달라야 합니다" in resp.get_data(as_text=True)
    assert hub.env.read_text() == before


def test_CSRF_토큰이_없으면_거부한다(hub):
    before = hub.env.read_text()
    resp = hub.client.post(f"/naver{PATH}", data={
        "current_password": OLD, "new_password": NEW, "confirm_password": NEW,
    })
    assert resp.status_code == 400
    assert hub.env.read_text() == before


def test_로그인하지_않으면_로그인_화면으로(tmp_path):
    h = Hub(tmp_path)
    before = h.env.read_text()
    assert h.client.get(f"/naver{PATH}").headers["Location"].endswith("/naver/login")
    token = Hub.csrf(h.client, "/naver/login")
    resp = h.client.post(f"/naver{PATH}", data={
        "current_password": OLD, "new_password": NEW, "confirm_password": NEW, "csrf_token": token,
    })
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/naver/login")
    assert h.env.read_text() == before


def test_현재_비밀번호_실패는_로그인_제한에_함께_집계된다(hub):
    hub.change(current="guess-one-xxxxx")
    hub.change(current="guess-two-xxxxx", prefix="/tistory")
    hub.change(current="guess-three-xxx")
    before = hub.env.read_text()
    resp = hub.change()  # 맞는 비밀번호여도 차단 중
    assert resp.status_code == 429
    assert hub.env.read_text() == before
    # 같은 제한을 로그인도 쓴다
    assert hub.login(hub.new_client(), prefix="/tistory").status_code == 429


def test_로그와_응답에_비밀번호_평문이_남지_않는다(hub, caplog):
    secrets = (OLD, NEW, "wrong-current-pw1", "mismatch-confirm-9")
    with caplog.at_level("DEBUG"):
        bad = hub.change(current="wrong-current-pw1")
        mismatch = hub.change(confirm="mismatch-confirm-9")
        ok = hub.change()
    for resp in (bad, mismatch, ok):
        body = resp.get_data(as_text=True)
        assert not [s for s in secrets if s in body]
    assert not [s for s in secrets if s in caplog.text]
    assert "비밀번호 변경" in caplog.text  # 변경 사실과 실패는 남긴다


def test_env_저장에_실패하면_비밀번호를_바꾸지_않고_알린다(hub, caplog):
    hub.env.parent.chmod(0o500)  # 같은 디렉터리에 임시 파일을 못 만든다
    try:
        with caplog.at_level("ERROR"):
            resp = hub.change()
    finally:
        hub.env.parent.chmod(0o700)
    assert resp.status_code == 500
    assert "저장하지 못했습니다" in resp.get_data(as_text=True)
    assert hub.client.get("/naver/").status_code == 200  # 기존 세션·비밀번호 그대로
    assert hub.login(hub.new_client(), password=OLD).status_code == 302
    assert NEW not in caplog.text and OLD not in caplog.text


def test_변경기가_없으면_화면과_메뉴가_없다():
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(OLD)),
        list_posts=ListPostsUseCase(InMemoryPostRepository([])),
        job_runner=PublishJobRunner(publish=lambda row: None),
        secret_key=SECRET,
    )
    app.config["TESTING"] = True
    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    client.post("/login", data={"username": "admin", "password": OLD, "csrf_token": token})
    assert PATH not in client.get("/").get_data(as_text=True)
    assert client.get(PATH).status_code == 404


def test_변경기와_다른_인증기를_쓰는_앱은_만들지_않는다(tmp_path):
    own = AdminAuthenticator("admin", generate_password_hash(OLD))
    changer = PasswordChanger(_env(tmp_path), own)
    other = AdminAuthenticator("admin", generate_password_hash(OLD))
    with pytest.raises(ValueError):
        _app("naver", other, LoginThrottle(), changer)


def test_env가_UTF8이_아니면_저장_실패로_알리고_아무것도_바꾸지_않는다(hub, caplog):
    before = hub.env.read_bytes() + b"NOTE=\xff\xfe\n"  # 디코드 불가 바이트
    hub.env.write_bytes(before)
    with caplog.at_level("ERROR"):
        resp = hub.change()
    assert resp.status_code == 500
    assert "저장하지 못했습니다" in resp.get_data(as_text=True)
    assert hub.env.read_bytes() == before
    assert hub.client.get("/naver/").status_code == 200  # 세션·시크릿 그대로
    assert hub.login(hub.new_client(), prefix="/tistory", password=OLD).status_code == 302
    assert "UnicodeDecodeError" in caplog.text
    assert NEW not in caplog.text and OLD not in caplog.text
