"""관리자 대시보드 라우트 — 인증, CSRF, 목록/상세, 수동 발행 작업."""
from __future__ import annotations

import io
import re
import threading
from datetime import datetime

import pytest
from werkzeug.security import generate_password_hash

from src.application.use_cases.edit_post import EditPostUseCase
from src.application.use_cases.list_posts import ListPostsUseCase
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    ManualPublishResult,
)
from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.interface.web.app import automation_soon, create_app
from src.interface.web.auth import AdminAuthenticator, LoginThrottle
from src.interface.web.jobs import PublishJobRunner

PASSWORD = "correct horse battery"
NOON = datetime(2026, 9, 28, 12, 0)  # 자동 실행과 먼 시각 — 발행 테스트가 시계에 흔들리지 않게


def _post(row, keyword, status=PostStatus.PENDING, body_len=3500):
    return Post(
        row_index=row, keyword=keyword, status=status,
        content=PostContent(title=f"{keyword} 제목", body_markdown="x" * body_len,
                            meta_description="요약"),
        quality_score=90,
    )


class Harness:
    def __init__(self, publish=None, allowed_hosts=None, now=NOON, revise=None, hub_tab=None,
                 preview=None, preview_raw=False, photo_store=None,
                 doc_capture=None, generate=None, auto_publish_time=None,
                 photo_desk=None, photos=None, repo=None, pause=None, strict_placeholders=False):
        self.published_rows: list[int] = []
        published = _post(4, "Kafka 입문", PostStatus.PUBLISHED)
        published.published_url = "https://blog.tistory.com/4"
        hostile = _post(5, "악성 URL", PostStatus.PUBLISHED)
        hostile.published_url = "javascript:fetch('https://evil.example/'+document.cookie)"
        failed = _post(6, "실패 글", PostStatus.FAILED)
        failed.error_message = "본문 붙여넣기 실패"
        self.repo = repo = repo or InMemoryPostRepository([
            _post(2, "OpenTelemetry 구축"),
            _post(3, "Istio <script>alert(1)</script>", body_len=10),
            published,
            hostile,
            failed,
        ])

        def default_publish(row: int) -> ManualPublishResult:
            self.published_rows.append(row)
            return ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "발행 완료",
                                       url=f"https://blog.tistory.com/{row}")

        self.runner = PublishJobRunner(publish=publish or default_publish, revise=revise,
                                       generate=generate, photos=photos)
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(repo, strict_placeholders=strict_placeholders),
            job_runner=self.runner,
            secret_key="test-secret-key-0123456789",
            throttle=LoginThrottle(max_attempts=3, window_seconds=600),
            allowed_hosts=allowed_hosts,
            edit_post=EditPostUseCase(repo),
            clock=lambda: now,
            hub_tab=hub_tab,
            preview=preview,
            preview_raw=preview_raw,
            photo_store=photo_store,
            doc_capture=doc_capture,
            auto_publish_time=auto_publish_time,
            pause=pause,
            photo_desk=photo_desk,
        )
        app.config["TESTING"] = True
        self.client = app.test_client()

    def csrf(self, path: str = "/login") -> str:
        html = self.client.get(path).get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        assert match, f"CSRF 토큰 없음: {path}"
        return match.group(1)

    def login(self, password: str = PASSWORD, username: str = "admin"):
        return self.client.post("/login", data={
            "username": username, "password": password, "csrf_token": self.csrf(),
        })


@pytest.fixture
def h() -> Harness:
    return Harness()


class TestAuthentication:
    @pytest.mark.parametrize("path", ["/", "/posts/2", "/jobs/abc"])
    def test_로그인_전에는_로그인_페이지로_이동(self, h, path):
        resp = h.client.get(path)
        assert resp.status_code == 302
        assert resp.headers["Location"].startswith("/login")

    def test_로그인_성공(self, h):
        resp = h.login()
        assert resp.status_code == 302
        assert resp.headers["Location"] == "/"
        assert h.client.get("/").status_code == 200

    def test_잘못된_비밀번호(self, h):
        resp = h.login(password="nope")
        assert resp.status_code == 401
        assert "올바르지 않" in resp.get_data(as_text=True)
        assert h.client.get("/").status_code == 302

    def test_반복_실패시_차단(self, h):
        for _ in range(3):
            h.login(password="nope")
        resp = h.login()  # 올바른 비밀번호여도 차단 중
        assert resp.status_code == 429

    def test_로그인_실패와_차단은_로그로_남고_비밀번호는_남지_않는다(self, h, caplog):
        with caplog.at_level("WARNING", logger="src.interface.web.app"):
            for _ in range(3):
                h.login(password="secret-guess-1")
            h.login()
        text = caplog.text
        assert text.count("대시보드 로그인 실패") == 3
        assert "대시보드 로그인 차단" in text
        assert "secret-guess-1" not in text and PASSWORD not in text

    def test_CSRF_토큰_없는_로그인_거부(self, h):
        resp = h.client.post("/login", data={"username": "admin", "password": PASSWORD})
        # 세션에 토큰이 없으면 만료로 보고 로그인 화면으로 — 로그인은 되지 않는다
        assert resp.status_code == 302 and resp.headers["Location"].startswith("/login")
        assert h.client.get("/").status_code == 302

    def test_로그인_버튼을_두_번_눌러도_오류_화면_없이_들어간다(self, h):
        token = h.csrf()
        form = {"username": "admin", "password": PASSWORD, "csrf_token": token}
        assert h.client.post("/login", data=form).status_code == 302
        # 로그인하며 세션을 새로 만들어 토큰이 바뀐다 — 같은 초에 온 두 번째 제출(2026-10-14 실측)
        resp = h.client.post("/login", data=form)
        assert resp.status_code == 302 and resp.headers["Location"] == "/"
        assert h.client.get("/").status_code == 200

    def test_세션이_만료되면_요청을_버리고_로그인_화면으로_안내(self, h):
        h.login()
        token = h.csrf("/")
        h.client.delete_cookie("session")
        resp = h.client.post("/posts/2/publish", data={"csrf_token": token})
        assert resp.status_code == 302 and resp.headers["Location"].startswith("/login")
        assert h.published_rows == []
        assert "만료" in h.client.get("/login").get_data(as_text=True)

    def test_로그아웃(self, h):
        h.login()
        resp = h.client.post("/logout", data={"csrf_token": h.csrf("/")})
        assert resp.status_code == 302
        assert h.client.get("/").status_code == 302


class TestDashboard:
    def test_목록과_상태_개수(self, h):
        h.login()
        html = h.client.get("/").get_data(as_text=True)
        assert "OpenTelemetry 구축" in html
        assert "Kafka 입문" in html
        assert "발행대기" in html

    def test_검색창에_스크린리더용_label이_연결된다(self, h):
        h.login()
        html = h.client.get("/").get_data(as_text=True)
        assert re.search(r'<input[^>]*name="q"[^>]*aria-label="[^"]+"', html)

    def test_상태_필터와_검색(self, h):
        h.login()
        html = h.client.get("/?status=발행완료").get_data(as_text=True)
        assert "Kafka 입문" in html
        assert "OpenTelemetry 구축" not in html
        html = h.client.get("/?q=opentelemetry").get_data(as_text=True)
        assert "OpenTelemetry 구축" in html
        assert "Kafka 입문" not in html

    def test_알수없는_상태값은_전체로_처리(self, h):
        h.login()
        assert h.client.get("/?status=hacked").status_code == 200

    def test_사용자_데이터는_이스케이프(self, h):
        h.login()
        html = h.client.get("/").get_data(as_text=True)
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html

    def test_상세_페이지에_발행_불가_사유(self, h):
        h.login()
        html = h.client.get("/posts/3").get_data(as_text=True)
        assert "3000" in html
        assert 'action="/posts/3/publish"' not in html

    def test_발행_가능한_게시물은_발행_버튼(self, h):
        h.login()
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/publish"' in html

    def test_없는_게시물은_404(self, h):
        h.login()
        assert h.client.get("/posts/999").status_code == 404


class TestManualPublish:
    def test_발행_요청은_작업_페이지로_이동하고_결과_표시(self, h):
        h.login()
        resp = h.client.post("/posts/2/publish", data={"csrf_token": h.csrf("/posts/2")})
        assert resp.status_code == 302
        job_id = resp.headers["Location"].rsplit("/", 1)[-1]
        h.runner.wait(job_id, timeout=5)
        html = h.client.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert "발행 완료" in html
        assert "https://blog.tistory.com/2" in html
        assert h.published_rows == [2]

    def test_CSRF_없는_발행_요청_거부(self, h):
        h.login()
        assert h.client.post("/posts/2/publish").status_code == 400
        assert h.published_rows == []

    def test_진행중_작업이_있으면_새_발행_거부(self):
        release = threading.Event()

        def slow(row):
            release.wait(5)
            return ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "발행 완료")

        h = Harness(publish=slow)
        h.login()
        token = h.csrf("/posts/2")
        first = h.client.post("/posts/2/publish", data={"csrf_token": token})
        second = h.client.post(
            "/posts/2/publish", data={"csrf_token": token}, follow_redirects=True,
        )
        assert "이미 진행 중" in second.get_data(as_text=True)
        release.set()
        h.runner.wait(first.headers["Location"].rsplit("/", 1)[-1], timeout=5)

    def test_실행중_작업_페이지는_자동_새로고침(self):
        release = threading.Event()

        def slow(row):
            release.wait(5)
            return ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "발행 완료")

        h = Harness(publish=slow)
        h.login()
        resp = h.client.post("/posts/2/publish", data={"csrf_token": h.csrf("/posts/2")})
        job_path = resp.headers["Location"]
        html = h.client.get(job_path).get_data(as_text=True)
        assert 'http-equiv="refresh"' in html
        release.set()
        h.runner.wait(job_path.rsplit("/", 1)[-1], timeout=5)

    def test_없는_작업은_404(self, h):
        h.login()
        assert h.client.get("/jobs/unknown").status_code == 404


class TestSecurityHeaders:
    def test_보안_헤더(self, h):
        resp = h.client.get("/login")
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert "no-store" in resp.headers["Cache-Control"]

    def test_세션_쿠키_플래그(self, h):
        resp = h.login()
        cookie = resp.headers.get("Set-Cookie", "")
        assert "HttpOnly" in cookie
        assert "SameSite=Strict" in cookie

    def test_http_https가_아닌_URL은_링크로_렌더링하지_않음(self, h):
        h.login()
        for path in ("/", "/posts/5"):
            html = h.client.get(path).get_data(as_text=True)
            assert 'href="javascript:' not in html, path
        detail = h.client.get("/posts/4").get_data(as_text=True)
        assert 'href="https://blog.tistory.com/4"' in detail

    def test_허용되지_않은_Host_헤더_거부(self):
        h = Harness(allowed_hosts=frozenset({"127.0.0.1:8787"}))
        assert h.client.get("/login", headers={"Host": "127.0.0.1:8787"}).status_code == 200
        rebound = h.client.get("/login", headers={"Host": "rebind.evil.example:8787"})
        assert rebound.status_code == 400

    def test_favicon은_로그인_없이_빈_응답(self, h):
        assert h.client.get("/favicon.ico").status_code == 204


class TestJobResultUrl:
    def test_작업_결과의_비정상_URL은_링크로_렌더링하지_않음(self):
        def hostile(row):
            return ManualPublishResult(
                ManualPublishOutcome.PUBLISHED, row, "발행 완료", url="javascript:alert(1)",
            )

        h = Harness(publish=hostile)
        h.login()
        resp = h.client.post("/posts/2/publish", data={"csrf_token": h.csrf("/posts/2")})
        job_path = resp.headers["Location"]
        h.runner.wait(job_path.rsplit("/", 1)[-1], timeout=5)
        assert 'href="javascript:' not in h.client.get(job_path).get_data(as_text=True)


def test_brand_label이_화면에_표시된다():
    repo = InMemoryPostRepository([_post(2, "MCP란")])
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(repo),
        job_runner=PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
        ),
        secret_key="test-secret-key-0123456789",
        brand_label="통합 블로그 포탈",
    )
    app.config["TESTING"] = True
    html = app.test_client().get("/login").get_data(as_text=True)
    assert re.search(r"<title>[^<]*통합 블로그 포탈[^<]*</title>", html)


def test_상세_화면에_본문이_이스케이프되어_보인다():
    post = _post(2, "MCP란")
    post.content = PostContent(
        title="MCP란?",
        body_markdown="## 소제목\n\n본문 <img src=x onerror=alert(1)>\n\n" + "읽고, " * 6,
    )
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(InMemoryPostRepository([post])),
        job_runner=PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
        ),
        secret_key="test-secret-key-0123456789",
    )
    app.config["TESTING"] = True
    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
    html = client.get("/posts/2").get_data(as_text=True)
    assert re.search(r'<pre class="body">## 소제목\n\n본문 &lt;img', html)
    assert "AI 문체" in html and "연결어미 뒤 쉼표" in html  # 생성 글 문체 점검 표시


def test_상세_화면에_검증_의견이_보인다():
    post = _post(2, "런웨이 AI")
    post.verification_note = "크레딧 수치가 근거와 다름 — 확인할 문장: 「초당 12크레딧」"
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(InMemoryPostRepository([post])),
        job_runner=PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
        ),
        secret_key="test-secret-key-0123456789",
    )
    app.config["TESTING"] = True
    client = app.test_client()
    token = re.search(r'name="csrf_token" value="([^"]+)"',
                      client.get("/login").get_data(as_text=True)).group(1)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
    html = client.get("/posts/2").get_data(as_text=True)
    assert "검증 의견" in html and "「초당 12크레딧」" in html


def test_네이버_상세는_키워드_반복_과다를_경고한다():
    post = _post(2, "AI 챗봇")
    post.content = PostContent(title="AI 챗봇", body_markdown="AI 챗봇 설명. " * 7)
    for limit, shown in ((6, True), (None, False)):
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(InMemoryPostRepository([post])),
            job_runner=PublishJobRunner(
                publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            ),
            secret_key="test-secret-key-0123456789",
            keyword_limit=limit,
        )
        app.config["TESTING"] = True
        client = app.test_client()
        token = re.search(r'name="csrf_token" value="([^"]+)"',
                          client.get("/login").get_data(as_text=True)).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
        html = client.get("/posts/2").get_data(as_text=True)
        assert ("7회 — 6회 이하로" in html) is shown
    assert "<img src=x" not in html


class TestPhotoUpload:
    def _upload(self, h, data=b"img"):
        return h.client.post("/posts/2/photo", content_type="multipart/form-data", data={
            "csrf_token": h.csrf("/posts/2"), "photo": (io.BytesIO(data), "p.jpg"),
        })

    def test_사진을_올리면_본문에_표시가_들어간다(self):
        saved: list[bytes] = []
        h = Harness(photo_store=lambda data: saved.append(data) or "a1.jpg")
        h.login()
        resp = self._upload(h)
        assert resp.status_code == 302 and resp.headers["Location"] == "/posts/2"
        assert saved == [b"img"]
        body = next(p for p in h.repo.find_all() if p.row_index == 2).content.body_markdown
        assert body.endswith("[[사진:a1.jpg]]")

    def test_이미지가_아니면_거부한다(self):
        h = Harness(photo_store=lambda data: None)
        h.login()
        assert self._upload(h, b"not image").status_code == 400

    def test_편집_화면에_업로드_폼이_있다(self):
        h = Harness(photo_store=lambda data: "a1.jpg")
        h.login()
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/photo"' in html and 'enctype="multipart/form-data"' in html

    def test_사진_저장소가_없으면_업로드도_없다(self, h):
        h.login()
        assert 'action="/posts/2/photo"' not in h.client.get("/posts/2").get_data(as_text=True)
        assert self._upload(h).status_code == 404


class TestInProgressHidden:
    def test_진행_중_상태는_목록과_상태_칸에서_숨긴다(self, h):
        next(p for p in h.repo.find_all() if p.row_index == 6).status = PostStatus.PUBLISHING
        h.login()
        html = h.client.get("/").get_data(as_text=True)
        assert "실패 글" not in html
        assert not any(f"stat-{s}" in html for s in ("generating", "publishing", "revising"))


class TestGenerateOne:
    def _harness(self, status):
        h = Harness(generate=lambda row: ManualPublishResult(
            ManualPublishOutcome.GENERATED, row, "생성 완료"))
        next(p for p in h.repo.find_all() if p.row_index == 2).status = status
        h.login()
        return h

    def test_대기_글에는_본문_생성_버튼이_있고_그_글만_생성한다(self):
        h = self._harness(PostStatus.WAITING)
        assert 'action="/posts/2/generate"' in h.client.get("/posts/2").get_data(as_text=True)
        resp = h.client.post("/posts/2/generate", data={"csrf_token": h.csrf("/posts/2")})
        assert resp.status_code == 302 and "/jobs/" in resp.headers["Location"]

    def test_대기가_아니면_본문_생성이_없다(self):
        h = self._harness(PostStatus.PENDING)
        assert 'action="/posts/2/generate"' not in h.client.get("/posts/2").get_data(as_text=True)
        assert h.client.post("/posts/2/generate",
                             data={"csrf_token": h.csrf("/posts/2")}).status_code == 409


class TestDocCapture:
    def test_공식_문서_캡처를_넣는다(self):
        h = Harness(doc_capture=lambda urls: [(urls[0], "d1.jpg")] if urls else [])
        post = next(p for p in h.repo.find_all() if p.row_index == 2)
        post.content = PostContent(title="t", body_markdown="본문",
                                   references='["https://a.com/doc"]')
        h.login()
        assert 'action="/posts/2/doc-capture"' in h.client.get("/posts/2").get_data(as_text=True)
        resp = h.client.post("/posts/2/doc-capture", data={"csrf_token": h.csrf("/posts/2")})
        assert resp.status_code == 302
        body = next(p for p in h.repo.find_all() if p.row_index == 2).content.body_markdown
        assert "[[사진:d1.jpg]]" in body and "출처: https://a.com/doc" in body

    def _harness(self, references=""):
        tried: list[list[str]] = []

        def capture(urls):
            tried.append(urls)
            return [(urls[0], "d1.jpg")] if urls else []
        h = Harness(doc_capture=capture)
        post = next(p for p in h.repo.find_all() if p.row_index == 2)
        post.content = PostContent(title="t", body_markdown="본문", references=references)
        h.login()
        return h, tried

    def test_다시_생성은_올린_사진이_사라진다고_경고한다(self):
        h, _ = self._harness()
        post = next(p for p in h.repo.find_all() if p.row_index == 2)
        post.content = PostContent(title="t", body_markdown="본문\n\n[[사진:a1.jpg]]")
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/regenerate"' in html
        assert "올린 사진·캡처 표시도 사라집니다" in html

    def test_다시_생성_경고는_본문_내용과_상관없이_보인다(self):
        h, _ = self._harness()
        post = next(p for p in h.repo.find_all() if p.row_index == 2)
        post.content = PostContent(title="t", body_markdown="본문\n\n[[직접 해 보니]]")
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert "본문 전체가 새 초안으로 바뀝니다" in html
        assert "직접 쓴 경험" not in html

    def test_참고자료_주소를_화면에_보여준다(self):
        h, _ = self._harness('["https://a.com/doc"]')
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert "https://a.com/doc" in html and 'name="url"' in html

    def test_직접_넣은_주소로_캡처한다(self):
        h, tried = self._harness()
        h.client.post("/posts/2/doc-capture",
                      data={"csrf_token": h.csrf("/posts/2"), "url": " https://x.com/help "})
        assert tried == [["https://x.com/help"]]
        body = next(p for p in h.repo.find_all() if p.row_index == 2).content.body_markdown
        assert "출처: https://x.com/help" in body

    def test_주소가_하나도_없으면_어디를_채울지_알려준다(self):
        h, tried = self._harness()
        resp = h.client.post("/posts/2/doc-capture", data={"csrf_token": h.csrf("/posts/2")},
                             follow_redirects=True)
        assert tried == []
        assert "참고자료(시트 O열)가 비어" in resp.get_data(as_text=True)

    def test_http가_아닌_주소는_캡처하지_않는다(self):
        h, tried = self._harness()
        resp = h.client.post("/posts/2/doc-capture",
                             data={"csrf_token": h.csrf("/posts/2"), "url": "file:///etc/passwd"},
                             follow_redirects=True)
        assert tried == []
        assert "http(s) 주소" in resp.get_data(as_text=True)

    def test_템빨_글은_캡처_버튼이_없고_서버도_거부한다(self):
        # 넥슨 화면 캡처는 허가 전이라 금지 — 숨긴 버튼을 우회한 직접 요청도 막는다
        h, tried = self._harness('["https://temppal.nexon.com/guide"]')
        post = next(p for p in h.repo.find_all() if p.row_index == 2)
        post.content_type = "템빨"
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/doc-capture"' not in html
        assert "공식 문서 캡처를 쓸 수 없습니다" in html
        resp = h.client.post("/posts/2/doc-capture",
                             data={"csrf_token": h.csrf("/posts/2"),
                                   "url": "https://temppal.nexon.com/guide"})
        assert resp.status_code == 403
        assert tried == []
        assert post.content.body_markdown == "본문"

    def test_D열이_다른_유형이면_캡처_버튼이_그대로다(self):
        h, tried = self._harness('["https://a.com/doc"]')
        next(p for p in h.repo.find_all() if p.row_index == 2).content_type = "활용법"
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/doc-capture"' in html
        assert "공식 문서 캡처를 쓸 수 없습니다" not in html
        h.client.post("/posts/2/doc-capture", data={"csrf_token": h.csrf("/posts/2")})
        assert tried == [["https://a.com/doc"]]

    def test_캡처_기능이_없으면_버튼도_없다(self, h):
        h.login()
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/doc-capture"' not in html


class TestEditPost:
    def _edit(self, h, row=2, **fields):
        data = {"title": "새 제목", "category": "TechNova", "tags": "a, b",
                "body": "새 본문", "csrf_token": h.csrf(f"/posts/{row}")}
        data.update(fields)
        return h.client.post(f"/posts/{row}/edit", data=data)

    def _row(self, h, row):
        return next(p for p in h.repo.find_all() if p.row_index == row)

    def test_발행대기_글에는_편집_폼이_있다(self, h):
        h.login()
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert 'action="/posts/2/edit"' in html
        assert "<textarea" in html

    def test_발행된_글도_편집_폼이_있다(self, h):
        h.login()
        assert 'action="/posts/4/edit"' in h.client.get("/posts/4").get_data(as_text=True)

    def test_편집하면_저장하고_상세로_돌아간다(self, h):
        h.login()
        resp = self._edit(h)
        assert resp.status_code == 302 and resp.headers["Location"] == "/posts/2"
        post = self._row(h, 2)
        assert (post.content.title, post.category, post.content.body_markdown) == (
            "새 제목", "TechNova", "새 본문",
        )
        assert "저장했습니다" in h.client.get("/posts/2").get_data(as_text=True)

    def test_CSRF_없는_편집은_거부(self, h):
        h.login()
        resp = h.client.post("/posts/2/edit", data={"title": "x", "body": "y"})
        assert resp.status_code == 400
        assert self._row(h, 2).content.title == "OpenTelemetry 구축 제목"

    def test_제목이나_본문이_비면_저장하지_않는다(self, h):
        h.login()
        resp = self._edit(h, title="  ")
        assert resp.status_code == 400
        assert self._row(h, 2).content.title == "OpenTelemetry 구축 제목"

    def test_너무_긴_값은_저장하지_않는다(self, h):
        h.login()
        assert self._edit(h, title="가" * 151).status_code == 400

    def test_발행된_글을_고치면_수정대기로_바뀐다(self, h):
        h.login()
        resp = self._edit(h, row=4)
        assert resp.status_code == 302
        post = self._row(h, 4)
        assert post.content.title == "새 제목"
        assert post.status == PostStatus.REVISION_PENDING
        assert "수정대기로 바꿨습니다" in h.client.get("/posts/4").get_data(as_text=True)

    def test_편집한_제목도_이스케이프(self, h):
        h.login()
        self._edit(h, title="<img src=x onerror=alert(1)>")
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert "<img src=x" not in html

    def test_실패_글은_발행대기로_되돌린다(self, h):
        h.login()
        html = h.client.get("/posts/6").get_data(as_text=True)
        assert 'action="/posts/6/restore"' in html
        resp = h.client.post("/posts/6/restore", data={"csrf_token": h.csrf("/posts/6")})
        assert resp.status_code == 302
        post = self._row(h, 6)
        assert post.status == PostStatus.PENDING and post.error_message == ""

    def test_본문을_고치면_검수_승인_버튼이_생기고_승인하면_발행_가능(self, h):
        h.login()
        self._edit(h, body="y" * 3500)
        html = h.client.get("/posts/2").get_data(as_text=True)
        assert "재검증 필요" in html
        assert 'action="/posts/2/approve"' in html

        resp = h.client.post("/posts/2/approve", data={"csrf_token": h.csrf("/posts/2")})

        assert resp.status_code == 302
        assert self._row(h, 2).publish_blockers() == []
        assert 'action="/posts/2/approve"' not in h.client.get("/posts/2").get_data(as_text=True)

    def test_발행대기_글은_되돌리기_버튼이_없고_요청도_거부(self, h):
        h.login()
        assert 'action="/posts/2/restore"' not in h.client.get("/posts/2").get_data(as_text=True)
        resp = h.client.post("/posts/2/restore", data={"csrf_token": h.csrf("/posts/2")})
        assert resp.status_code == 409


class TestPreviewAndDraft:
    def _app(self, draft_calls):
        repo = InMemoryPostRepository([_post(2, "MCP란")])

        def draft(row):
            draft_calls.append(row)
            return ManualPublishResult(ManualPublishOutcome.DRAFTED, row, "임시저장 완료")

        runner = PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            draft=draft,
        )
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(repo),
            job_runner=runner,
            secret_key="test-secret-key-0123456789",
            clock=lambda: NOON,  # 자동 실행 20분 전이면 임시저장 시험이 거부된다
            preview=lambda post: f'<div class="photo">사진</div><p class="c">{post.keyword}</p>',
        )
        app.config["TESTING"] = True
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
        return client, runner

    def _token(self, client, path):
        html = client.get(path).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def test_상세에_미리보기_링크와_임시저장_시험_버튼(self):
        client, _ = self._app([])
        html = client.get("/posts/2").get_data(as_text=True)
        assert 'href="/posts/2/preview"' in html
        assert 'action="/posts/2/draft"' in html

    def test_미리보기는_변환된_HTML을_보여준다(self):
        client, _ = self._app([])
        html = client.get("/posts/2/preview").get_data(as_text=True)
        assert '<div class="photo">사진</div><p class="c">MCP란</p>' in html

    def test_임시저장_시험은_작업으로_돌고_결과를_보여준다(self):
        calls: list[int] = []
        client, runner = self._app(calls)
        resp = client.post("/posts/2/draft", data={"csrf_token": self._token(client, "/posts/2")})
        job_id = resp.headers["Location"].rsplit("/", 1)[-1]
        runner.wait(job_id, timeout=5)
        html = client.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert calls == [2]
        assert "임시저장 완료" in html and "notice-success" in html
        assert "임시저장 시험" in html

    def test_CSRF_없는_임시저장_시험은_거부(self):
        calls: list[int] = []
        client, _ = self._app(calls)
        assert client.post("/posts/2/draft").status_code == 400
        assert calls == []


class _FakeDesk:
    source = "네이버 검색량"

    def __init__(self):
        self.registered: list[str] = []

    def suggest(self):
        from src.interface.web.app import KeywordIdea

        return [KeywordIdea("RAG란", "월 1,200회 · AI 실무"), KeywordIdea("<b>XSS</b>란")]

    def register(self, keyword):
        from src.application.use_cases.register_keyword import DuplicateKeywordError

        if keyword == "MCP란":
            raise DuplicateKeywordError(keyword, "MCP란")
        self.registered.append(keyword)
        return 7


class TestKeywords:
    def _client(self):
        desk = _FakeDesk()
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(InMemoryPostRepository([])),
            job_runner=PublishJobRunner(
                publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            ),
            secret_key="test-secret-key-0123456789",
            keywords=desk,
        )
        app.config["TESTING"] = True
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
        return client, desk

    def _post(self, client, keyword):
        html = client.get("/keywords").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return client.post("/keywords", data={"keyword": keyword, "csrf_token": token})

    def test_추천_목록과_등록_버튼(self):
        client, _ = self._client()
        html = client.get("/keywords").get_data(as_text=True)
        assert 'value="RAG란"' in html
        assert "<b>XSS</b>" not in html and "&lt;b&gt;XSS" in html
        assert "월 1,200회 · AI 실무" in html and "네이버 검색량" in html
        assert 'href="/keywords"' in client.get("/").get_data(as_text=True)

    def test_키워드_입력란에_label이_연결된다(self):
        client, _ = self._client()
        html = client.get("/keywords").get_data(as_text=True)
        assert re.search(r'<input[^>]*name="keyword"[^>]*aria-label="[^"]+"', html)

    def test_추천_등록_버튼은_키워드별로_이름이_다르다(self):
        client, _ = self._client()
        html = client.get("/keywords").get_data(as_text=True)
        assert re.search(r'<button[^>]*aria-label="RAG란 등록"', html)

    def test_추천_표는_격자_세로선_없는_plain_표다(self):
        client, _ = self._client()
        html = client.get("/keywords").get_data(as_text=True)
        assert '<table class="plain">' in html

    def test_등록하면_행_번호를_알려준다(self):
        client, desk = self._client()
        resp = self._post(client, "  감마 AI PPT 만들기 ")
        assert resp.status_code == 302
        assert desk.registered == ["감마 AI PPT 만들기"]
        assert "7행" in client.get("/keywords").get_data(as_text=True)

    def test_중복이면_겹친_키워드를_보여주고_등록하지_않는다(self):
        client, desk = self._client()
        self._post(client, "MCP란")
        assert desk.registered == []
        assert "이미 있는" in client.get("/keywords").get_data(as_text=True)

    @pytest.mark.parametrize("keyword", ["", "   ", "가" * 61])
    def test_빈_값이나_너무_긴_키워드는_거부(self, keyword):
        client, desk = self._client()
        assert self._post(client, keyword).status_code == 400
        assert desk.registered == []

    def test_CSRF_없는_등록은_거부(self):
        client, desk = self._client()
        assert client.post("/keywords", data={"keyword": "x"}).status_code == 400
        assert desk.registered == []


class TestGenerate:
    def _client(self, calls):
        def generate(row):
            calls.append(row)
            return ManualPublishResult(
                ManualPublishOutcome.GENERATED, row, "생성 완료 — 발행대기 3건 (+2)",
            )

        runner = PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            generate=generate,
        )
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(InMemoryPostRepository([])),
            job_runner=runner,
            secret_key="test-secret-key-0123456789",
        )
        app.config["TESTING"] = True
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
        return client, runner

    def test_목록에_지금_생성_버튼(self):
        client, _ = self._client([])
        assert 'action="/generate"' in client.get("/").get_data(as_text=True)

    def test_생성은_작업으로_돌고_목록으로_돌아가는_링크(self):
        calls: list[int] = []
        client, runner = self._client(calls)
        html = client.get("/").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        resp = client.post("/generate", data={"csrf_token": token})
        job_id = resp.headers["Location"].rsplit("/", 1)[-1]
        runner.wait(job_id, timeout=5)
        page = client.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert calls == [0]
        assert "글 생성" in page and "notice-success" in page and "발행대기 3건" in page
        assert 'href="/"' in page

    def test_CSRF_없는_생성은_거부(self):
        calls: list[int] = []
        client, _ = self._client(calls)
        assert client.post("/generate").status_code == 400
        assert calls == []


def _status_client(daily_limit):
    from datetime import datetime

    published = _post(4, "오늘 글", PostStatus.PUBLISHED)
    published.published_url = "https://blog.naver.com/a/4"
    published.published_at = datetime.now()
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(InMemoryPostRepository([published, _post(2, "대기")])),
        job_runner=PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
        ),
        secret_key="test-secret-key-0123456789",
        daily_limit=daily_limit,
    )
    app.config["TESTING"] = True
    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
    return client.get("/").get_data(as_text=True)


def test_목록_위에_오늘_발행_현황과_최근_발행():
    html = _status_client(daily_limit=15)
    assert "오늘 발행 1 / 15" in html
    assert 'href="https://blog.naver.com/a/4"' in html and "오늘 글" in html
    assert "내일" not in html


def test_한도를_채우면_내일_다시_가능하다고_알린다():
    assert "내일 다시 발행할 수 있습니다" in _status_client(daily_limit=1)


def test_생성_기능이_없는_앱에는_버튼도_경로도_없다(h):
    h.login()
    assert 'action="/generate"' not in h.client.get("/").get_data(as_text=True)
    resp = h.client.post("/generate", data={"csrf_token": h.csrf("/")})
    assert resp.status_code == 404


def test_미리보기와_시험이_없는_앱에는_버튼도_없다(h):
    h.login()
    html = h.client.get("/posts/2").get_data(as_text=True)
    assert "/preview" not in html and "/draft" not in html
    assert h.client.get("/posts/2/preview").status_code == 404


@pytest.mark.parametrize(("now", "expected"), [
    (datetime(2026, 9, 28, 8, 45), "09:00"),   # 이미 시작한 08:30은 락이 거부
    (datetime(2026, 9, 28, 13, 50), "14:00"),
    (datetime(2026, 9, 28, 14, 20), None),     # 14:30 submit-index 제거 — 오후 발행을 막지 않는다
    (datetime(2026, 9, 28, 23, 50), "00:00"),  # 자정을 넘는 실행
    (datetime(2026, 9, 28, 12, 0), None),
    (datetime(2026, 9, 28, 9, 0, 30), None),   # 이미 시작한 실행은 락이 막는다
])
def test_자동_실행_직전인지(now, expected):
    found = automation_soon(now)
    assert (found.strftime("%H:%M") if found else None) == expected


def test_자동_실행_직전에는_발행을_막는다():
    h = Harness(now=datetime(2026, 9, 28, 8, 50))
    h.login()
    resp = h.client.post("/posts/2/publish", data={"csrf_token": h.csrf("/posts/2")},
                         follow_redirects=True)
    assert "09:00 자동 실행" in resp.get_data(as_text=True)
    assert h.published_rows == []


def _revise_harness(now=NOON):
    revised: list[int] = []

    def revise(row: int) -> ManualPublishResult:
        revised.append(row)
        return ManualPublishResult(ManualPublishOutcome.REVISED, row, "수정 발행 완료")

    h = Harness(revise=revise, now=now)
    h.login()
    post = next(p for p in h.repo.find_all() if p.row_index == 4)
    post.status = PostStatus.REVISION_PENDING
    post.entry_id = "4"
    return h, revised


def test_수정대기_글은_수정_발행으로_작업을_돌린다():
    h, revised = _revise_harness()
    assert 'action="/posts/4/revise"' in h.client.get("/posts/4").get_data(as_text=True)
    resp = h.client.post("/posts/4/revise", data={"csrf_token": h.csrf("/posts/4")})
    job_id = resp.headers["Location"].rsplit("/", 1)[-1]
    h.runner.wait(job_id, timeout=5)
    assert revised == [4]
    assert "수정 발행" in h.client.get(f"/jobs/{job_id}").get_data(as_text=True)


def test_수정대기가_아니면_수정_발행_버튼이_없다():
    h, _ = _revise_harness()
    assert "/revise" not in h.client.get("/posts/2").get_data(as_text=True)


def test_수정_발행_기능이_없는_앱은_404():
    h = Harness()
    h.login()
    resp = h.client.post("/posts/4/revise", data={"csrf_token": h.csrf("/posts/4")})
    assert resp.status_code == 404


def test_자동_실행_직전에는_수정_발행도_막는다():
    h, revised = _revise_harness(now=datetime(2026, 9, 28, 9, 50))
    resp = h.client.post("/posts/4/revise", data={"csrf_token": h.csrf("/posts/4")},
                         follow_redirects=True)
    assert "10:00 자동 실행" in resp.get_data(as_text=True)
    assert revised == []


class TestNaverLogin:
    def _client(self, calls, now=NOON):
        def login(row):
            calls.append(row)
            return ManualPublishResult(ManualPublishOutcome.LOGGED_IN, row, "네이버 로그인 성공")

        runner = PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            login=login,
        )
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(InMemoryPostRepository([])),
            job_runner=runner,
            secret_key="test-secret-key-0123456789",
            clock=lambda: now,
        )
        app.config["TESTING"] = True
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
        return client, runner

    def _token(self, client):
        html = client.get("/").get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def test_네이버_대시보드에만_버튼이_있다(self):
        client, _ = self._client([])
        assert 'action="/relogin"' in client.get("/").get_data(as_text=True)
        h = Harness()
        h.login()
        assert 'action="/relogin"' not in h.client.get("/").get_data(as_text=True)
        assert h.client.post("/relogin", data={"csrf_token": h.csrf("/")}).status_code == 404

    def test_버튼_문구는_앱이_정한다(self):
        client, _ = self._client([])
        html = client.get("/").get_data(as_text=True)
        assert "다시 로그인</button>" in html
        assert 'class="actions"' in html

    def test_로그인은_작업으로_돈다(self):
        calls: list[int] = []
        client, runner = self._client(calls)
        resp = client.post("/relogin", data={"csrf_token": self._token(client)})
        job_id = resp.headers["Location"].rsplit("/", 1)[-1]
        job = runner.wait(job_id, timeout=5)
        assert job.result.outcome is ManualPublishOutcome.LOGGED_IN and calls == [0]
        html = client.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert "notice-success" in html and "네이버 로그인" in html

    def test_CSRF_없으면_거부(self):
        calls: list[int] = []
        client, _ = self._client(calls)
        assert client.post("/relogin").status_code == 400
        assert calls == []

    def test_자동_실행_직전에는_거부(self):
        calls: list[int] = []
        client, _ = self._client(calls, now=datetime(2026, 9, 28, 8, 50))
        resp = client.post("/relogin", data={"csrf_token": self._token(client)},
                           follow_redirects=True)
        assert "09:00 자동 실행" in resp.get_data(as_text=True) and calls == []


def test_아침_점검_시각도_자동_실행으로_본다():
    found = automation_soon(datetime(2026, 9, 28, 7, 20))
    assert found is not None and found.strftime("%H:%M") == "07:30"


def test_미발행_글은_다시_생성과_보관():
    h = Harness()
    h.login()
    detail = h.client.get("/posts/2").get_data(as_text=True)
    assert 'action="/posts/2/regenerate"' in detail and 'action="/posts/2/archive"' in detail
    published = h.client.get("/posts/4").get_data(as_text=True)
    assert "/regenerate" not in published and "/archive" not in published

    h.client.post("/posts/2/archive", data={"csrf_token": h.csrf("/posts/2")})
    assert next(p for p in h.repo.find_all() if p.row_index == 2).status == PostStatus.HOLD
    h.client.post("/posts/2/regenerate", data={"csrf_token": h.csrf("/posts/2")})
    assert next(p for p in h.repo.find_all() if p.row_index == 2).status == PostStatus.WAITING

    resp = h.client.post("/posts/4/regenerate", data={"csrf_token": h.csrf("/posts/4")})
    assert resp.status_code == 409
    assert h.client.post("/posts/2/archive").status_code == 400  # CSRF 없음


class TestHubTabs:
    def test_단독_실행에는_탭이_없다(self, h):
        h.login()
        assert 'class="tabs"' not in h.client.get("/").get_data(as_text=True)

    def test_통합_실행은_현재_블로그_탭을_강조한다(self):
        h = Harness(hub_tab="tistory")
        h.login()
        html = h.client.get("/").get_data(as_text=True)
        assert '<a href="/naver/">네이버</a>' in html
        assert '<a href="/tistory/" aria-current="page">티스토리</a>' in html

    def test_로그인_전에는_탭이_없다(self):
        h = Harness(hub_tab="naver")
        assert 'class="tabs"' not in h.client.get("/login").get_data(as_text=True)

    def test_모르는_탭은_거부(self):
        with pytest.raises(ValueError):
            Harness(hub_tab="wordpress")

    def test_세션_쿠키는_루트_경로(self, h):
        cookie = h.login().headers["Set-Cookie"]
        assert re.search(r"Path=/(;|$)", cookie), cookie


class TestRawPreview:
    BODY = ('<div class="naver-cta" style="background:#f8f9fa">'
            '<a href="https://blog.naver.com/x">네이버 블로그 이웃 추가</a></div>')

    def test_티스토리_미리보기는_sandbox_CSP로_최종_HTML을_그대로(self):
        h = Harness(preview=lambda post: self.BODY, preview_raw=True)
        h.login()
        resp = h.client.get("/posts/2/preview")
        assert resp.status_code == 200
        csp = resp.headers["Content-Security-Policy"]
        assert csp.startswith("sandbox; default-src 'none'; style-src 'unsafe-inline'")
        html = resp.get_data(as_text=True)
        assert self.BODY in html
        assert "2행 미리보기" in html
        assert 'href="/posts/2"' not in html  # 링크는 sandbox·SameSite=Strict로 로그인에 튕김

    def test_네이버_미리보기는_기존_CSP(self):
        h = Harness(preview=lambda post: "<p>본문</p>")
        h.login()
        resp = h.client.get("/posts/2/preview")
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]

    def test_다른_페이지는_기존_CSP(self):
        h = Harness(preview=lambda post: self.BODY, preview_raw=True)
        h.login()
        assert "default-src 'self'" in h.client.get("/").headers["Content-Security-Policy"]


class TestApproveHint:
    """로그인 작업 화면의 승인 안내는 블로그마다 다르다 — 티스토리에 네이버가 나오면 안 된다."""

    def _running_login_page(self, **app_kwargs):
        release = threading.Event()

        def login(row):
            release.wait(5)
            return ManualPublishResult(ManualPublishOutcome.LOGGED_IN, row, "완료")

        runner = PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            login=login,
        )
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(InMemoryPostRepository([])),
            job_runner=runner,
            secret_key="test-secret-key-0123456789",
            clock=lambda: NOON,
            **app_kwargs,
        )
        app.config["TESTING"] = True
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
        token = re.search(r'name="csrf_token" value="([^"]+)"',
                          client.get("/").get_data(as_text=True)).group(1)
        resp = client.post("/relogin", data={"csrf_token": token})
        page = client.get(resp.headers["Location"]).get_data(as_text=True)
        release.set()
        return page

    def test_앱이_정한_승인_안내가_나온다(self):
        page = self._running_login_page(approve_hint="카카오톡에서 로그인 요청을 승인하세요.")
        assert "카카오톡에서 로그인 요청을 승인하세요." in page
        assert "네이버" not in page

    def test_기본_안내는_특정_앱_이름을_쓰지_않는다(self):
        page = self._running_login_page()
        assert "승인하세요" in page
        assert "네이버" not in page


def _paging_client(rows, after_write=None):
    repo = InMemoryPostRepository([
        _post(row, f"글{row:03d}", PostStatus.PUBLISHED if row % 2 else PostStatus.PENDING)
        for row in range(2, rows + 2)
    ])
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(repo),
        job_runner=PublishJobRunner(
            publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
        ),
        secret_key="test-secret-key-0123456789",
        edit_post=EditPostUseCase(repo),
        clock=lambda: NOON,
        after_write=after_write,
    )
    app.config["TESTING"] = True
    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
    return client


def _rows(html):
    return [int(r) for r in re.findall(r'<div class="kw">글(\d+)</div>', html)]


class TestListPaging:
    def test_첫_쪽은_최신_50행(self):
        html = _paging_client(120).get("/").get_data(as_text=True)
        rows = _rows(html)
        assert len(rows) == 50 and rows[0] == 121 and rows[-1] == 72
        assert "1 / 3쪽" in html

    def test_쪽_링크는_JS없이_GET_쿼리로_필터와_검색을_유지한다(self):
        client = _paging_client(120)
        html = client.get("/?status=발행완료&q=글&page=1").get_data(as_text=True)
        nxt = re.search(r'<a[^>]*rel="next"[^>]*href="([^"]+)"', html) or re.search(
            r'<a[^>]*href="([^"]+)"[^>]*rel="next"', html)
        assert nxt, "다음 쪽 링크 없음"
        href = nxt.group(1).replace("&amp;", "&")
        assert "page=2" in href and "q=" in href and "status=" in href
        second = client.get(href).get_data(as_text=True)
        assert all(r % 2 for r in _rows(second))  # 발행완료(홀수 행)만
        assert "2 / 2쪽" in second
        assert "<script" not in second

    def test_집계_타일은_필터와_쪽에_상관없이_전체_기준(self):
        html = _paging_client(120).get("/?status=발행완료&page=2").get_data(as_text=True)
        assert re.search(r'전체</span><span class="stat-value">120<', html)
        assert re.search(r'발행대기</span>\s*<span class="stat-value">60<', html)

    @pytest.mark.parametrize("page", ["abc", "-1", "0", "999"])
    def test_잘못된_쪽_번호도_화면을_연다(self, page):
        resp = _paging_client(120).get(f"/?page={page}")
        assert resp.status_code == 200 and len(_rows(resp.get_data(as_text=True))) in (20, 50)

    def test_한_쪽이면_쪽_이동을_보이지_않는다(self):
        html = _paging_client(10).get("/").get_data(as_text=True)
        assert 'rel="next"' not in html and "쪽</" not in html


class TestAfterWrite:
    def test_대시보드에서_시트를_고치면_목록_캐시를_비운다(self):
        calls = []
        client = _paging_client(3, after_write=lambda: calls.append(1))
        calls.clear()  # 로그인 POST는 시트를 고치지 않는다
        html = client.get("/posts/2").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/posts/2/archive", data={"csrf_token": token})
        assert calls == [1]

    def test_거부된_요청은_캐시를_비우지_않는다(self):
        calls = []
        client = _paging_client(3, after_write=lambda: calls.append(1))
        calls.clear()
        client.post("/posts/2/archive", data={"csrf_token": "wrong"})
        assert calls == []


class TestKeywordLoading:
    def _client(self, desk):
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=ListPostsUseCase(InMemoryPostRepository([])),
            job_runner=PublishJobRunner(
                publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            ),
            secret_key="test-secret-key-0123456789",
            keywords=desk,
        )
        app.config["TESTING"] = True
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD,
                                    "csrf_token": token})
        return client

    def test_추천이_늦으면_먼저_화면을_주고_meta_refresh로_다시_연다(self):
        gate = threading.Event()

        class SlowDesk(_FakeDesk):
            def suggest(self):
                # 상한을 넉넉히 둔다 — 부하가 크면 로그인(비밀번호 해시)만으로 몇 초가 지나
                # 게이트가 먼저 풀려 버린다. 테스트는 finally의 gate.set()으로 바로 푼다.
                gate.wait(60)
                return super().suggest()

        client = self._client(SlowDesk())
        try:
            html = client.get("/keywords").get_data(as_text=True)
            assert '<meta http-equiv="refresh"' in html
            assert "불러오는 중" in html
            assert 'name="keyword"' in html  # 직접 등록은 바로 쓸 수 있다
        finally:
            gate.set()
        for _ in range(50):
            html = client.get("/keywords").get_data(as_text=True)
            if 'value="RAG란"' in html:
                break
            threading.Event().wait(0.05)
        assert 'value="RAG란"' in html and 'http-equiv="refresh"' not in html

    def test_추천은_한_번만_조회하고_등록한_키워드는_추천에서_뺀다(self):
        class CountingDesk(_FakeDesk):
            calls = 0

            def suggest(self):
                CountingDesk.calls += 1
                return super().suggest()

        desk = CountingDesk()
        client = self._client(desk)
        client.get("/keywords")
        html = client.get("/keywords").get_data(as_text=True)
        assert CountingDesk.calls == 1
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/keywords", data={"keyword": "RAG란", "csrf_token": token})
        assert 'value="RAG란"' not in client.get("/keywords").get_data(as_text=True)


class TestQaFixes:
    def test_세션_없는_POST는_로그인으로_보내고_캐시를_비우지_않는다(self):
        calls = []
        client = _paging_client(3, after_write=lambda: calls.append(1))
        calls.clear()
        anon = client.application.test_client()  # 세션 없음
        resp = anon.post("/posts/2/archive", data={"csrf_token": "x"})
        assert resp.status_code == 302 and "/login" in resp.headers["Location"]
        assert calls == []

    @pytest.mark.parametrize("page", ["%C2%B2", "%D9%A3", "9" * 5000, "1e3", "%202"],
                             ids=["위첨자2", "아랍숫자3", "5000자리", "지수", "공백"])
    def test_이상한_쪽_번호는_1쪽(self, page):
        resp = _paging_client(120).get(f"/?page={page}")
        assert resp.status_code == 200
        assert "1 / 3쪽" in resp.get_data(as_text=True)


FAKE_KEY = "AIzaSyFAKE_traceback-0123456789abcdefghij"


class TestTracebackMasking:
    def _client(self, list_posts):
        app = create_app(
            authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
            list_posts=list_posts,
            job_runner=PublishJobRunner(
                publish=lambda row: ManualPublishResult(ManualPublishOutcome.PUBLISHED, row, "ok"),
            ),
            secret_key="test-secret-key-0123456789",
        )
        app.config["PROPAGATE_EXCEPTIONS"] = False  # 운영처럼 500 응답 + 트레이스백 로그
        client = app.test_client()
        html = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        client.post("/login", data={"username": "admin", "password": PASSWORD,
                                    "csrf_token": token})
        return client

    def test_시트_읽기_실패로_500이_나도_로그에_키가_없다(self, caplog):
        from src.interface.web.cache import RefreshingCache

        def failing_read():
            raise RuntimeError(
                "403 for url: https://sheets.googleapis.com/v4/x?alt=json&key=" + FAKE_KEY)

        listing = RefreshingCache(failing_read, fresh_seconds=30, max_stale_seconds=600,
                                  start=lambda fn: fn())
        repo = InMemoryPostRepository([])
        client = self._client(ListPostsUseCase(repo, snapshot=lambda: listing.get() or []))
        caplog.set_level("INFO")
        resp = client.get("/")
        assert resp.status_code == 500
        assert FAKE_KEY not in resp.get_data(as_text=True)
        assert "Traceback" in caplog.text and "RuntimeError" in caplog.text  # 원인은 남긴다
        assert caplog.text.count("AIza") == 0
        assert "key=***" in caplog.text

    def test_상세_화면_예외도_가린다(self, caplog):
        class Broken:
            def execute(self, query):
                raise ValueError(f"token={FAKE_KEY}")

            def get(self, row_index):
                raise ValueError(f"https://api.telegram.org/bot123456:{FAKE_KEY}/x")

        client = self._client(Broken())
        caplog.set_level("INFO")
        assert client.get("/posts/2").status_code == 500
        assert client.get("/").status_code == 500
        assert caplog.text.count("Traceback") == 2
        assert FAKE_KEY not in caplog.text and "AIza" not in caplog.text


def test_형식이_틀린_로그_호출도_요청을_깨지_않는다(caplog):
    """필터가 getMessage()에서 TypeError를 올리면 그 요청이 500이 된다 — 원문을 가려 쓴다."""
    import logging

    from src.interface.web.app import SecretMaskingFilter

    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "%d broken key=" + FAKE_KEY,
                               ("notanint",), None)
    assert SecretMaskingFilter().filter(record) is True
    assert FAKE_KEY not in record.getMessage() and "broken" in record.getMessage()

    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(InMemoryPostRepository([])),
        job_runner=PublishJobRunner(publish=lambda row: None),
        secret_key="test-secret-key-0123456789",
    )

    @app.get("/broken-log")
    def broken_log():  # type: ignore[no-untyped-def]
        app.logger.error("%d broken", "notanint")
        return "ok"

    client = app.test_client()
    html = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
    assert client.get("/broken-log").status_code == 200


def test_재시작_후_중단_사유와_관리자_재개(tmp_path):
    from src.infrastructure.persistence.json_publish_pause import JsonPublishPause

    path = tmp_path / "pause.json"
    JsonPublishPause(path).pause("2행 <장애> token=secret")
    h = Harness(pause=JsonPublishPause(path))
    route = "/auto-publish/resume"
    h.client.post(route)
    h.login()
    html = h.client.get("/").get_data(as_text=True)
    assert "2행 &lt;장애&gt;" in html and "token=secret" not in html
    assert route in html
    h.client.post(route)
    assert JsonPublishPause(path).reason()
    key = re.search(r'name="pause_id" value="([^"]+)"', html).group(1)
    h.client.post(route, data={"csrf_token": h.csrf("/"), "pause_id": key})
    assert JsonPublishPause(path).reason() is None
    assert route not in h.client.get("/").get_data(as_text=True)


def test_재개_권한_오류는_중단을_유지한다(tmp_path, monkeypatch):
    from src.infrastructure.persistence.json_publish_pause import JsonPublishPause

    pause = JsonPublishPause(tmp_path / "pause.json")
    pause.pause("편집기 장애")
    h = Harness(pause=pause)
    h.login()

    def denied(expected, verify):
        raise PermissionError

    monkeypatch.setattr(pause, "resume", denied)
    response = h.client.post("/auto-publish/resume", data={"csrf_token": h.csrf("/")},
                             follow_redirects=True)
    assert "재개 실패" in response.get_data(as_text=True)
    assert pause.reason() == "편집기 장애"


def test_진행_중_재개_버튼_숨김과_오래된_화면_재개_거부(tmp_path):
    from src.infrastructure.persistence.json_publish_pause import JsonPublishPause

    pause = JsonPublishPause(tmp_path / "pause.json")
    h = Harness(pause=pause)
    h.login()
    route = "/auto-publish/resume"
    with pause.protect(2) as finish:
        assert route not in h.client.get("/").get_data(as_text=True)
        finish("첫 실패")
    html = h.client.get("/").get_data(as_text=True)
    token = re.search(r'name="pause_id" value="([^"]+)"', html).group(1)
    pause.resume()
    pause.pause("새 실패")
    for old in ("", token):
        h.client.post(route, data={"csrf_token": h.csrf("/"), "pause_id": old})
        assert pause.reason() == "새 실패"


@pytest.mark.parametrize("naver", [True, False])
def test_글_상세에_검증_실패_사유와_승인_버튼을_표시한다(naver):
    post = _post(2, "OAuth")
    post.verification_failure = "키워드 반복 과다"
    h = Harness(repo=InMemoryPostRepository([post]), strict_placeholders=naver)
    h.login()

    detail = h.client.get("/posts/2").get_data(as_text=True)
    assert "자동 검증 실패: 키워드 반복 과다" in detail
    assert ">검수 승인</button>" in detail

    response = h.client.post("/posts/2/approve", data={"csrf_token": h.csrf("/posts/2")})

    assert response.status_code == 302
    approved_detail = h.client.get("/posts/2").get_data(as_text=True)
    assert "자동 검증 실패: 키워드 반복 과다" not in approved_detail
    assert ">검수 승인</button>" not in approved_detail
