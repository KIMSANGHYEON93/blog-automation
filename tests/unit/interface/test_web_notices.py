"""대시보드 공통 안내·표시(#40) — 최근 작업 표시, '지금 생성'의 예약 실행 겹침 경고."""
from __future__ import annotations

import re
import threading
from datetime import datetime, time

import pytest
from werkzeug.security import generate_password_hash

from src.application.use_cases.list_posts import ListPostsUseCase
from src.application.use_cases.publish_selected_post import (
    ManualPublishOutcome,
    ManualPublishResult,
)
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.interface.web.app import create_app, generation_overlap
from src.interface.web.auth import AdminAuthenticator
from src.interface.web.jobs import PublishJobRunner

PASSWORD = "correct horse battery"
SCHEDULE = time(2, 0)


def _client(now: datetime, schedule: time | None = SCHEDULE):
    release = threading.Event()

    def done(kind):
        def task(row):
            release.wait(5)
            return ManualPublishResult(ManualPublishOutcome.GENERATED, row, f"{kind} 끝")
        return task

    runner = PublishJobRunner(publish=done("발행"), generate=done("생성"), login=done("로그인"))
    app = create_app(
        authenticator=AdminAuthenticator("admin", generate_password_hash(PASSWORD)),
        list_posts=ListPostsUseCase(InMemoryPostRepository([])),
        job_runner=runner,
        secret_key="test-secret-key-0123456789",
        clock=lambda: now,
        generate_schedule=schedule,
    )
    app.config["TESTING"] = True
    client = app.test_client()
    token = re.search(r'name="csrf_token" value="([^"]+)"',
                      client.get("/login").get_data(as_text=True)).group(1)
    client.post("/login", data={"username": "admin", "password": PASSWORD, "csrf_token": token})
    # 로그인하면 세션을 새로 만들어 토큰도 바뀐다
    token = re.search(r'name="csrf_token" value="([^"]+)"',
                      client.get("/").get_data(as_text=True)).group(1)
    release.set()
    return client, runner, token


@pytest.mark.parametrize(("now", "expected"), [
    (datetime(2026, 11, 30, 1, 45), True),    # 15분 전 — 생성이 끝나기 전에 예약 실행이 시작
    (datetime(2026, 11, 30, 2, 10), True),    # 예약 실행이 아직 돌고 있을 때
    (datetime(2026, 11, 30, 1, 20), False),
    (datetime(2026, 11, 30, 2, 30), False),
    (datetime(2026, 11, 30, 23, 50), False),
])
def test_예약_생성_시각_근처인지(now, expected):
    assert (generation_overlap(now, SCHEDULE) is not None) is expected


def test_자정을_넘는_예약도_본다():
    assert generation_overlap(datetime(2026, 11, 30, 23, 50), time(0, 0)) == time(0, 0)


def test_예약_시각_근처의_지금_생성은_경고하고_그대로_시작한다():
    client, runner, token = _client(datetime(2026, 11, 30, 1, 50))
    resp = client.post("/generate", data={"csrf_token": token}, follow_redirects=True)
    body = resp.get_data(as_text=True)
    assert "02:00 예약 생성" in body and "겹칠 수 있습니다" in body
    assert [job.kind for job in runner.recent()] == ["generate"]  # 막지 않는다 — 차단은 잠금이


def test_예약과_먼_시각에는_경고하지_않는다():
    client, runner, token = _client(datetime(2026, 11, 30, 15, 0))
    body = client.post("/generate", data={"csrf_token": token},
                       follow_redirects=True).get_data(as_text=True)
    assert "예약 생성" not in body
    assert len(runner.recent()) == 1


def test_예약_시각을_모르면_경고하지_않는다():
    client, _, token = _client(datetime(2026, 11, 30, 1, 50), schedule=None)
    body = client.post("/generate", data={"csrf_token": token},
                       follow_redirects=True).get_data(as_text=True)
    assert "예약 생성" not in body


def test_최근_작업은_행이_없는_작업을_종류로_보여준다():
    client, runner, _ = _client(datetime(2026, 11, 30, 15, 0))
    for row, kind in ((0, "generate"), (0, "login"), (7, "publish")):
        job_id = runner.submit(row, kind=kind)
        runner.wait(job_id, 5)
    html = client.get("/").get_data(as_text=True)
    section = html[html.index("최근 작업"):]
    assert "0행" not in section
    assert "글 생성" in section and "다시 로그인" in section and "7행" in section
