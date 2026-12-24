"""관리자 대시보드 Flask 앱 — 로그인한 관리자만 게시물 현황 조회/수동 발행.

보안: 세션 로그인(HttpOnly, SameSite=Strict), 모든 POST CSRF 검증, IP별 로그인 시도 제한,
CSP/X-Frame-Options/no-store 헤더, Jinja 자동 이스케이프.
"""
from __future__ import annotations

import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable, Protocol
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    flash,
    g,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from src.application.use_cases.edit_post import (
    DocCaptureNotAllowedError,
    EditPostUseCase,
    PostNotEditableError,
)
from src.application.use_cases.list_posts import PostPage, PostQuery, PostSummary
from src.application.use_cases.register_keyword import DuplicateKeywordError
from src.domain.exceptions import InvalidStatusTransitionError
from src.domain.ports.publish_pause import PendingPublication, PublishPause
from src.domain.services.secret_masking import mask_secrets
from src.domain.value_objects.post_status import PostStatus
from src.interface.web.auth import AdminAuthenticator, LoginThrottle
from src.interface.web.cache import RefreshingCache
from src.interface.web.generation import N8N_TIMEOUT_SECONDS
from src.interface.web.jobs import JobState, PublishJobRunner
from src.interface.web.password_reset import MIN_PASSWORD_LENGTH, PasswordChanger
from src.interface.web.photos import PhotoDesk, register_photo_routes
from src.interface.web.session_lifetime import REMEMBER_KEY, RememberAwareSessionInterface
from src.interface.web.settings import DEFAULT_REMEMBER_DAYS

logger = logging.getLogger(__name__)

PUBLIC_ENDPOINTS = frozenset({"login", "static", "favicon"})
PASSWORD_FIELDS = ("current_password", "new_password", "confirm_password")
SAFE_URL_SCHEMES = frozenset({"http", "https"})
JOB_REFRESH_SECONDS = 3
# .pipeline_b.lock을 잡는 launchd 실행 시각(run_pipeline_b.sh). 그 직전에 수동 발행이 락을 쥐고
# 있으면 자동 실행이 [SKIP]으로 조용히 건너뛰어진다. launchd 시각을 바꾸면 여기도 바꿀 것
AUTOMATION_TIMES = (time(0, 0), time(7, 30), time(8, 30), time(9, 0), time(10, 0), time(11, 0),
                    time(14, 0), time(14, 30))
# 07:30 = 네이버 세션 아침 점검, 11:00 = 네이버 자동 발행(#28, 승인 없음) — 둘 다 같은 락을 잡는다
MAX_CAPTURE_URL = 500
AUTOMATION_GUARD = timedelta(minutes=20)  # 네이버 발행(사진 5장) 소요 시간보다 넉넉하게
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        # data: 이미지는 미리보기에 직접 올린 사진을 넣으려고(naver/preview.py)
        # script-src 'self': 같은 출처 파일(static/copy.js, #20)만 — 인라인·외부는 막힌다
        "default-src 'self'; img-src 'self' data:; script-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
# 티스토리 미리보기: 블로그에 들어갈 HTML을 인라인 스타일째 보여 준다.
# sandbox라 스크립트·쿠키·폼은 막힌다
PREVIEW_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src https: data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class SecretMaskingFilter(logging.Filter):
    """로그 문구와 트레이스백에서 API 키·토큰을 가린다(#29).

    Flask는 처리 못 한 예외(500)를 app.logger로 트레이스백째 남기는데, 시트·API 예외 문자열에는
    요청 URL이 통째로 들어 있다(key=… 등). 트레이스백을 여기서 문자열로 만들어 가린 뒤 넘긴다.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None  # 핸들러가 원문으로 다시 만들지 않게
        if record.exc_text:
            record.exc_text = mask_secrets(record.exc_text)
        try:
            message = record.getMessage()
        except Exception:  # 형식이 틀린 호출('%d', 'x') — 필터가 요청을 깨면 안 된다. 원문을 쓴다
            message = f"{record.msg} {record.args!r}" if record.args else str(record.msg)
        record.msg, record.args = mask_secrets(message), ()
        return True


class PostReader(Protocol):
    def confirm_publication(self, pending: PendingPublication) -> bool: ...

    def execute(self, query: PostQuery) -> PostPage: ...

    def get(self, row_index: int) -> PostSummary | None: ...


@dataclass(frozen=True)
class KeywordIdea:
    keyword: str
    detail: str = ""  # 예: '월 3,210회 · 경제' — 추천 근거


class KeywordDesk(Protocol):
    """키워드 추천(두 탭과 중복 제외)과 등록. 등록은 중복이면 DuplicateKeywordError."""

    source: str  # 추천 출처 — 화면 제목에 쓴다

    def suggest(self) -> list[KeywordIdea]: ...

    def register(self, keyword: str) -> int: ...


KEYWORD_MAX_LENGTH = 60
PAGE_PARAM = re.compile(r"[0-9]{1,6}")  # ASCII 숫자만 — '²'·5000자리 숫자는 int()에서 500
PAGE_SIZE = 50  # 목록 한 쪽 행 수(#14: 369행 한 번에 그리면 22,703px·첫 바이트 1.5초)
# 키워드 추천(검색광고 API 2초대·AI-Brain 용어 4초대)은 프로세스 메모리에 들고 있는다.
# 결과가 비면(API 장애 포함) 1분만 — 그사이 직접 등록은 된다
KEYWORD_FRESH_SECONDS = 30 * 60
KEYWORD_EMPTY_FRESH_SECONDS = 60
KEYWORD_MAX_STALE_SECONDS = 24 * 60 * 60
KEYWORD_WAIT_SECONDS = 0.8  # 이 안에 못 받으면 화면부터 주고 meta refresh로 다시 연다
KEYWORD_REFRESH_SECONDS = 2
# 시트를 고치는 POST가 아닌 것 — 성공해도 목록 캐시를 비우지 않는다
NON_WRITE_ENDPOINTS = frozenset({"login", "logout", "change_password"})
# 잠깐 지나가는 진행 상태 — 대시보드 표·상태 칸에서 숨긴다
IN_PROGRESS = frozenset({PostStatus.GENERATING, PostStatus.PUBLISHING, PostStatus.REVISING})

JOB_LABELS = {"publish": "수동 발행", "draft": "임시저장 시험", "generate": "글 생성",
              "revise": "수정 발행", "login": "다시 로그인", "photos": "AI 사진 미리 만들기"}
# 통합 대시보드(hub) 탭: (플랫폼, 표시 이름, 마운트 주소) — hub.py가 이 주소로 앱을 붙인다
HUB_TABS = (("naver", "네이버", "/naver/"), ("tistory", "티스토리", "/tistory/"))


def create_app(
    *,
    authenticator: AdminAuthenticator,
    list_posts: PostReader,
    job_runner: PublishJobRunner,
    secret_key: str,
    throttle: LoginThrottle | None = None,
    secure_cookies: bool = False,
    session_hours: int = 8,
    remember_days: int = DEFAULT_REMEMBER_DAYS,  # '로그인 상태 유지' 체크 시(#25)
    allowed_hosts: frozenset[str] | None = None,
    brand_label: str = "통합 블로그 포탈",
    relogin_label: str = "다시 로그인",
    approve_hint: str = "휴대폰에서 로그인 요청을 승인하세요.",
    edit_post: EditPostUseCase | None = None,
    preview: Callable[[PostSummary], str] | None = None,
    preview_raw: bool = False,
    keywords: KeywordDesk | None = None,
    daily_limit: int | None = None,
    keyword_limit: int | None = None,  # 네이버만 — 글 전체 키워드 반복 상한(구조 검사와 같은 값)
    clock: Callable[[], datetime] = datetime.now,
    hub_tab: str | None = None,
    photo_store: Callable[[bytes], str | None] | None = None,
    doc_capture: Callable[[list[str]], list[tuple[str, str]]] | None = None,
    after_write: Callable[[], None] | None = None,  # 시트를 고친 POST 뒤 — 목록 캐시 비우기
    password_changer: PasswordChanger | None = None,  # 있으면 '비밀번호 변경' 화면(#35)
    generate_schedule: time | None = None,  # n8n 예약 생성 시각 — 근처의 '지금 생성'은 경고(#40)
    pause: PublishPause | None = None,
    auto_publish_time: time | None = None,  # 네이버 자동 발행 시각(#28) — 있으면 안내 문구
    photo_desk: PhotoDesk | None = None,  # 네이버 AI 사진 미리 만들기·빠짐 표시(#20)
) -> Flask:
    if len(secret_key) < 16:
        raise ValueError("secret_key는 16자 이상이어야 합니다")
    if password_changer is not None and password_changer.authenticator is not authenticator:
        # 다른 인증기를 쓰면 바꾼 뒤에도 이 앱은 옛 비밀번호로 로그인된다
        raise ValueError("password_changer는 이 앱과 같은 인증기를 써야 합니다")
    if remember_days < 1:
        raise ValueError("remember_days는 1일 이상이어야 합니다")
    if hub_tab is not None and hub_tab not in {key for key, _, _ in HUB_TABS}:
        raise ValueError(f"알 수 없는 탭: {hub_tab}")
    app = Flask(__name__)
    # app.logger는 이 모듈의 logger와 같은 이름(src.interface.web.app) — 둘 다 가려진다
    if not any(isinstance(f, SecretMaskingFilter) for f in app.logger.filters):
        app.logger.addFilter(SecretMaskingFilter())
    app.config.update(
        SECRET_KEY=secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=secure_cookies,
        SESSION_COOKIE_PATH="/",
        # 앱 기간은 긴 쪽(유지). 체크하지 않은 세션의 8시간은 session_interface가 지킨다(#25)
        PERMANENT_SESSION_LIFETIME=max(
            timedelta(days=remember_days), timedelta(hours=session_hours),
        ),
        # 폰 사진 업로드(보통 2~5MB)가 들어가게. 본문 폼은 한글 3만 자도 1MB 미만
        # ponytail: 전체 요청 공통 한도 — 로그인 폼도 15MB까지 받는다. 127.0.0.1·tailnet 전용이라 둠
        MAX_CONTENT_LENGTH=15 * 1024 * 1024,
    )
    app.session_interface = RememberAwareSessionInterface(timedelta(hours=session_hours))
    login_throttle = throttle or LoginThrottle()
    _register_guards(app, allowed_hosts, brand_label)
    if after_write is not None:
        _register_after_write(app, after_write)
    app.jinja_env.globals["remember_days"] = remember_days
    app.jinja_env.globals["relogin_label"] = relogin_label
    app.jinja_env.globals["approve_hint"] = approve_hint
    app.jinja_env.globals["daily_limit"] = daily_limit  # 목록 상단 발행 현황(없으면 숨김)
    app.jinja_env.globals["keyword_limit"] = keyword_limit
    app.jinja_env.globals["hub_tabs"] = HUB_TABS if hub_tab else ()
    app.jinja_env.globals["hub_tab"] = hub_tab
    app.jinja_env.globals["auto_publish_time"] = (
        auto_publish_time.strftime("%H:%M") if auto_publish_time is not None else None
    )
    _register_auth_routes(app, authenticator, login_throttle)
    if password_changer is not None:
        _register_password_route(app, password_changer, login_throttle)
    _register_dashboard_routes(app, list_posts, job_runner, clock, pause)
    if edit_post is not None:
        _register_edit_routes(app, edit_post)
        if photo_store is not None:
            _register_photo_route(
                app, edit_post, photo_store,
                photo_desk.resolve_upload if photo_desk is not None else None,
            )
        if doc_capture is not None:
            _register_doc_capture_route(app, edit_post, doc_capture, clock)
    _register_check_routes(app, list_posts, job_runner, preview, preview_raw, clock,
                           generate_schedule)
    if keywords is not None:
        _register_keyword_routes(app, keywords)
    if photo_desk is not None:
        register_photo_routes(app, photo_desk, list_posts, job_runner)
    return app


def generation_overlap(now: datetime, schedule: time) -> time | None:
    """'지금 생성'이 n8n 예약 생성과 겹칠 수 있으면 그 예약 시각.

    한 번 실행은 최대 N8N_TIMEOUT_SECONDS — 그 안쪽 앞뒤면 두 실행이 같은 '대기' 행을 함께 읽는다.
    """
    window = timedelta(seconds=N8N_TIMEOUT_SECONDS)
    for day in (-1, 0, 1):  # 23:50에 00:00 예약처럼 날짜를 넘는 경우
        at = datetime.combine(now.date() + timedelta(days=day), schedule)
        if abs(at - now) <= window:
            return schedule
    return None


def _warn_generation_overlap(now: datetime, schedule: time | None) -> None:
    """막지는 않는다 — 실제로 겹치지 않게 하는 일은 기존 잠금·n8n에 맡기고 사실만 알린다."""
    at = generation_overlap(now, schedule) if schedule is not None else None
    if at is not None:
        flash(f"{at:%H:%M} 예약 생성과 겹칠 수 있습니다 — 같은 키워드가 두 번 생성될 수 있으니 "
              "끝난 뒤 목록을 확인하세요.", "info")


def automation_soon(now: datetime) -> time | None:
    """AUTOMATION_GUARD 안에 시작할 자동 실행 시각. 이미 시작한 실행은 락이 막으므로 보지 않는다."""
    for start in AUTOMATION_TIMES:
        at = datetime.combine(now.date(), start)
        if at <= now:
            at += timedelta(days=1)
        if at - now < AUTOMATION_GUARD:
            return start
    return None


def _refuse_near_automation(clock: Callable[[], datetime]) -> bool:
    soon = automation_soon(clock())
    if soon is not None:
        flash(f"곧 {soon:%H:%M} 자동 실행이 있어 발행하지 않았습니다 — 겹치면 자동 실행이 "
              "건너뛰어집니다. 그 실행이 끝난 뒤 다시 시도하세요.", "error")
    return soon is not None


def _csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return str(session["csrf_token"])


def safe_url(value: str) -> str:
    """http/https 절대 URL만 링크로 허용 (시트 데이터의 javascript: 등 차단)."""
    parts = urlsplit((value or "").strip())
    return parts.geturl() if parts.scheme.lower() in SAFE_URL_SCHEMES and parts.netloc else ""


def _register_guards(
    app: Flask, allowed_hosts: frozenset[str] | None, brand_label: str,
) -> None:
    app.jinja_env.globals["csrf_token"] = _csrf_token
    app.jinja_env.globals["brand_label"] = brand_label
    app.jinja_env.globals["editing_enabled"] = False
    app.jinja_env.globals["photo_upload_enabled"] = False
    app.jinja_env.globals["doc_capture_enabled"] = False
    app.jinja_env.globals["preview_enabled"] = False
    app.jinja_env.globals["draft_enabled"] = False
    app.jinja_env.globals["keywords_enabled"] = False
    app.jinja_env.globals["generate_enabled"] = False
    app.jinja_env.globals["login_enabled"] = False
    app.jinja_env.globals["password_change_enabled"] = False
    app.jinja_env.globals["photo_check_enabled"] = False
    app.jinja_env.globals["photo_status"] = lambda post: None
    app.jinja_env.globals["job_labels"] = JOB_LABELS
    app.jinja_env.filters["safe_url"] = safe_url

    @app.get("/favicon.ico")
    def favicon():  # type: ignore[no-untyped-def]
        return "", 204

    @app.before_request
    def require_admin_and_csrf():  # type: ignore[no-untyped-def]
        # DNS rebinding 방지: 로컬 바인딩에서는 예상한 Host만 허용
        if allowed_hosts is not None and request.host not in allowed_hosts:
            abort(400, description="허용되지 않은 Host")
        if request.method == "POST":
            sent = request.form.get("csrf_token", "")
            expected = session.get("csrf_token", "")
            if not sent or not expected or not hmac.compare_digest(sent, expected):
                # 요청은 어느 경우든 처리하지 않는다. 사람이 흔히 겪는 두 경우만 오류 화면 대신 안내
                if request.endpoint == "login" and session.get("admin"):
                    # 로그인 버튼 두 번 — 첫 제출이 세션을 새로 만들어 토큰이 바뀌었다
                    return redirect(url_for("index"))
                if not session.get("admin"):
                    # 세션 만료(8시간 무활동)·서버 시크릿 교체 뒤 열어 둔 화면에서 누른 경우
                    flash("로그인이 만료됐습니다. 다시 로그인하세요.", "error")
                    return redirect(url_for("login"))
                abort(400, description="CSRF 토큰이 유효하지 않습니다")
        if request.endpoint not in PUBLIC_ENDPOINTS and not session.get("admin"):
            return redirect(url_for("login"))
        # 여기까지 온 POST만 인증·CSRF를 통과했다 — 목록 캐시 무효화는 이것만 본다
        g.write_allowed = request.method == "POST" and bool(session.get("admin"))
        return None

    @app.after_request
    def security_headers(response):  # type: ignore[no-untyped-def]
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        return response


def _register_after_write(app: Flask, after_write: Callable[[], None]) -> None:
    @app.after_request
    def notify_write(response):  # type: ignore[no-untyped-def]
        # 거부된 요청(CSRF·409 등)은 시트를 고치지 않았다. 작업(발행·생성)은 시작만 했어도
        # 비운다 — 다음 목록이 '작업 전' 상태를 오래 붙들지 않게(나머지는 신선 기간이 맡는다)
        if (g.get("write_allowed") and response.status_code < 400
                and request.endpoint not in NON_WRITE_ENDPOINTS):
            after_write()
        return response


def _register_auth_routes(
    app: Flask, authenticator: AdminAuthenticator, throttle: LoginThrottle,
) -> None:
    @app.route("/login", methods=["GET", "POST"])
    def login():  # type: ignore[no-untyped-def]
        if request.method == "GET":
            return render_template("login.html")
        client = request.remote_addr or "unknown"
        if throttle.is_blocked(client):
            logger.warning(f"대시보드 로그인 차단(시도 초과): {client}")
            return render_template(
                "login.html", error="로그인 시도가 너무 많습니다. 잠시 후 다시 시도하세요.",
            ), 429
        username = request.form.get("username", "")
        if not authenticator.verify(username, request.form.get("password", "")):
            throttle.record_failure(client)
            # 대입 시도 추적용 — 입력한 사용자명·비밀번호는 남기지 않는다
            logger.warning(f"대시보드 로그인 실패: {client}")
            return render_template(
                "login.html", error="사용자명 또는 비밀번호가 올바르지 않습니다.",
            ), 401
        throttle.reset(client)
        session.clear()  # 세션 고정 공격 방지: 로그인 시 새 세션
        session["admin"] = username
        if request.form.get("remember"):  # '로그인 상태 유지' — 기간은 session_interface가 고른다
            session[REMEMBER_KEY] = True
        session.permanent = True
        _csrf_token()
        return redirect(url_for("index"))

    @app.post("/logout")
    def logout():  # type: ignore[no-untyped-def]
        session.clear()
        return redirect(url_for("login"))


def _new_password_problem(current: str, new: str, confirm: str) -> str | None:
    if not hmac.compare_digest(new.encode(), confirm.encode()):
        return "새 비밀번호 확인이 일치하지 않습니다."
    if len(new) < MIN_PASSWORD_LENGTH:
        return f"새 비밀번호는 {MIN_PASSWORD_LENGTH}자 이상이어야 합니다."
    if hmac.compare_digest(new.encode(), current.encode()):
        return "새 비밀번호는 현재 비밀번호와 달라야 합니다."
    return None


def _register_password_route(
    app: Flask, changer: PasswordChanger, throttle: LoginThrottle,
) -> None:
    """로그인한 관리자의 비밀번호 변경. 입력값은 화면·로그·예외 어디에도 다시 내보내지 않는다.

    성공하면 세션 시크릿이 바뀌어 모든 로그인이 끊긴다 — 바꾼 본인도 새 비밀번호로 다시 로그인한다.
    본인 세션만 새 시크릿으로 이어 주지 않는 까닭: 새 비밀번호를 한 번 직접 써 봐야 잘못 입력한 채
    저장된 경우를 다른 기기에서 막히기 전에 바로 알 수 있고, CLI 초기화와 동작이 같아진다.
    """
    changer.attach(app)
    app.jinja_env.globals["password_change_enabled"] = True
    template = "change_password.html"

    def refuse(message: str, status: int):  # type: ignore[no-untyped-def]
        return render_template(template, error=message, min_length=MIN_PASSWORD_LENGTH), status

    @app.route("/account/password", methods=["GET", "POST"])
    def change_password():  # type: ignore[no-untyped-def]
        if request.method == "GET":
            return render_template(template, min_length=MIN_PASSWORD_LENGTH)
        client = request.remote_addr or "unknown"
        if throttle.is_blocked(client):
            logger.warning(f"대시보드 비밀번호 변경 차단(시도 초과): {client}")
            return refuse("시도가 너무 많습니다. 잠시 후 다시 시도하세요.", 429)
        current, new, confirm = (request.form.get(name, "") for name in PASSWORD_FIELDS)
        if not changer.authenticator.verify(str(session.get("admin", "")), current):
            throttle.record_failure(client)  # 로그인 실패와 같은 제한에 합산 — 무차별 대입 방지
            logger.warning(f"대시보드 비밀번호 변경 실패(현재 비밀번호 불일치): {client}")
            return refuse("현재 비밀번호가 올바르지 않습니다.", 401)
        problem = _new_password_problem(current, new, confirm)
        if problem:
            return refuse(problem, 400)
        try:
            changer.change(new)
        except (OSError, UnicodeError) as e:  # 쓰기 실패·.env가 UTF-8이 아님
            # 예외 문구에는 경로만 있지만 형식만 남긴다 — 저장 실패면 비밀번호·세션은 그대로다
            logger.error(f"대시보드 비밀번호 변경 저장 실패: {type(e).__name__}")
            return refuse(".env에 저장하지 못했습니다. 비밀번호는 바뀌지 않았습니다.", 500)
        throttle.reset(client)
        logger.info(f"대시보드 관리자 비밀번호 변경: {client} — 모든 로그인 종료")
        session.clear()
        flash("비밀번호를 바꿨습니다. 새 비밀번호로 다시 로그인하세요.", "success")
        return redirect(url_for("login"))


def _parse_status(raw: str) -> PostStatus | None:
    try:
        return PostStatus.from_string(raw) if raw else None
    except ValueError:
        return None


def _register_dashboard_routes(
    app: Flask, reader: PostReader, runner: PublishJobRunner, clock: Callable[[], datetime],
    pause: PublishPause | None,
) -> None:
    if pause is not None:
        @app.post("/auto-publish/resume")
        def resume_auto_publish():  # type: ignore[no-untyped-def]
            try:
                if pause.resume(request.form.get("pause_id", ""), reader.confirm_publication):
                    flash("다음 예약 시각부터 자동 발행을 재개합니다.", "info")
                else:
                    flash("재개 실패 — 현재 발행 상태와 시트의 발행일·URL을 확인하세요.", "error")
            except OSError:
                logger.exception("자동 발행 재개 실패")
                flash("재개 실패 — 중단 기록의 파일 권한을 확인하세요.", "error")
            return redirect(url_for("index"))

    @app.get("/")
    def index():  # type: ignore[no-untyped-def]
        status = _parse_status(request.args.get("status", ""))
        search = request.args.get("q", "")[:100]
        page_arg = request.args.get("page", "1")
        page_no = int(page_arg) if PAGE_PARAM.fullmatch(page_arg) else 1
        # 생성중·발행중·수정중은 잠깐 지나가는 상태라 표와 상태 칸에서 뺀다
        # (끊겨 남은 글은 자동 발행 전 고스트 복구가 되돌린다)
        page = reader.execute(PostQuery(
            status=status, search=search, page=page_no,
            per_page=PAGE_SIZE, hidden=IN_PROGRESS,
        ))
        reason, pause_id = pause.snapshot() if pause else (None, None)
        return render_template(
            "dashboard.html", page=page, pause_reason=reason, pause_id=pause_id,
            statuses=[s for s in PostStatus if s not in IN_PROGRESS],
            selected_status=status, search=search,
            active_job=runner.active_job(), recent_jobs=runner.recent()[:5],
        )

    @app.get("/posts/<int:row_index>")
    def post_detail(row_index: int):  # type: ignore[no-untyped-def]
        post = reader.get(row_index)
        if post is None:
            abort(404)
        return render_template(
            "post_detail.html", post=post, active_job=runner.active_job(),
            pause_reason=pause.reason() if pause else None,
        )

    @app.post("/posts/<int:row_index>/publish")
    def publish(row_index: int):  # type: ignore[no-untyped-def]
        if _refuse_near_automation(clock):
            return redirect(url_for("post_detail", row_index=row_index))
        job_id = runner.submit(row_index)
        if job_id is None:
            flash("이미 진행 중인 발행 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        return redirect(url_for("job_status", job_id=job_id))

    @app.get("/jobs/<job_id>")
    def job_status(job_id: str):  # type: ignore[no-untyped-def]
        job = runner.get(job_id)
        if job is None:
            abort(404)
        return render_template(
            "job.html", job=job, running=job.state == JobState.RUNNING,
            refresh_seconds=JOB_REFRESH_SECONDS,
        )


def _register_check_routes(
    app: Flask,
    reader: PostReader,
    runner: PublishJobRunner,
    preview: Callable[[PostSummary], str] | None,
    preview_raw: bool,
    clock: Callable[[], datetime],
    generate_schedule: time | None = None,
) -> None:
    """발행 전 점검: 미리보기(변환 HTML)와 임시저장 시험(실제 에디터, 시트 변경 없음)."""
    app.jinja_env.globals["preview_enabled"] = preview is not None
    app.jinja_env.globals["draft_enabled"] = runner.enabled("draft")
    app.jinja_env.globals["generate_enabled"] = runner.enabled("generate")
    app.jinja_env.globals["login_enabled"] = runner.enabled("login")
    app.jinja_env.globals["revise_enabled"] = runner.enabled("revise")

    @app.post("/posts/<int:row_index>/revise")
    def revise_post(row_index: int):  # type: ignore[no-untyped-def]
        if not runner.enabled("revise") or reader.get(row_index) is None:
            abort(404)
        if _refuse_near_automation(clock):
            return redirect(url_for("post_detail", row_index=row_index))
        job_id = runner.submit(row_index, kind="revise")
        if job_id is None:
            flash("이미 진행 중인 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        return redirect(url_for("job_status", job_id=job_id))

    @app.post("/posts/<int:row_index>/generate")
    def generate_one(row_index: int):  # type: ignore[no-untyped-def]
        post = reader.get(row_index)
        if not runner.enabled("generate") or post is None:
            abort(404)
        if post.status != PostStatus.WAITING:
            abort(409, description="대기 상태인 글만 본문을 생성합니다")
        job_id = runner.submit(row_index, kind="generate")
        if job_id is None:
            flash("이미 진행 중인 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        _warn_generation_overlap(clock(), generate_schedule)
        return redirect(url_for("job_status", job_id=job_id))

    @app.post("/generate")
    def generate_posts():  # type: ignore[no-untyped-def]
        if not runner.enabled("generate"):
            abort(404)
        job_id = runner.submit(0, kind="generate")
        if job_id is None:
            flash("이미 진행 중인 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("index"))
        _warn_generation_overlap(clock(), generate_schedule)
        return redirect(url_for("job_status", job_id=job_id))

    @app.post("/relogin")
    def relogin():  # type: ignore[no-untyped-def]
        if not runner.enabled("login"):
            abort(404)
        if _refuse_near_automation(clock):
            return redirect(url_for("index"))
        job_id = runner.submit(0, kind="login")
        if job_id is None:
            flash("이미 진행 중인 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("index"))
        return redirect(url_for("job_status", job_id=job_id))

    @app.get("/posts/<int:row_index>/preview")
    def preview_post(row_index: int):  # type: ignore[no-untyped-def]
        post = reader.get(row_index)
        if preview is None or post is None:
            abort(404)
        if preview_raw:
            # 본문은 markdown_converter가 bleach로 정리한 HTML — 그래도 sandbox로 격리
            response = make_response(
                render_template("preview_raw.html", post=post, body_html=preview(post)),
            )
            response.headers["Content-Security-Policy"] = PREVIEW_CSP
            return response
        # preview는 허용 태그만 남긴 HTML을 돌려준다(naver/preview.py) — 그래서 safe로 렌더
        return render_template("preview.html", post=post, body_html=preview(post))

    @app.post("/posts/<int:row_index>/draft")
    def draft_post(row_index: int):  # type: ignore[no-untyped-def]
        if not runner.enabled("draft") or reader.get(row_index) is None:
            abort(404)
        if _refuse_near_automation(clock):
            return redirect(url_for("post_detail", row_index=row_index))
        job_id = runner.submit(row_index, kind="draft")
        if job_id is None:
            flash("이미 진행 중인 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        return redirect(url_for("job_status", job_id=job_id))


def _register_keyword_routes(app: Flask, desk: KeywordDesk) -> None:
    app.jinja_env.globals["keywords_enabled"] = True
    suggestions: RefreshingCache[list[KeywordIdea]] = RefreshingCache(
        desk.suggest, fresh_seconds=KEYWORD_FRESH_SECONDS,
        max_stale_seconds=KEYWORD_MAX_STALE_SECONDS,
        fresh_for=lambda ideas: KEYWORD_FRESH_SECONDS if ideas else KEYWORD_EMPTY_FRESH_SECONDS,
        name="키워드 추천",
    )
    suggestions.warm()

    @app.get("/keywords")
    def keywords():  # type: ignore[no-untyped-def]
        ideas = suggestions.get(wait=KEYWORD_WAIT_SECONDS)
        return render_template(
            "keywords.html", suggestions=ideas or [], loading=ideas is None,
            refresh_seconds=KEYWORD_REFRESH_SECONDS, source=desk.source,
            max_length=KEYWORD_MAX_LENGTH,
        )

    @app.post("/keywords")
    def register_keyword():  # type: ignore[no-untyped-def]
        keyword = request.form.get("keyword", "").strip()
        if not keyword or len(keyword) > KEYWORD_MAX_LENGTH:
            abort(400, description=f"키워드는 1~{KEYWORD_MAX_LENGTH}자여야 합니다")
        try:
            row = desk.register(keyword)
        except DuplicateKeywordError as e:
            flash(f"등록하지 않았습니다 — {e}", "error")
        else:
            # 방금 등록한 키워드가 캐시된 추천에 다시 뜨지 않게
            suggestions.update(lambda ideas: [i for i in ideas if i.keyword != keyword])
            flash(
                f"{row}행에 '{keyword}'을(를) '대기'로 등록했습니다. "
                "생성은 n8n 02:00 실행 때 됩니다.", "success",
            )
        return redirect(url_for("keywords"))


# 편집 폼 입력 상한 — 필수 여부와 최대 글자 수
EDIT_FIELDS = {"title": (True, 150), "body": (True, 30000), "tags": (False, 500),
               "category": (False, 50)}


def _edit_form() -> dict[str, str] | None:
    values = {name: request.form.get(name, "").strip() for name in EDIT_FIELDS}
    for name, (required, limit) in EDIT_FIELDS.items():
        if (required and not values[name]) or len(values[name]) > limit:
            return None
    return values


def _register_edit_routes(app: Flask, editor: EditPostUseCase) -> None:
    app.jinja_env.globals["editing_enabled"] = True

    @app.post("/posts/<int:row_index>/edit")
    def edit_post(row_index: int):  # type: ignore[no-untyped-def]
        values = _edit_form()
        if values is None:
            abort(400, description="제목과 본문은 필수이고, 글자 수 상한을 넘을 수 없습니다")
        try:
            post = editor.edit(row_index, **values)
        except PostNotEditableError:
            abort(409, description="발행·수정 중인 글은 고칠 수 없습니다")
        if post.status == PostStatus.REVISION_PENDING:
            flash("저장하고 수정대기로 바꿨습니다. '수정 발행'을 눌러야 블로그 글에 반영됩니다.",
                  "success")
        else:
            flash("저장했습니다. 발행 전에 본문을 다시 확인하세요.", "success")
        return redirect(url_for("post_detail", row_index=row_index))

    @app.post("/posts/<int:row_index>/restore")
    def restore_post(row_index: int):  # type: ignore[no-untyped-def]
        try:
            editor.restore(row_index)
        except (PostNotEditableError, InvalidStatusTransitionError):
            abort(409, description="발행실패·보류 글만 되돌릴 수 있습니다")
        flash("발행대기로 되돌렸습니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))

    @app.post("/posts/<int:row_index>/approve")
    def approve_post(row_index: int):  # type: ignore[no-untyped-def]
        try:
            editor.approve(row_index)
        except PostNotEditableError:
            abort(409, description="발행·수정 중인 글은 승인할 수 없습니다")
        flash("지금 본문을 검수 승인했습니다. 본문을 다시 고치면 승인이 풀립니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))

    @app.post("/posts/<int:row_index>/regenerate")
    def regenerate_post(row_index: int):  # type: ignore[no-untyped-def]
        try:
            editor.regenerate(row_index)
        except (PostNotEditableError, InvalidStatusTransitionError):
            abort(409, description="발행된 적 없는 발행대기·보류·발행실패 글만 다시 생성합니다")
        flash("대기로 돌렸습니다. '지금 생성'을 누르면 같은 키워드로 글을 새로 씁니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))

    @app.post("/posts/<int:row_index>/archive")
    def archive_post(row_index: int):  # type: ignore[no-untyped-def]
        try:
            editor.archive(row_index)
        except (PostNotEditableError, InvalidStatusTransitionError):
            abort(409, description="발행대기 글만 보관합니다")
        flash("보류로 보관했습니다. '발행대기로 되돌리기'로 다시 살릴 수 있습니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))


def _register_photo_route(
    app: Flask, editor: EditPostUseCase, photo_store: Callable[[bytes], str | None],
    on_uploaded: Callable[[int], bool] | None = None,
) -> None:
    """편집 화면 '사진 올리기' — 저장한 파일 표시([[사진:…]])를 경험 문단 아래에 넣는다."""
    app.jinja_env.globals["photo_upload_enabled"] = True

    @app.post("/posts/<int:row_index>/photo")
    def upload_photo(row_index: int):  # type: ignore[no-untyped-def]
        upload = request.files.get("photo")
        filename = photo_store(upload.read()) if upload else None
        if filename is None:
            abort(400, description="사진 파일(JPEG·PNG)만 올릴 수 있습니다")
        try:
            post = editor.add_photo(row_index, filename)
        except PostNotEditableError:
            abort(409, description="발행·수정 중인 글에는 사진을 넣을 수 없습니다")
        flash("사진을 넣었습니다. 본문의 [[사진:…]] 줄이 사진 자리이고, "
              "줄을 옮기면 위치가 바뀝니다.", "success")
        if on_uploaded is not None and on_uploaded(row_index):  # 빠진 AI 사진 표시 해제(#20)
            flash("빠진 AI 사진 표시를 해제했습니다 — 이제 발행할 수 있습니다(자동 발행 대상).",
                  "success")
        if post.status == PostStatus.REVISION_PENDING:
            flash("발행된 글이라 수정대기로 바꿨습니다. "
                  "'수정 발행'을 눌러야 반영됩니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))


def _register_doc_capture_route(
    app: Flask, editor: EditPostUseCase,
    doc_capture: Callable[[list[str]], list[tuple[str, str]]], clock: Callable[[], datetime],
) -> None:
    """편집 화면 '공식 문서 캡처 넣기' — 참고자료 주소를 찍어 출처·날짜와 함께 넣는다."""
    app.jinja_env.globals["doc_capture_enabled"] = True

    @app.post("/posts/<int:row_index>/doc-capture")
    def capture_docs(row_index: int):  # type: ignore[no-untyped-def]
        # ponytail: 요청 안에서 바로 찍는다(주소 2개 30초~1분) — 길어지면 작업 실행기로 옮긴다
        url = request.form.get("url", "").strip()
        if url and (not re.match(r"https?://[^\s]+$", url) or len(url) > MAX_CAPTURE_URL):
            flash("캡처할 주소는 http(s) 주소로 넣어 주세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        extra = [url] if url else []
        try:
            targets = editor.capture_targets(row_index, extra)
        except DocCaptureNotAllowedError:
            # 화면에서 버튼을 숨겨도 직접 보낸 요청은 여기서 막는다(넥슨 화면 캡처 금지)
            abort(403, description="이 유형(템빨) 글에는 공식 문서 캡처를 넣을 수 없습니다")
        if not targets:
            flash("캡처할 주소가 없습니다 — 이 글의 참고자료(시트 O열)가 비어 있습니다. "
                  "캡처 버튼 위 칸에 공식 문서 주소를 넣고 다시 누르세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        try:
            added = editor.add_doc_captures(
                row_index, doc_capture, today=f"{clock():%Y-%m-%d}", extra_urls=extra,
            )
        except PostNotEditableError:
            abort(409, description="발행·수정 중인 글에는 캡처를 넣을 수 없습니다")
        if added:
            flash(f"공식 문서 캡처 {added}장을 출처와 함께 넣었습니다. "
                  "미리보기로 확인하세요.", "success")
        else:
            # 내부 주소·다른 사이트로 넘어가는 주소·열리지 않는 주소는 doc_capture가 뺀다
            flash("캡처하지 못했습니다 — 주소가 열리지 않거나 다른 사이트로 넘어갔습니다: "
                  + ", ".join(targets), "error")
        return redirect(url_for("post_detail", row_index=row_index))
