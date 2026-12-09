"""상세 화면 '자동 발행 승인'(#16) — 네이버 앱에서만, CSRF 검사, JS 없음."""
from __future__ import annotations

from datetime import time

import pytest

from tests.unit.interface.test_web_app import Harness

APPROVE = "/posts/2/auto-approve"
REVOKE = "/posts/2/auto-revoke"


@pytest.fixture
def h() -> Harness:
    harness = Harness(auto_publish_time=time(11, 0))
    harness.login()
    return harness


def _post(h, row=2):
    return next(p for p in h.repo.find_all() if p.row_index == row)


def test_발행_가능한_글에_승인_버튼과_시각이_보인다(h):
    page = h.client.get("/posts/2").get_data(as_text=True)
    assert f'action="{APPROVE}"' in page
    assert "11:00" in page
    assert "<script" not in page


def test_승인하면_저장되고_취소_버튼이_보인다(h):
    resp = h.client.post(APPROVE, data={"csrf_token": h.csrf("/posts/2")})

    assert resp.status_code == 302
    assert _post(h).is_auto_publish_approved()
    page = h.client.get("/posts/2").get_data(as_text=True)
    assert f'action="{REVOKE}"' in page and f'action="{APPROVE}"' not in page
    assert "자동 발행 승인됨" in page


def test_승인_취소(h):
    h.client.post(APPROVE, data={"csrf_token": h.csrf("/posts/2")})
    h.client.post(REVOKE, data={"csrf_token": h.csrf("/posts/2")})
    assert _post(h).auto_publish_approval == ""


def test_발행_불가_글은_버튼이_없고_요청도_거부하며_사유를_보여준다(h):
    page = h.client.get("/posts/3").get_data(as_text=True)  # 본문 10자 — 3,000자 미만
    assert 'action="/posts/3/auto-approve"' not in page

    resp = h.client.post("/posts/3/auto-approve", data={"csrf_token": h.csrf("/posts/3")},
                         follow_redirects=True)

    assert "자동 발행 승인 불가" in resp.get_data(as_text=True)
    assert _post(h, 3).auto_publish_approval == ""


def test_CSRF_없으면_거부(h):
    assert h.client.post(APPROVE).status_code == 400
    assert _post(h).auto_publish_approval == ""


def test_로그인_전에는_거부(h):
    h.client.post("/logout", data={"csrf_token": h.csrf("/")})
    resp = h.client.post(APPROVE, data={"csrf_token": "x"})
    assert resp.status_code in (302, 400)
    assert _post(h).auto_publish_approval == ""


def test_티스토리처럼_시각이_없으면_라우트도_버튼도_없다():
    harness = Harness()
    harness.login()
    page = harness.client.get("/posts/2").get_data(as_text=True)
    assert "auto-approve" not in page
    resp = harness.client.post(APPROVE, data={"csrf_token": harness.csrf("/posts/2")})
    assert resp.status_code == 404


def test_목록에_승인된_글_표시(h):
    h.client.post(APPROVE, data={"csrf_token": h.csrf("/posts/2")})
    assert "자동 발행 예정" in h.client.get("/").get_data(as_text=True)


def test_AN열이_없어_저장되지_않으면_승인했다고_하지_않는다(h, monkeypatch):
    from src.application.use_cases.edit_post import AutoPublishNotSavedError, EditPostUseCase

    def not_saved(self, row_index, now):
        raise AutoPublishNotSavedError()

    monkeypatch.setattr(EditPostUseCase, "approve_auto_publish", not_saved)
    resp = h.client.post(APPROVE, data={"csrf_token": h.csrf("/posts/2")}, follow_redirects=True)
    page = resp.get_data(as_text=True)
    assert "발행승인지문" in page and "AN" in page
    assert "자동 발행을 승인했습니다" not in page
