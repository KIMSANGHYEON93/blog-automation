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
from src.domain.services.photo_check_policy import NOT_PREPARED, plan_fingerprint
from src.domain.value_objects.photo_check import PhotoCheck
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.infrastructure.browser.naver.ai_photos import plan_ai_photos
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.infrastructure.persistence.json_photo_checks import JsonPhotoCheckStore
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


def _post(row: int, keyword: str, approved: bool = True, photos_ready: bool = True) -> Post:
    post = Post(row_index=row, keyword=keyword, status=PostStatus.PENDING,
                content=PostContent(title=keyword, body_markdown=BODY), quality_score=85)
    if approved:
        post.approve_for_auto_publish(APPROVED_AT)
    if photos_ready:  # 대시보드에서 'AI 사진 미리 만들기'를 끝낸 글(#20)
        slots = plan_ai_photos(keyword, BODY, allows_ai_photos=True)
        store = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH)
        store.save(row, PhotoCheck(plan_fingerprint(slots)))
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

    def fake_browser(profile, cfg, root, notifier, site_profile, draft_only=False,
                     photo_failures=None):
        browser = MockBrowserAdapter(publish_url=URL, **rec.get("browser_kwargs", {}))
        if photo_failures is not None and rec.get("photo_fail"):
            photo_failures.append(rec["photo_fail"])  # 발행 중 사진 생성 실패 흉내
        rec["browsers"].append({"profile": profile, "config": cfg, "root": root,
                                "draft_only": draft_only, "browser": browser})
        return browser

    def fake_naver_notifier(cfg):
        rec["notifier_config"] = cfg
        return rec["notifier"]

    lock_dir = tmp_path / ".pipeline_b.lock"
    # 사진 점검 기록·사진 보관은 임시 폴더로, 사진 받기는 가짜로(네트워크 없음)
    monkeypatch.setattr(web_main, "PHOTO_CHECKS_PATH", tmp_path / "photo_checks.json")
    monkeypatch.setattr(web_main, "AI_PHOTO_DIR", tmp_path / "ai")
    monkeypatch.setattr(web_main, "pollinations_fetch", lambda key: (lambda prompt: b"jpeg"))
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


def test_AI_사진을_미리_만들지_않은_승인_글은_발행하지_않고_알린다(wire):
    post = _post(2, "OAuth 개념", photos_ready=False)
    wire["repo"] = InMemoryPostRepository([post])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert post.is_auto_publish_approved()  # 승인은 남긴다 — 사진을 만들면 다음 실행 때 발행
    message, level = wire["notifier"].sent[-1]
    assert level == "WARNING" and NOT_PREPARED in message


def test_발행_중_사진이_실패하면_기록하고_네이버_봇으로_알린다(wire):
    prompt = plan_ai_photos("OAuth 개념", BODY, allows_ai_photos=True)[0].prompt
    wire["photo_fail"] = (prompt, "402")
    wire["repo"] = InMemoryPostRepository([_post(2, "OAuth 개념")])

    assert web_main._publish_approved() == 0
    alerts = [m for m, _ in wire["notifier"].sent if "AI 사진 1장 빠짐" in m]
    assert len(alerts) == 1 and "402" in alerts[0] and prompt not in alerts[0]
    check = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH).get(2)
    assert [g.error_code for g in check.open_gaps] == ["402"]


def test_사진_실패_기록이_깨져도_발행_결과는_그대로(monkeypatch):
    class Broken:
        def record_publish_failures(self, row, failures):
            raise OSError("disk full")

    web_main._record_photo_failures(Broken(), 2, [("p", "402")])  # 예외가 새지 않는다
    web_main._record_photo_failures(None, 2, [("p", "402")])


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
