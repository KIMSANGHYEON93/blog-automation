"""세션마다 다른 유지 기간 — '로그인 상태 유지'(#25).

Flask 기본 세션은 앱 하나에 기간 하나(PERMANENT_SESSION_LIFETIME)라서, 앱 기간은 긴 쪽(유지)으로
두고 체크하지 않은 세션만 짧은 기간을 따로 지킨다. 두 곳 모두에서:
- 쿠키 Expires: 유지면 지금+유지 기간, 아니면 지금+짧은 기간(브라우저가 버린다)
- 서버 서명 시각: 쿠키를 그대로 다시 보내도, 마지막으로 서명된 뒤 짧은 기간이 지났으면 빈 세션

요청마다 다시 서명하므로(SESSION_REFRESH_EACH_REQUEST 기본값) 두 기간 모두 '쉬는 시간' 기준이다.
서명 키는 매 요청 app.secret_key에서 읽으므로 비밀번호 변경(시크릿 교체)은 장기 세션도 끊는다.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from flask import Flask, Request
from flask.sessions import SecureCookieSession, SecureCookieSessionInterface, SessionMixin
from itsdangerous import BadSignature

REMEMBER_KEY = "remember"


class RememberAwareSessionInterface(SecureCookieSessionInterface):
    def __init__(self, short_lifetime: timedelta):
        self._short = short_lifetime

    def open_session(self, app: Flask, request: Request) -> SecureCookieSession | None:
        serializer = self.get_signing_serializer(app)
        if serializer is None:
            return None
        value = request.cookies.get(self.get_cookie_name(app))
        if not value:
            return self.session_class()
        max_age = int(app.permanent_session_lifetime.total_seconds())
        try:
            data, signed_at = serializer.loads(value, max_age=max_age, return_timestamp=True)
        except BadSignature:
            return self.session_class()
        if not data.get(REMEMBER_KEY) and _age(signed_at) > self._short:
            return self.session_class()
        return self.session_class(data)

    def get_expiration_time(self, app: Flask, session: SessionMixin) -> datetime | None:
        if session.permanent and not session.get(REMEMBER_KEY):
            return datetime.now(timezone.utc) + self._short
        return super().get_expiration_time(app, session)


def _age(signed_at: datetime) -> timedelta:
    now = datetime.fromtimestamp(time.time(), tz=timezone.utc)
    return now - signed_at
