"""대시보드 '로그인 상태 유지'(#25) — 체크하면 오래(기본 30일), 안 하면 지금처럼 8시간.

만료는 쿠키 Expires(브라우저)와 서버 서명 시각(쿠키를 그대로 다시 보내도) 둘 다로 지킨다.
허브 두 앱(/naver/·/tistory/)은 같은 시크릿·쿠키를 쓰므로 한쪽에서 유지하면 다른 쪽도 같다.
비밀번호를 바꾸면 SECRET_KEY가 바뀌어 장기 세션도 끊긴다.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import pytest
from werkzeug.security import generate_password_hash
from werkzeug.test import Client

from src.application.use_cases.list_posts import ListPostsUseCase
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.interface.web.app import create_app
from src.interface.web.auth import AdminAuthenticator, LoginThrottle
from src.interface.web.hub import build_hub
from src.interface.web.jobs import PublishJobRunner
from src.interface.web.password_reset import PasswordChanger

PASSWORD = "correct horse battery"
NEW = "new staple battery 42"
SECRET = "test-secret-key-0123456789"
HOUR = 3600
DAY = 24 * HOUR


def _app(tab=None, authenticator=None, throttle=None, changer=None, **kwargs):
    authenticator = authenticator or AdminAuthenticator("admin", generate_password_hash(PASSWORD))
    app = create_app(
        authenticator=authenticator,
        list_posts=ListPostsUseCase(InMemoryPostRepository([])),
        job_runner=PublishJobRunner(publish=lambda row: None),
        secret_key=SECRET,
        throttle=throttle or LoginThrottle(max_attempts=3, window_seconds=600),
        hub_tab=tab,
        password_changer=changer,
        **kwargs,
    )
    app.config["TESTING"] = True
    return app


def _csrf(client, path):
    html = client.get(path).get_data(as_text=True)
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, f"CSRF 토큰 없음: {path}"
    return match.group(1)


def _login(client, prefix="", remember=False, password=PASSWORD, csrf=True):
    data = {"username": "admin", "password": password}
    if csrf:
        data["csrf_token"] = _csrf(client, f"{prefix}/login")
    if remember:
        data["remember"] = "on"
    return client.post(f"{prefix}/login", data=data)


def _session_cookie(resp) -> str:
    cookies = [c for c in resp.headers.getlist("Set-Cookie") if c.startswith("session=")]
    assert cookies, "세션 쿠키가 없음"
    return cookies[-1]


def _expires_in(resp) -> timedelta:
    match = re.search(r"Expires=([^;]+)", _session_cookie(resp))
    assert match, "Expires 없음(브라우저 세션 쿠키)"
    return parsedate_to_datetime(match.group(1)) - datetime.now(timezone.utc)


@pytest.fixture
def later(monkeypatch):
    """서버가 보는 시각을 앞으로 돌린다(서명 시각 검사는 time.time을 쓴다)."""
    real = time.time

    def advance(seconds: float) -> None:
        monkeypatch.setattr(time, "time", lambda: real() + seconds)

    return advance


def _near(actual: timedelta, expected: timedelta) -> bool:
    return abs(actual - expected) < timedelta(minutes=1)


class TestLoginForm:
    def test_로그인_화면에_로그인_상태_유지_체크박스가_있다(self):
        html = Client(_app()).get("/login").get_data(as_text=True)
        assert 'type="checkbox"' in html and 'name="remember"' in html
        assert "로그인 상태 유지" in html


class TestCookieLifetime:
    def test_체크하지_않으면_지금처럼_8시간(self):
        resp = _login(Client(_app()))
        assert resp.status_code == 302
        assert _near(_expires_in(resp), timedelta(hours=8))

    def test_체크하면_30일(self):
        resp = _login(Client(_app()), remember=True)
        assert resp.status_code == 302
        assert _near(_expires_in(resp), timedelta(days=30))

    def test_유지_기간은_설정으로_바꾼다(self):
        resp = _login(Client(_app(remember_days=7)), remember=True)
        assert _near(_expires_in(resp), timedelta(days=7))

    def test_유지_세션은_요청마다_만료가_다시_늘어난다(self):
        client = Client(_app())
        _login(client, remember=True)
        resp = client.get("/")
        assert resp.status_code == 200
        assert _near(_expires_in(resp), timedelta(days=30))


class TestServerSideExpiry:
    """쿠키를 지우지 않고 그대로 다시 보내도 서버가 기간을 지킨다."""

    def test_체크하지_않은_세션은_8시간_넘게_쉬면_끊긴다(self, later):
        client = Client(_app())
        _login(client)
        later(7 * HOUR)
        assert client.get("/").status_code == 200
        later(7 * HOUR + 8 * HOUR + 60)
        assert client.get("/").status_code == 302

    def test_체크한_세션은_8시간이_지나도_유지된다(self, later):
        client = Client(_app())
        _login(client, remember=True)
        later(29 * DAY)
        assert client.get("/").status_code == 200

    def test_체크한_세션도_유지_기간이_지나면_끊긴다(self, later):
        client = Client(_app())
        _login(client, remember=True)
        later(30 * DAY + 60)
        assert client.get("/").status_code == 302

    def test_로그아웃하면_유지_세션도_끝난다(self):
        client = Client(_app())
        _login(client, remember=True)
        client.post("/logout", data={"csrf_token": _csrf(client, "/")})
        assert client.get("/").status_code == 302


class TestHub:
    def _hub(self, changer_env=None):
        authenticator = AdminAuthenticator("admin", generate_password_hash(PASSWORD))
        throttle = LoginThrottle(max_attempts=3, window_seconds=600)
        changer = PasswordChanger(changer_env, authenticator) if changer_env else None
        return build_hub({
            tab: _app(tab, authenticator, throttle, changer) for tab in ("naver", "tistory")
        })

    @pytest.mark.parametrize("login_tab, other_tab", [("naver", "tistory"), ("tistory", "naver")])
    def test_한쪽에서_유지하면_다른_탭도_같은_기간_유지(self, later, login_tab, other_tab):
        client = Client(self._hub())
        resp = _login(client, prefix=f"/{login_tab}", remember=True)
        assert _near(_expires_in(resp), timedelta(days=30))
        later(10 * DAY)
        assert client.get(f"/{other_tab}/").status_code == 200

    def test_체크하지_않으면_두_탭_모두_8시간(self, later):
        client = Client(self._hub())
        _login(client, prefix="/naver")
        later(9 * HOUR)
        for tab in ("naver", "tistory"):
            assert client.get(f"/{tab}/").status_code == 302

    def test_비밀번호를_바꾸면_다른_기기의_유지_세션도_끊긴다(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text(
            "DASHBOARD_ADMIN_USER=admin\n"
            f"DASHBOARD_ADMIN_PASSWORD_HASH='{generate_password_hash(PASSWORD)}'\n"
            f"DASHBOARD_SECRET_KEY={SECRET}\n"
        )
        wsgi = self._hub(changer_env=env)
        phone, laptop = Client(wsgi), Client(wsgi)
        assert _login(phone, prefix="/tistory", remember=True).status_code == 302
        assert phone.get("/naver/").status_code == 200
        assert _login(laptop, prefix="/naver").status_code == 302

        resp = laptop.post("/naver/account/password", data={
            "current_password": PASSWORD, "new_password": NEW, "confirm_password": NEW,
            "csrf_token": _csrf(laptop, "/naver/account/password"),
        })

        assert resp.status_code == 302
        for tab in ("naver", "tistory"):
            assert phone.get(f"/{tab}/").status_code == 302


class TestSecurityUnchanged:
    def test_CSRF_토큰이_없으면_유지를_체크해도_로그인되지_않는다(self):
        client = Client(_app())
        resp = _login(client, remember=True, csrf=False)
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/login")
        assert all("Expires" not in c or "session=;" in c
                   for c in resp.headers.getlist("Set-Cookie"))  # 장기 쿠키를 주지 않는다
        assert client.get("/").status_code == 302

    def test_로그인_제한은_유지_체크와_무관하게_적용된다(self):
        client = Client(_app())
        for _ in range(3):
            assert _login(client, remember=True, password="wrong").status_code == 401
        assert _login(client, remember=True).status_code == 429

    def test_Secure_HttpOnly_SameSite는_유지_세션에도_그대로(self):
        resp = _login(Client(_app(secure_cookies=True)), remember=True)
        cookie = _session_cookie(resp)
        assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie

    @pytest.mark.parametrize("days", [0, -1])
    def test_유지_기간은_1일_이상(self, days):
        with pytest.raises(ValueError, match="remember_days"):
            _app(remember_days=days)
