"""대시보드 카드 이미지(#20, #43) — 준비, 빈 자리, 해제, 승인·발행 차단, CSP."""
from __future__ import annotations

import io
import re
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
    assert "카드 이미지 준비 필요" in page
    assert "자동 발행 대상" not in page
    assert 'action="/posts/2/publish"' not in page


def test_모두_만들면_자동_발행_대상과_발행_버튼이_돌아온다(ok):
    job = ok.prepare()
    assert job.result.outcome.value == "prepared"
    page = ok.page()
    assert "자동 발행 대상" in page and 'action="/posts/2/publish"' in page
    assert "카드 이미지 준비됨" in page
    assert "카드 이미지 다시 확인" in page and "다시 시도" not in page
    assert "<script" not in page


def test_실패하면_빠진_자리와_목록_표시와_텔레그램(failing):
    job = failing.prepare()
    assert job.result.outcome.value == "failed"
    page = failing.page()
    assert "대표 사진(도입부)" in page and "402" in page
    assert COVER not in page  # 카드 키는 화면에 내보이지 않는다
    assert "다시 시도" in page  # qa ④
    assert "자동 발행 대상" not in page
    assert "사진 1장 빠짐" in failing.page("/")
    assert len(failing.notifier.sent) == 1


def test_카드_없이_비우는_자리는_이유를_보이고_발행을_막지_않는다(ok, monkeypatch):
    from src.domain.value_objects.photo_check import PhotoSlot
    slots = [PhotoSlot("", COVER), PhotoSlot("정리", "정리 키", "목록이나 소제목이 없음")]
    monkeypatch.setattr(ok.photos, "plan", lambda *args: slots)
    ok.prepare()
    page = ok.page()
    assert "카드 이미지 (1장)" in page and "정리(목록이나 소제목이 없음)" in page
    assert 'action="/posts/2/publish"' in page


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
    assert "빠진 카드 이미지 표시를 해제했습니다" in resp.get_data(as_text=True)
    assert "사진 1장 빠짐" not in failing.page("/")


def _fill(world, number=1, data=b"jpeg", page=None):
    page = page or world.page()
    return world.h.client.post(f"/posts/2/photos/gap/{number}", data={
        "csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', page)[1],
        "gap_id": re.findall(r'name="gap_id" value="([^"]+)"', page)[number - 1],
        "photo": (io.BytesIO(data), "a.png"),
    }, content_type="multipart/form-data", follow_redirects=True)


def test_같은_화면의_대표_사진을_다시_올려도_둘째_자리는_비어_있다(monkeypatch):
    from src.domain.value_objects.photo_check import PhotoSlot

    world = PhotoWorld(failing={COVER: "402", "second": "402"})
    slots = [PhotoSlot("", COVER), PhotoSlot("둘째", "second")]
    monkeypatch.setattr(world.photos, "plan", lambda *args: slots)
    world.prepare()
    page = world.page()
    assert "빈 자리가 1곳" in _fill(world, page=page).get_data(as_text=True)
    text = _fill(world, data=b"second", page=page).get_data(as_text=True)
    assert "새로 고쳐 주세요" in text and "자동 발행 대상" not in text
    assert world.photos.uploaded == {COVER: b"jpeg"}
    assert [g.prompt for g in world.checks.get(2).open_gaps] == ["second"]
    assert "자동 발행 대상" in _fill(world, data=b"second").get_data(as_text=True)


def test_자리_식별값이_없는_이전_화면은_거부(failing):
    failing.prepare()
    resp = failing.h.client.post("/posts/2/photos/gap/1", data={
        "csrf_token": failing.h.csrf("/posts/2"), "photo": (io.BytesIO(b"jpeg"), "a.png"),
    }, follow_redirects=True)
    assert "새로 고쳐 주세요" in resp.get_data(as_text=True)
    assert failing.photos.uploaded == {}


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
    assert "photos/prepare" not in page and "카드 이미지" not in page
    assert h.client.post("/posts/2/photos/skip",
                         data={"csrf_token": h.csrf("/posts/2")}).status_code == 404


class TestCsp:
    """인라인·외부 스크립트는 막힌다."""

    def test_응답_헤더는_script_src_self만(self, failing):
        csp = failing.h.client.get("/posts/2").headers["Content-Security-Policy"]
        directive = next(d.strip() for d in csp.split(";") if d.strip().startswith("script-src"))
        assert directive == "script-src 'self'"
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp and "http" not in csp

    def test_화면에_인라인_스크립트가_없다(self, failing):
        failing.prepare()
        page = failing.page()
        assert "<script" not in page
        assert " onclick=" not in page and "javascript:" not in page


def test_작업_중_현재_사진을_보여준다(ok, monkeypatch):
    from threading import Event

    started, finish = Event(), Event()

    def prepare(slot):
        started.set()
        assert finish.wait(5)

    monkeypatch.setattr(ok.photos, "prepare", prepare)
    job = ok.h.runner.submit(2, kind="photos")
    try:
        assert started.wait(5)
        page = ok.page(f"/jobs/{job}")
        assert "1장 중 1장째" in page
    finally:
        finish.set()
        ok.h.runner.wait(job, timeout=5)


def test_수정대기에서도_사진_준비와_빠진_자리_업로드가_된다(failing):
    from src.domain.value_objects.post_status import PostStatus

    post = failing.h.repo.find_all()[0]
    post.status = PostStatus.REVISION_PENDING
    post.entry_id = "123"
    assert "카드 이미지 준비" in failing.page()
    failing.prepare()
    assert 'action="/posts/2/photos/gap/1"' in failing.page()
    assert "자리에 사진을 넣었습니다" in _fill(failing).get_data(as_text=True)
    assert post.status == PostStatus.REVISION_PENDING
