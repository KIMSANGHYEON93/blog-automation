"""#18 launchd naver-publish(11:00)의 조립 함수 `_publish_approved` — composition root 배선.

시트·브라우저·텔레그램은 가짜로 바꾸고, 진짜 use case 두 개(PublishApprovedPost →
PublishSelectedPost)와 진짜 디렉터리 잠금(임시 폴더)을 그대로 엮어 확인한다:
네이버 탭·쿼터 1건·네이버 봇·대시보드 주소·같은 .pipeline_b.lock·종료 코드.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.interface.web import __main__ as web_main

BODY = "## 본문\n" + "x" * 3000
URL = "https://blog.naver.com/sangpedia/1"
APPROVED_AT = datetime(2026, 12, 9, 8)


class _Notifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, message: str, level: str = "INFO") -> bool:
        self.sent.append((message, level))
        return True


def _post(row: int, keyword: str, approved: bool = True) -> Post:
    post = Post(row_index=row, keyword=keyword, status=PostStatus.PENDING,
                content=PostContent(title=keyword, body_markdown=BODY), quality_score=85)
    if approved:
        post.approve_for_auto_publish(APPROVED_AT)
    return post


@pytest.fixture
def wire(monkeypatch, tmp_path):
    """가짜 외부 자원으로 갈아 끼우고, 무엇이 어떻게 만들어졌는지 기록한다."""
    rec: dict = {"validated": 0, "browsers": [], "notifier": _Notifier()}
    config = SimpleNamespace(
        naver_sheet_tab="naver_calendar", naver_blog_id="sangpedia",
        google_creds="creds.json", sheet_name="keyword_calendar_v2",
        naver_telegram_bot_token="", telegram_chat_id="",
    )

    def validate_naver() -> None:
        rec["validated"] += 1
        if rec.get("invalid"):
            raise OSError("네이버 필수 환경 변수 누락: NAVER_BLOG_ID")

    config.validate_naver = validate_naver

    def fake_repo(**kwargs):
        rec["repo_kwargs"] = kwargs
        return rec["repo"]

    def fake_browser(profile, cfg, root, notifier, site_profile, draft_only=False):
        browser = MockBrowserAdapter(publish_url=URL, **rec.get("browser_kwargs", {}))
        rec["browsers"].append({"profile": profile, "config": cfg, "root": root,
                                "draft_only": draft_only, "browser": browser})
        return browser

    def fake_naver_notifier(cfg):
        rec["notifier_config"] = cfg
        return rec["notifier"]

    lock_dir = tmp_path / ".pipeline_b.lock"
    monkeypatch.setattr(web_main.Config, "from_env", staticmethod(lambda: config))
    monkeypatch.setattr(web_main, "GoogleSheetsPostRepository", fake_repo)
    monkeypatch.setattr(web_main, "make_browser", fake_browser)
    monkeypatch.setattr(web_main, "build_notification", lambda: None)
    monkeypatch.setattr(web_main, "naver_notifier", fake_naver_notifier)
    monkeypatch.setattr(web_main, "LOCK_DIR", lock_dir)
    monkeypatch.setenv("DASHBOARD_EXTRA_HOSTS", "mac.tail.ts.net")
    rec["config"], rec["lock_dir"] = config, lock_dir
    return rec


def test_승인된_네이버_글_1건을_네이버_탭_자원으로_발행하고_0으로_끝난다(wire):
    post = _post(2, "OAuth 개념")
    wire["repo"] = InMemoryPostRepository([post])

    code = web_main._publish_approved()

    assert code == 0
    assert wire["validated"] == 1
    assert wire["repo_kwargs"] == {"creds_path": "creds.json",
                                   "sheet_name": "keyword_calendar_v2",
                                   "worksheet": "naver_calendar"}
    [made] = wire["browsers"]
    assert made["profile"].name == "naver" and made["draft_only"] is False
    assert made["config"] is wire["config"] and made["root"] == web_main.PROJECT_ROOT
    assert [p.row_index for p in made["browser"].published_posts] == [2]
    assert post.status == PostStatus.PUBLISHED
    assert wire["notifier_config"] is wire["config"]
    message, level = wire["notifier"].sent[-1]
    assert level == "INFO" and URL in message and "https://mac.tail.ts.net/" in message
    assert not wire["lock_dir"].exists()  # 같은 .pipeline_b.lock을 잡았다가 풀었다


def test_승인된_글이_없으면_발행하지_않고_0(wire):
    wire["repo"] = InMemoryPostRepository([_post(2, "OAuth 개념", approved=False)])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert wire["notifier"].sent == []


def test_하루_한도는_네이버_1건이라_이미_발행했으면_건너뛰고_0(wire):
    done = _post(3, "다른 글", approved=False)
    done.status, done.published_at = PostStatus.PUBLISHED, datetime.now()
    post = _post(2, "OAuth 개념")
    wire["repo"] = InMemoryPostRepository([done, post])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert post.is_auto_publish_approved()


def test_잠금이_잡혀_있으면_같은_락이라_건너뛰고_0(wire):
    wire["lock_dir"].mkdir()  # 09:00 run_pipeline_b.sh가 잡고 있는 상황
    post = _post(2, "OAuth 개념")
    wire["repo"] = InMemoryPostRepository([post])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert post.is_auto_publish_approved()


def test_발행_실패면_1로_끝나_헬스_체크가_잡는다(wire):
    wire["browser_kwargs"] = {"publish_error": "에디터 본문 붙여넣기 실패"}
    wire["repo"] = InMemoryPostRepository([_post(2, "OAuth 개념")])

    assert web_main._publish_approved() == 1
    assert wire["notifier"].sent[-1][1] == "ERROR"


def test_로그인_만료면_1로_끝나고_자동_로그인은_하지_않는다(wire):
    wire["browser_kwargs"] = {"login_success": False}
    post = _post(2, "OAuth 개념")
    wire["repo"] = InMemoryPostRepository([post])

    assert web_main._publish_approved() == 1
    assert post.is_auto_publish_approved()
    assert "다시 로그인" in wire["notifier"].sent[-1][0]


def test_네이버_설정이_빠졌으면_시트도_브라우저도_만들지_않고_멈춘다(wire):
    wire["invalid"] = True

    with pytest.raises(OSError, match="NAVER_BLOG_ID"):
        web_main._publish_approved()
    assert "repo_kwargs" not in wire and wire["browsers"] == []


def test_publish_approved_명령은_조립_함수로_간다(monkeypatch):
    monkeypatch.setattr(web_main, "_publish_approved", lambda: 7)
    monkeypatch.setattr(web_main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(web_main, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(web_main.os, "chdir", lambda path: None)
    monkeypatch.setattr(web_main.sys, "argv", ["web", "publish-approved"])

    assert web_main.main() == 7
