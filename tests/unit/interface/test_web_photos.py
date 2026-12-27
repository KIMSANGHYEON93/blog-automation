"""대시보드 AI 사진(#20) — 미리 만들기, 프롬프트 복사 버튼, 해제, 승인·발행 차단, CSP."""
from __future__ import annotations

import io
from datetime import time

import pytest

from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.interface.web.photos import PhotoDesk
from tests.unit.application.test_prepare_ai_photos import (
    MemoryChecks,
    RecordingNotifier,
    UploadPhotos,
)
from tests.unit.interface.test_web_app import NOON, Harness, _post

COVER = "OpenTelemetry 구축 cover"  # 2행 본문은 소제목이 없어 대표 1자리


class PhotoWorld:
    def __init__(self, failing=None, upload=False):
        self.photos = UploadPhotos(failing)
        self.checks = MemoryChecks()
        self.notifier = RecordingNotifier()
        repo = InMemoryPostRepository([_post(2, "OpenTelemetry 구축")])
        gate = PhotoGate(self.photos, self.checks)
        prepare = PrepareAiPhotosUseCase(
            repo, gate, self.photos, self.checks, self.notifier, clock=lambda: NOON,
        )
        self.h = Harness(
            repo=repo, auto_publish_time=time(11, 0), photos=prepare.execute,
            photo_store=(lambda data: "up1.jpg") if upload else None,
            photo_desk=PhotoDesk(gate, prepare),
        )
        self.h.login()

    def prepare(self, row=2):
        h = self.h
        resp = h.client.post(f"/posts/{row}/photos/prepare",
                             data={"csrf_token": h.csrf(f"/posts/{row}")})
        job_id = resp.headers["Location"].rsplit("/", 1)[1]
        return h.runner.wait(job_id, timeout=5)

    def page(self, path="/posts/2"):
        return self.h.client.get(path).get_data(as_text=True)


@pytest.fixture
def ok():
    return PhotoWorld()


@pytest.fixture
def failing():
    return PhotoWorld(failing={COVER: "402"}, upload=True)


def test_미리_만들기_전에는_자동_발행_대상_아님_발행_버튼_대신_안내와_만들기_버튼(ok):
    page = ok.page()
    assert 'action="/posts/2/photos/prepare"' in page
    assert "AI 사진 미리 만들기 필요" in page
    assert "자동 발행 대상" not in page
    assert 'action="/posts/2/publish"' not in page


def test_모두_만들면_자동_발행_대상과_발행_버튼이_돌아온다(ok):
    job = ok.prepare()
    assert job.result.outcome.value == "prepared"
    page = ok.page()
    assert "자동 발행 대상" in page and 'action="/posts/2/publish"' in page
    assert "보관한 사진을 재사용" in page
    assert "AI 사진 준비됨" in page
    assert "AI 사진 다시 만들기" in page and "빠진 사진 다시 시도" not in page
    assert "<script" not in page  # 빠진 자리가 없으면 스크립트도 싣지 않는다


def test_실패하면_프롬프트와_복사_버튼_목록_표시와_텔레그램(failing):
    job = failing.prepare()
    assert job.result.outcome.value == "failed"
    page = failing.page()
    assert COVER in page and "오류 402" in page
    assert 'data-copy="prompt-1"' in page and 'id="prompt-1"' in page and "readonly" in page
    assert '<script src="/static/copy.js" defer></script>' in page
    assert "빠진 사진 다시 시도" in page  # qa ④
    assert "자동 발행 대상" not in page
    assert "사진 1장 빠짐" in failing.page("/")
    assert len(failing.notifier.sent) == 1


def test_사진_없이_진행하면_표시가_풀린다(failing):
    failing.prepare()
    h = failing.h
    resp = h.client.post("/posts/2/photos/skip", data={"csrf_token": h.csrf("/posts/2")},
                         follow_redirects=True)
    assert "사진 없이 진행합니다" in resp.get_data(as_text=True)
    assert "자동 발행 대상" in failing.page()
    assert "사진 1장 빠짐" not in failing.page("/")


def test_사진을_올리면_표시가_풀린다(failing):
    failing.prepare()
    h = failing.h
    resp = h.client.post("/posts/2/photo", data={
        "csrf_token": h.csrf("/posts/2"), "photo": (io.BytesIO(b"jpeg"), "a.jpg"),
    }, content_type="multipart/form-data", follow_redirects=True)
    assert "빠진 AI 사진 표시를 해제했습니다" in resp.get_data(as_text=True)
    assert "사진 1장 빠짐" not in failing.page("/")


def _fill(world, number=1, data=b"jpeg"):
    h = world.h
    return h.client.post(f"/posts/2/photos/gap/{number}", data={
        "csrf_token": h.csrf("/posts/2"), "photo": (io.BytesIO(data), "a.png"),
    }, content_type="multipart/form-data", follow_redirects=True)


def test_빈_자리마다_올리기_버튼이_보인다(failing):
    failing.prepare()
    page = failing.page()
    assert 'action="/posts/2/photos/gap/1"' in page
    assert 'enctype="multipart/form-data"' in page


def test_빈_자리에_올리면_그_자리에_넣고_표시가_풀린다(failing):
    failing.prepare()
    text = _fill(failing).get_data(as_text=True)
    assert "자리에 사진을 넣었습니다" in text
    assert failing.photos.uploaded == {COVER: b"jpeg"}
    assert "사진 1장 빠짐" not in failing.page("/")


def test_빈_자리에_이미지가_아니면_거부(failing):
    failing.prepare()
    text = _fill(failing, data=b"bad").get_data(as_text=True)
    assert "사진 파일(JPEG·PNG)만" in text
    assert "사진 1장 빠짐" in failing.page("/")


def test_빈_자리_올리기도_CSRF를_검사한다(failing):
    failing.prepare()
    resp = failing.h.client.post("/posts/2/photos/gap/1", data={
        "photo": (io.BytesIO(b"jpeg"), "a.png"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 400
    assert failing.photos.uploaded == {}


def test_CSRF_없는_요청은_거부(failing):
    failing.prepare()
    assert failing.h.client.post("/posts/2/photos/skip").status_code == 400
    assert failing.h.client.post("/posts/2/photos/prepare").status_code == 400
    assert failing.checks.get(2).resolved == ""


def test_없는_글은_404(ok):
    h = ok.h
    token = h.csrf("/posts/2")
    assert h.client.post("/posts/99/photos/prepare", data={"csrf_token": token}).status_code == 404
    assert h.client.post("/posts/99/photos/skip", data={"csrf_token": token}).status_code == 404


def test_티스토리처럼_사진_창구가_없으면_화면에도_없다():
    h = Harness()
    h.login()
    page = h.client.get("/posts/2").get_data(as_text=True)
    assert "photos/prepare" not in page and "AI 사진" not in page
    assert h.client.post("/posts/2/photos/skip",
                         data={"csrf_token": h.csrf("/posts/2")}).status_code == 404


class TestCsp:
    """D2: 같은 출처 스크립트 파일 하나만 — 인라인 스크립트는 여전히 막힌다."""

    def test_응답_헤더는_script_src_self만(self, failing):
        csp = failing.h.client.get("/posts/2").headers["Content-Security-Policy"]
        directive = next(d.strip() for d in csp.split(";") if d.strip().startswith("script-src"))
        assert directive == "script-src 'self'"
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp and "http" not in csp

    def test_화면에_인라인_스크립트가_없다(self, failing):
        failing.prepare()
        page = failing.page()
        scripts = [chunk.split(">", 1)[0] for chunk in page.split("<script")[1:]]
        assert scripts and all('src="/static/' in tag for tag in scripts)
        assert " onclick=" not in page and "javascript:" not in page

    def test_copy_js는_같은_출처에서_받는다(self, failing):
        resp = failing.h.client.get("/static/copy.js")
        assert resp.status_code == 200
        assert "data-copy" in resp.get_data(as_text=True)


def test_작업_중_현재_사진과_예상_시간을_보여준다(ok, monkeypatch):
    from threading import Event

    started, finish = Event(), Event()

    def prepare(slot, guard=None):
        started.set()
        assert finish.wait(5)

    monkeypatch.setattr(ok.photos, "prepare", prepare)
    job = ok.h.runner.submit(2, kind="photos")
    try:
        assert started.wait(5)
        page = ok.page(f"/jobs/{job}")
        assert "1장 중 1장째" in page and "약 5분" in page
    finally:
        finish.set()
        ok.h.runner.wait(job, timeout=5)


def test_수정대기에서도_사진_준비와_빠진_자리_업로드가_된다(failing):
    from src.domain.value_objects.post_status import PostStatus

    post = failing.h.repo.find_all()[0]
    post.status = PostStatus.REVISION_PENDING
    post.entry_id = "123"
    assert "AI 사진 미리 만들기" in failing.page()
    failing.prepare()
    assert 'action="/posts/2/photos/gap/1"' in failing.page()
    assert "자리에 사진을 넣었습니다" in _fill(failing).get_data(as_text=True)
    assert post.status == PostStatus.REVISION_PENDING
