"""#39 티스토리 탭 '수정 발행' — 대시보드 조립(_build_reviser)부터 화면·작업까지.

자동 수정(launchd --revise 10:00)과 같은 .pipeline_b.lock을 쓰고, 티스토리는 관련 글·내부 링크를
다시 붙인다. 네이버는 지금까지와 같다.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from src.application.use_cases.publish_selected_post import ManualPublishOutcome
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.interface.web import __main__ as web_main
from src.interface.web.platform import resolve_platform
from tests.unit.interface.test_web_app import Harness

CONFIG = SimpleNamespace(naver_sheet_tab="naver_calendar", naver_telegram_bot_token="",
                         telegram_chat_id="")
SITE_PROFILE = object()  # 티스토리 카테고리 해석용 프로필 자리


@pytest.fixture
def wired(monkeypatch, tmp_path):
    """브라우저·잠금 위치·프로필·알림을 가짜로 바꾼다. 만든 브라우저와 넘긴 인자를 기록한다."""
    calls: list[dict] = []

    def fake_browser(profile, config, root, notifier, site_profile, draft_only=False):
        browser = MockBrowserAdapter(update_url="https://kimsanghyeon.tistory.com/4")
        calls.append({"platform": profile.name, "site_profile": site_profile,
                      "browser": browser})
        return browser

    lock_dir = tmp_path / ".pipeline_b.lock"
    monkeypatch.setattr(web_main, "make_browser", fake_browser)
    monkeypatch.setattr(web_main, "LOCK_DIR", lock_dir)
    monkeypatch.setattr(web_main, "_load_site_profile", lambda config: SITE_PROFILE)
    monkeypatch.setattr(web_main, "build_notification", lambda: None)
    return calls, lock_dir


def _harness(platform: str):
    """수정대기인 발행 글(4행)과 다른 발행 글(내부 링크 대상)이 있는 대시보드 탭."""
    holder: list = []
    h = Harness(revise=lambda row: holder[0](row), hub_tab=platform)
    post = next(p for p in h.repo.find_all() if p.row_index == 4)
    post.status = PostStatus.REVISION_PENDING
    post.entry_id = "4"
    hub = next(p for p in h.repo.find_all() if p.row_index == 5)
    hub.keyword, hub.published_url = "RAG란", "https://kimsanghyeon.tistory.com/100"
    holder.append(web_main._build_reviser(CONFIG, h.repo, resolve_platform(platform, CONFIG)))
    return h


def _revise(h: Harness):
    resp = h.client.post("/posts/4/revise", data={"csrf_token": h.csrf("/posts/4")})
    assert resp.status_code == 302
    job_id = resp.headers["Location"].rsplit("/", 1)[-1]
    job = h.runner.wait(job_id, timeout=5)
    assert job is not None and job.result is not None
    return job.result


def test_티스토리_탭_수정대기_글에_수정_발행_버튼이_보인다(wired):
    h = _harness("tistory")
    h.login()
    html = h.client.get("/posts/4").get_data(as_text=True)
    assert 'action="/posts/4/revise"' in html and "발행할 수 없습니다" not in html


def test_티스토리_수정_발행은_내부_링크를_다시_붙이고_프로필을_쓴다(wired):
    calls, lock_dir = wired
    h = _harness("tistory")
    h.login()
    result = _revise(h)
    assert result.outcome == ManualPublishOutcome.REVISED
    assert calls[0]["platform"] == "tistory" and calls[0]["site_profile"] is SITE_PROFILE
    updated = calls[0]["browser"].updated_posts[0]
    assert updated.internal_link_map == {"RAG란": "https://kimsanghyeon.tistory.com/100"}
    assert next(p for p in h.repo.find_all() if p.row_index == 4).status == PostStatus.PUBLISHED
    assert not lock_dir.exists()  # 끝나면 잠금을 푼다


def test_자동_실행이_잠금을_쥐고_있으면_거절하고_수정대기를_유지한다(wired):
    calls, lock_dir = wired
    lock_dir.mkdir()
    (lock_dir / "owner").write_text(str(os.getpid()))  # 살아 있는 프로세스가 쥔 잠금
    h = _harness("tistory")
    h.login()
    result = _revise(h)
    assert result.outcome == ManualPublishOutcome.REJECTED
    assert not calls[0]["browser"].started  # 잠금을 못 잡으면 브라우저를 열지 않는다
    assert next(p for p in h.repo.find_all() if p.row_index == 4).status == (
        PostStatus.REVISION_PENDING
    )
    assert lock_dir.exists()  # 남의 잠금은 건드리지 않는다


def test_CSRF_토큰이_없으면_400이고_수정하지_않는다(wired):
    calls, _ = wired
    h = _harness("tistory")
    h.login()
    resp = h.client.post("/posts/4/revise", data={})
    assert resp.status_code == 400
    assert calls == []


def test_로그인하지_않으면_로그인_화면으로_가고_수정하지_않는다(wired):
    calls, _ = wired
    h = _harness("tistory")
    resp = h.client.post("/posts/4/revise", data={"csrf_token": "x" * 32})
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert calls == []


def test_네이버_수정_발행은_지금까지처럼_내부_링크_없이_한다(wired):
    calls, _ = wired
    h = _harness("naver")
    h.login()
    result = _revise(h)
    assert result.outcome == ManualPublishOutcome.REVISED
    assert calls[0]["platform"] == "naver" and calls[0]["site_profile"] is None
    assert calls[0]["browser"].updated_posts[0].internal_link_map is None


def test_티스토리_발행_글을_고쳐_저장하면_안내대로_수정_발행_버튼이_있다(wired):
    h = _harness("tistory")
    h.login()
    post = next(p for p in h.repo.find_all() if p.row_index == 4)
    post.status = PostStatus.PUBLISHED  # 발행된 글을 대시보드에서 고친다
    resp = h.client.post("/posts/4/edit", data={
        "csrf_token": h.csrf("/posts/4"), "title": "고친 제목", "body": "고친 본문 " * 400,
        "tags": "", "category": "",
    }, follow_redirects=True)
    html = resp.get_data(as_text=True)
    assert "눌러야 블로그 글에 반영됩니다" in html
    assert 'action="/posts/4/revise"' in html and "발행할 수 없습니다" not in html


def test_수정_CLI는_기존_티스토리_경로를_쓴다(monkeypatch, tmp_path):
    import sys

    from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
    from src.interface import cli
    from tests.unit.application.test_revise_posts_usecase import make_revisable_post

    post = make_revisable_post()
    repo = InMemoryPostRepository([post])
    browser = MockBrowserAdapter(update_url="https://example.tistory.com/100")
    config = SimpleNamespace(
        validate=lambda: None, site_profile_path="none", google_creds="", sheet_name="test",
        kakao_id="", kakao_pw="", tistory_blog="test", headless=True, min_delay=0,
        max_delay=0, naver_blog_url="", max_posts=1,
    )
    monkeypatch.setattr(sys, "argv", ["cli", "--revise"])
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(cli.Config, "from_env", staticmethod(lambda: config))
    monkeypatch.setattr(cli, "GoogleSheetsPostRepository", lambda **kw: repo)
    monkeypatch.setattr(cli, "_build_notification", lambda: None)
    monkeypatch.setattr(cli, "SeleniumBrowserAdapter", lambda **kw: browser)
    cli._main_inner()
    assert browser.updated_posts == [post] and post.status == PostStatus.PUBLISHED
