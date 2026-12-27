"""#18 launchd naver-publish(11:00)의 조립 함수 `_publish_approved` — composition root 배선.

시트·브라우저·텔레그램은 가짜로 바꾸고, 진짜 use case 두 개(PublishReadyPost →
PublishSelectedPost)와 진짜 디렉터리 잠금(임시 폴더)을 그대로 엮어 확인한다:
네이버 탭·쿼터 1건·네이버 봇·대시보드 주소·같은 .pipeline_b.lock·종료 코드.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from src.domain.entities.post import Post
from src.domain.ports.notification_port import NotificationPort
from src.domain.services.photo_check_policy import plan_fingerprint
from src.domain.value_objects.photo_check import PhotoCheck
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.mock_browser import MockBrowserAdapter
from src.infrastructure.browser.naver.ai_photos import plan_ai_photos
from src.infrastructure.image.pollinations_adapter import ImageFetchError
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.infrastructure.persistence.json_photo_checks import JsonPhotoCheckStore
from src.interface.web import __main__ as web_main

BODY = "## 본문\n" + "x" * 3000
URL = "https://blog.naver.com/sangpedia/1"


class _Notifier(NotificationPort):
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, message: str, level: str = "INFO") -> bool:
        self.sent.append((message, level))
        return True


def _post(row: int, keyword: str, score: int = 85, photos_ready: bool = True) -> Post:
    post = Post(row_index=row, keyword=keyword, status=PostStatus.PENDING,
                content=PostContent(title=keyword, body_markdown=BODY), quality_score=score)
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
    monkeypatch.setattr(web_main, "NAVER_PAUSE", web_main.JsonPublishPause(tmp_path / "pause.json"))
    monkeypatch.setattr(web_main, "LOCK_DIR", lock_dir)
    monkeypatch.setenv("DASHBOARD_EXTRA_HOSTS", "mac.tail.ts.net")
    rec["config"], rec["lock_dir"] = config, lock_dir
    return rec


def test_게이트_통과_네이버_글_1건을_승인_없이_네이버_탭_자원으로_발행하고_0으로_끝난다(wire):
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


def test_발행_가능한_글이_없으면_발행하지_않고_사유를_1통_알린_뒤_0(wire):
    wire["repo"] = InMemoryPostRepository([_post(2, "OAuth 개념", score=60)])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    [(message, level)] = wire["notifier"].sent
    assert level == "WARNING" and "2행" in message and "품질 점수 60" in message


def test_하루_한도는_네이버_1건이라_이미_발행했으면_건너뛰고_0(wire):
    done = _post(3, "다른 글")
    done.status, done.published_at = PostStatus.PUBLISHED, datetime.now()
    post = _post(2, "OAuth 개념")
    wire["repo"] = InMemoryPostRepository([done, post])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert post.status == PostStatus.PENDING


def test_잠금이_잡혀_있으면_같은_락이라_건너뛰고_0(wire):
    wire["lock_dir"].mkdir()  # 09:00 run_pipeline_b.sh가 잡고 있는 상황
    post = _post(2, "OAuth 개념")
    wire["repo"] = InMemoryPostRepository([post])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert post.status == PostStatus.PENDING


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
    assert post.status == PostStatus.PENDING
    assert "다시 로그인" in wire["notifier"].sent[-1][0]


def test_AI_사진을_미리_만들지_않은_글은_먼저_만들고_발행한다(wire):
    """#28 결정 A: 11:00 자동 발행이 사진을 스스로 만든다(가짜 Pollinations는 성공)."""
    post = _post(2, "OAuth 개념", photos_ready=False)
    wire["repo"] = InMemoryPostRepository([post])

    assert web_main._publish_approved() == 0
    assert [p.row_index for p in wire["browsers"][0]["browser"].published_posts] == [2]
    assert JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH).get(2) is not None


def test_사진_만들기가_실패하면_발행하지_않고_알린_뒤_다음_글로(wire, monkeypatch):
    def failing_fetch(key):
        def fetch(prompt):
            raise ImageFetchError("402", "payment required")
        return fetch

    monkeypatch.setattr(web_main, "pollinations_fetch", failing_fetch)
    post = _post(2, "OAuth 개념", photos_ready=False)
    wire["repo"] = InMemoryPostRepository([post])

    assert web_main._publish_approved() == 0
    assert wire["browsers"][0]["browser"].published_posts == []
    assert post.status == PostStatus.PENDING  # 사진을 올리거나 '사진 없이 진행'하면 다음 실행 때
    messages = [m for m, _ in wire["notifier"].sent]
    assert any("AI 사진 준비 실패" in m and "402" in m for m in messages)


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
        def record_publish_failures(self, row, failures, *, attempt):
            raise OSError("disk full")

    attempt = Post(row_index=2, keyword="원고")
    web_main._record_photo_failures(Broken(), attempt, [("p", "402")])
    web_main._record_photo_failures(None, None, [("p", "402")])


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


def test_자동_실패_후_재실행_차단과_수동_성공_재개(wire):
    next_post = _post(3, "다음 글")
    wire["repo"] = InMemoryPostRepository([_post(2, "첫 글"), next_post])
    wire["browser_kwargs"] = {"publish_error": "편집기 장애"}
    assert web_main._publish_approved() != 0
    assert web_main._publish_approved() == 0
    assert len(wire["browsers"]) == 1
    assert next_post.status == PostStatus.PENDING
    config = wire["config"]
    profile = web_main.resolve_platform("naver", config)
    manual = web_main._build_publisher(config, wire["repo"], profile)
    wire["browser_kwargs"] = {"login_success": False}
    manual(3)
    assert "편집기 장애" in web_main.NAVER_PAUSE.reason()
    wire["browser_kwargs"] = {}
    manual(3)
    assert next_post.status == PostStatus.PUBLISHED
    assert web_main.NAVER_PAUSE.reason() is None


def test_전날_실패_후_재시작한_예약_실행은_중지_알림만_한_통(wire, monkeypatch):
    import json
    from datetime import timedelta

    next_post = _post(3, "다음 원고")
    wire["repo"] = InMemoryPostRepository([_post(2, "첫 원고"), next_post])
    wire["browser_kwargs"] = {"publish_error": "편집기 장애"}
    assert web_main._publish_approved() == 1
    path = web_main.NAVER_PAUSE.path
    state = json.loads(path.read_text(encoding="utf-8"))
    state["paused_at"] = (datetime.now().astimezone() - timedelta(days=1)).isoformat()
    path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(web_main, "NAVER_PAUSE", web_main.JsonPublishPause(path))
    wire["notifier"].sent.clear()
    assert web_main._publish_approved() == 0
    assert next_post.status == PostStatus.PENDING
    assert len(wire["browsers"]) == 1
    assert web_main._publish_approved() == 0
    [(message, level)] = wire["notifier"].sent
    assert "자동 발행" in message and "재개" in message and level == "WARNING"


@pytest.mark.parametrize("unknown", [True, False])
def test_결과_불명과_플랫폼_한도는_중단을_기록하지_않는다(wire, monkeypatch, unknown):
    from src.domain.exceptions import DailyPublishLimitError

    def interrupted(self, post):
        if unknown:
            raise TimeoutError("응답 없음")
        raise DailyPublishLimitError("오늘 한도")

    monkeypatch.setattr(MockBrowserAdapter, "publish", interrupted)
    post = _post(2, "첫 원고")
    wire["repo"] = InMemoryPostRepository([post])
    web_main._publish_approved()
    assert post.is_publish_unconfirmed() if unknown else post.status == PostStatus.PENDING
    assert web_main.NAVER_PAUSE.reason() is None


@pytest.mark.parametrize("kwargs", [
    {"login_success": False}, {"publish_error": "하루 발행 한도 — 최대 15개까지입니다."},
])
def test_대기_유지_오류는_자동_발행을_중단하지_않는다(wire, kwargs):
    post = _post(2, "첫 글")
    wire["repo"] = InMemoryPostRepository([post])
    wire["browser_kwargs"] = kwargs
    web_main._publish_approved()
    assert post.status == PostStatus.PENDING
    assert web_main.NAVER_PAUSE.reason() is None


def test_중단_파일_손상은_차단하고_재개해도_품질과_한도를_검사한다(wire):
    web_main.NAVER_PAUSE.pause("편집기 오류")
    backup = web_main.NAVER_PAUSE.path.read_bytes()
    web_main.NAVER_PAUSE.path.write_text("{")
    assert web_main._publish_approved() == 0
    assert not wire["browsers"]
    assert not web_main.NAVER_PAUSE.resume()
    web_main.NAVER_PAUSE.path.write_bytes(backup)
    assert web_main.NAVER_PAUSE.resume()
    low = _post(2, "미달", score=50)
    good = _post(3, "통과")
    last = _post(4, "내일")
    wire["repo"] = InMemoryPostRepository([low, good, last])
    assert web_main._publish_approved() == 0
    assert web_main._publish_approved() == 0
    assert low.status == last.status == PostStatus.PENDING
    assert good.status == PostStatus.PUBLISHED


def test_보호_기록_교체_불가면_발행_전_차단하고_재시작해도_보호(wire, monkeypatch):
    from pathlib import Path

    path = web_main.NAVER_PAUSE.path
    other = _post(3, "다음 원고")
    wire["repo"] = InMemoryPostRepository([_post(2, "첫 원고"), other])
    original = Path.replace

    def fail(source, target):
        if target == path:
            raise PermissionError
        return original(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail)
        assert web_main._publish_approved() == 1
    assert not wire["browsers"][0]["browser"].published_posts
    assert wire["notifier"].sent[-1][1] == "ERROR"
    monkeypatch.setattr(web_main, "NAVER_PAUSE", web_main.JsonPublishPause(path))
    assert web_main.NAVER_PAUSE.reason()
    assert web_main._publish_approved() == 0
    assert other.status == PostStatus.PENDING and len(wire["browsers"]) == 1


def test_확정_실패_시트_저장_예외에도_경보와_보호_유지(wire, monkeypatch):
    repo = wire["repo"] = InMemoryPostRepository([_post(2, "첫 원고")])
    wire["browser_kwargs"] = {"publish_error": "편집기 장애"}
    save = repo.save

    def broken(post):
        if post.status == PostStatus.FAILED:
            raise OSError("저장 오류")
        save(post)

    monkeypatch.setattr(repo, "save", broken)
    assert web_main._publish_approved() == 1
    assert "편집기 장애" in web_main.NAVER_PAUSE.reason()
    assert [level for _, level in wire["notifier"].sent] == ["ERROR"]


def test_실패_사유_교체_오류에도_최초_보호_기록이_남는다(wire, monkeypatch):
    from pathlib import Path

    path = web_main.NAVER_PAUSE.path
    other = _post(3, "다음 원고")
    wire["repo"] = InMemoryPostRepository([_post(2, "첫 원고"), other])
    wire["browser_kwargs"] = {"publish_error": "편집기 장애"}
    original = Path.replace

    def fail(source, target):
        if target == path and path.exists():
            raise PermissionError
        return original(source, target)

    monkeypatch.setattr(Path, "replace", fail)
    assert web_main._publish_approved() == 1
    assert [level for _, level in wire["notifier"].sent] == ["ERROR"]
    monkeypatch.setattr(web_main, "NAVER_PAUSE", web_main.JsonPublishPause(path))
    assert "2행" in web_main.NAVER_PAUSE.reason()
    assert web_main._publish_approved() == 0
    assert other.status == PostStatus.PENDING and len(wire["browsers"]) == 1


def test_외부_성공_뒤_시트_저장_실패는_재시작해도_다음_글을_막는다(wire, monkeypatch):
    from copy import deepcopy

    next_post = _post(3, "다음 글")
    repo = wire["repo"] = InMemoryPostRepository([_post(2, "첫 글"), next_post])
    saved = []

    def save(post):
        if post.status == PostStatus.PUBLISHED:
            raise OSError("저장 불가")
        saved.append(deepcopy(post))

    monkeypatch.setattr(repo, "save", save)
    assert web_main._publish_approved() == 1
    assert [level for _, level in wire["notifier"].sent] == ["ERROR"]
    assert saved[-1].status == PostStatus.PUBLISHING
    wire["repo"] = InMemoryPostRepository([saved[-1], next_post])
    restarted = web_main.JsonPublishPause(web_main.NAVER_PAUSE.path)
    monkeypatch.setattr(web_main, "NAVER_PAUSE", restarted)
    assert web_main._publish_approved() == 0
    assert next_post.status == PostStatus.PENDING and len(wire["browsers"]) == 1
    saved[-1].mark_published(URL)
    assert web_main.NAVER_PAUSE.resume(verify=lambda item: item.confirmed_by(wire["repo"]))
    assert web_main._publish_approved() == 0
    assert next_post.status == PostStatus.PENDING


def test_교체와_링크_모두_거부되면_매번_발행_없이_경보(wire, monkeypatch):
    import os
    from pathlib import Path

    wire["repo"] = InMemoryPostRepository([_post(2, "첫 글")])

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(Path, "replace", denied)
    monkeypatch.setattr(os, "link", denied)
    for _ in range(2):
        assert web_main._publish_approved() == 1
    assert all(not item["browser"].published_posts for item in wire["browsers"])
    assert [level for _, level in wire["notifier"].sent] == ["ERROR", "ERROR"]


@pytest.mark.parametrize("status, expected", [(None, 1), (503, 1), (403, 2)])
def test_실제_텔레그램_어댑터는_확정_거부만_재시도(wire, monkeypatch, status, expected):
    import json
    import urllib.request
    from urllib.error import HTTPError

    from src.interface.web.platform import naver_notifier

    monkeypatch.setattr(web_main, "naver_notifier", naver_notifier)
    wire["config"].naver_telegram_bot_token = "fake"
    wire["config"].telegram_chat_id = "1"
    pause = web_main.NAVER_PAUSE
    pause.pause("장애")
    state = json.loads(pause.path.read_text())
    state["paused_at"] = "2024-01-01T11:00:00+09:00"
    pause.path.write_text(json.dumps(state))
    calls = []

    def fail(req, timeout):
        calls.append(1)
        if status is None:
            raise TimeoutError
        raise HTTPError(req.full_url, status, "error", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    for _ in range(2):
        assert web_main._publish_approved() == 0
    assert len(calls) == expected


@pytest.fixture(params=["auto", "manual"])
def unsettled(wire, monkeypatch, request):
    from copy import deepcopy

    repo = wire["repo"] = InMemoryPostRepository([_post(2, "첫 글"), _post(3, "다음 글")])
    saved = deepcopy(repo.find_all())

    def save(post):
        if post.status == PostStatus.PUBLISHED:
            raise OSError("외부 성공 뒤 시트 기록 실패")
        saved[0] = deepcopy(post)

    monkeypatch.setattr(repo, "save", save)
    if request.param == "auto":
        assert web_main._publish_approved() == 1
    else:
        with pytest.raises(OSError):
            _manual(wire, 2)
    assert len(wire["browsers"][0]["browser"].published_posts) == 1
    assert [level for _, level in wire["notifier"].sent] == ["ERROR"]
    assert saved[0].status == PostStatus.PUBLISHING
    wire["repo"] = InMemoryPostRepository(saved)
    restarted = web_main.JsonPublishPause(web_main.NAVER_PAUSE.path)
    monkeypatch.setattr(web_main, "NAVER_PAUSE", restarted)
    return saved


def _resume_request(wire):
    import re

    from tests.unit.interface.test_web_app import Harness

    h = Harness(repo=wire["repo"], pause=web_main.NAVER_PAUSE)
    h.login()
    html = h.client.get("/").get_data(as_text=True)
    key = re.search(r'name="pause_id" value="([^"]+)"', html).group(1)
    data = {"csrf_token": h.csrf("/"), "pause_id": key}
    return lambda: h.client.post("/auto-publish/resume", data=data)


def _manual(wire, row=3):
    config = wire["config"]
    profile = web_main.resolve_platform("naver", config)
    return web_main._build_publisher(config, wire["repo"], profile)(row)


def test_미정산_행은_관리자_재개_후에도_예약_발행_금지(wire, unsettled):
    resume = _resume_request(wire)
    resume()
    assert web_main._publish_approved() == 0
    assert unsettled[1].status == PostStatus.PENDING
    assert web_main.NAVER_PAUSE.reason()
    unsettled[0].mark_published(URL)
    resume()
    assert web_main.NAVER_PAUSE.reason() is None
    assert web_main._publish_approved() == 0
    assert unsettled[1].status == PostStatus.PENDING


def test_미정산_행은_수동_신규_발행도_거부(wire, unsettled):
    assert _manual(wire).outcome.value == "rejected"
    assert web_main.NAVER_PAUSE.reason()
    assert unsettled[1].status == PostStatus.PENDING
    unsettled[0].mark_published(URL)
    assert _manual(wire).outcome.value == "rejected"
    assert unsettled[1].status == PostStatus.PENDING


def test_다른_발행일과_조회_오류는_보호_유지(wire, unsettled, monkeypatch):
    from datetime import timedelta

    resume = _resume_request(wire)
    unsettled[0].mark_published(URL)
    unsettled[0].published_at -= timedelta(days=1)
    resume()
    assert web_main.NAVER_PAUSE.reason()
    assert _manual(wire).outcome.value == "rejected"

    def unavailable():
        raise OSError("시트 조회 실패")

    monkeypatch.setattr(wire["repo"], "find_all", unavailable)
    resume()
    assert _manual(wire).outcome.value == "rejected"
    assert web_main.NAVER_PAUSE.reason()


def test_동시_재개와_수동_요청은_미정산_보호_유지(wire, unsettled):
    from concurrent.futures import ThreadPoolExecutor

    resume = _resume_request(wire)
    with ThreadPoolExecutor(2) as pool:
        request = pool.submit(resume)
        manual = pool.submit(_manual, wire)
        request.result(timeout=5)
        assert manual.result(timeout=5).outcome.value == "rejected"
    assert web_main.NAVER_PAUSE.reason()
    assert unsettled[1].status == PostStatus.PENDING


def test_주소나_한도_집계가_다르면_재개_불가(wire, unsettled, monkeypatch):
    resume = _resume_request(wire)
    unsettled[0].mark_published(URL + "0")
    resume()
    assert web_main.NAVER_PAUSE.reason()
    unsettled[0].published_url = URL
    monkeypatch.setattr(wire["repo"], "count_published_today", lambda: 0)
    resume()
    assert web_main.NAVER_PAUSE.reason()
    assert _manual(wire).outcome.value == "rejected"


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("lookup_fails", [False, True])
def test_호출_전_저장_오류는_원본_대기_확인_후_복구(wire, monkeypatch, manual, lookup_fails):
    from copy import deepcopy

    original = [_post(2, "첫 글"), _post(3, "다음 글")]
    repo = wire["repo"] = InMemoryPostRepository(deepcopy(original))

    def unavailable():
        raise OSError("조회 불가")

    def fail(post):
        assert post.status == PostStatus.PUBLISHING
        monkeypatch.setattr(repo, "find_all", unavailable if lookup_fails else lambda: original)
        raise OSError("첫 저장 실패")

    monkeypatch.setattr(repo, "save", fail)
    if manual:
        with pytest.raises(OSError):
            _manual(wire, 2)
    else:
        assert web_main._publish_approved() == 1
    assert not wire["browsers"][0]["browser"].published_posts
    restarted = web_main.JsonPublishPause(web_main.NAVER_PAUSE.path)
    monkeypatch.setattr(web_main, "NAVER_PAUSE", restarted)
    wire["repo"] = InMemoryPostRepository(original)
    if lookup_fails:
        assert restarted.reason()
        original[0].mark_publishing()
        resume = _resume_request(wire)
        resume()
        assert restarted.reason()
        assert _manual(wire).outcome.value == "rejected"
        original[0].reset_to_pending()
        resume()
    assert restarted.reason() is None
    assert web_main._publish_approved() == 0
    assert original[0].status == PostStatus.PUBLISHED
    assert _manual(wire).outcome.value == "rejected"


@pytest.mark.parametrize("previous", [False, True])
def test_일반_수동_실패는_기존_중단을_바꾸지_않는다(wire, previous):
    wire["repo"] = InMemoryPostRepository([_post(2, "첫 글")])
    if previous:
        web_main.NAVER_PAUSE.pause("기존 확정 실패")
    state = web_main.NAVER_PAUSE.snapshot()
    wire["browser_kwargs"] = {"publish_error": "수동 편집기 장애"}
    assert _manual(wire, 2).outcome.value == "failed"
    assert web_main.NAVER_PAUSE.snapshot() == state


@pytest.mark.parametrize("manual", [False, True])
def test_강제종료는_원본_대기만으로_해제하지_않는다(wire, monkeypatch, manual):
    repo = wire["repo"] = InMemoryPostRepository([_post(2, "첫 글")])

    def interrupted(post):
        raise SystemExit

    monkeypatch.setattr(repo, "save", interrupted)
    with pytest.raises(SystemExit):
        if manual:
            _manual(wire, 2)
        else:
            web_main._publish_approved()
    wire["repo"] = InMemoryPostRepository([_post(2, "첫 글"), _post(3, "다음 글")])
    _resume_request(wire)()
    assert web_main.NAVER_PAUSE.reason()
    assert _manual(wire).outcome.value == "rejected"


@pytest.mark.parametrize(("code", "total"), [("402", 5), ("요청 간격", 9)])
def test_다섯_자리_중_네_장_402는_한번_알리고_후속_원고만_발행(wire, monkeypatch, code, total):
    calls = []

    def fetch(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return b"jpeg"
        raise ImageFetchError(code, "HTTP 402")

    monkeypatch.setattr(web_main, "pollinations_fetch", lambda key: fetch)
    first = _post(2, "첫 글", photos_ready=False)
    body = "도입부" + "".join(f"\n## 제목{i}\n" + "x" * 800 for i in range(4))
    first.content = PostContent(title="첫 글", body_markdown=body)
    other = _post(3, "다른 주제")
    wire["repo"] = InMemoryPostRepository([first, other])
    assert web_main._publish_approved() == 0
    assert first.status == PostStatus.PENDING and other.status == PostStatus.PUBLISHED
    assert len(calls) == 5
    check = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH).get(2)
    assert check.attempts == 1 and len(check.open_gaps) == 4
    assert {gap.error_code for gap in check.open_gaps} == {code}
    warnings = [m for m, level in wire["notifier"].sent if level == "WARNING"]
    assert len(warnings) == 1 and code in warnings[0] and "4장" in warnings[0]
    assert web_main.NAVER_PAUSE.reason() is None
    wire["repo"] = InMemoryPostRepository([first])
    assert web_main._publish_approved() == 0
    assert len(calls) == total and first.status == PostStatus.PENDING


@pytest.mark.parametrize("automatic", [True, False])
def test_생략한_네_자리는_발행_중_재호출하지_않는다(wire, monkeypatch, tmp_path, automatic):
    from src.domain.services.photo_check_policy import RESOLVED_WITHOUT_PHOTO
    from src.domain.value_objects.photo_check import PhotoGap
    from src.infrastructure.browser.naver import editor
    from src.infrastructure.browser.naver.adapter import NaverBrowserAdapter
    from src.infrastructure.browser.naver.photo_cache import DEFAULT_AI_PHOTO_DIR, PhotoCache
    from src.infrastructure.image import pollinations_adapter as pa
    from src.infrastructure.persistence.json_photo_checks import DEFAULT_PHOTO_CHECKS_PATH
    from src.interface.web import platform

    root = tmp_path / "root"
    checks = root / DEFAULT_PHOTO_CHECKS_PATH
    monkeypatch.setattr(web_main, "PHOTO_CHECKS_PATH", checks)
    monkeypatch.setattr(web_main, "PROJECT_ROOT", root)
    monkeypatch.setattr(web_main, "make_browser", platform.make_browser)
    monkeypatch.setenv("POLLINATIONS_API_KEY", "fake-token")
    monkeypatch.setattr(platform, "title_thumbnail", lambda title, data, keyword, brand: data)
    monkeypatch.setattr(NaverBrowserAdapter, "start", lambda self: None)
    monkeypatch.setattr(NaverBrowserAdapter, "stop", lambda self: None)
    monkeypatch.setattr(NaverBrowserAdapter, "login", lambda self: True)
    monkeypatch.setattr(NaverBrowserAdapter, "_inspect", lambda *args: [])
    for name in ("open_editor", "fill_title", "focus_body", "paste_html"):
        monkeypatch.setattr(editor, name, lambda *args: None)
    monkeypatch.setattr(editor, "publish", lambda *args: URL)
    pasted, requests = [], []
    monkeypatch.setattr(editor, "paste_image", lambda sb, data: pasted.append(data) or True)

    def denied(url, headers, timeout):
        requests.append(bool(headers))
        response = pa.requests.Response()
        response.status_code = 402
        response.url = url
        return response

    monkeypatch.setattr(pa.requests, "get", denied)
    post = _post(2, "원고", photos_ready=False)
    body = "도입\n[[사진:user.jpg]]" + "".join(f"\n## 제목{i}\n" + "x" * 800 for i in range(4))
    post.content = PostContent(title="원고", body_markdown=body)
    slots = plan_ai_photos(post.keyword, body, True)
    assert len(slots) == 5
    PhotoCache(root / DEFAULT_AI_PHOTO_DIR).store(slots[0].prompt, b"cover")
    (root / "uploads/naver/user.jpg").write_bytes(b"user")
    gaps = tuple(PhotoGap(s.heading, s.prompt, "402") for s in slots[1:])
    store = JsonPhotoCheckStore(checks)
    store.save(2, PhotoCheck(plan_fingerprint(slots), gaps, resolved=RESOLVED_WITHOUT_PHOTO))
    wire["repo"] = InMemoryPostRepository([post])
    if automatic:
        assert web_main._publish_approved() == 0
    else:
        config = wire["config"]
        profile = platform.resolve_platform("naver", config)
        photos = web_main._naver_photos(config, wire["repo"])
        web_main._build_publisher(config, wire["repo"], profile, photos)(2)
    assert post.status == PostStatus.PUBLISHED
    assert pasted == [b"cover", b"user"]
    assert requests == []

    browser = platform.make_browser(platform.resolve_platform("naver", wire["config"]),
                                    wire["config"], root, None, None)
    post.row_index = 3
    browser._paste_sections(post, body, "원고")
    assert requests == []
    requests.clear()
    post.row_index = 2
    browser._paste_sections(post, body.replace("제목1", "다른 소제목"), "원고")
    assert requests == []


@pytest.mark.parametrize("upload", [True, False])
@pytest.mark.parametrize("failed", [True, False])
def test_예약_준비_중_사람이_결정하면_해당_행_발행을_멈춘다(wire, monkeypatch, upload, failed):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from src.domain.services.photo_check_policy import RESOLVED_WITHOUT_PHOTO
    from src.domain.value_objects.photo_check import PhotoGap
    from src.infrastructure.browser.naver.images import normalize_upload
    from src.infrastructure.browser.naver.photo_cache import PhotoCache
    from tests.unit.infrastructure.test_naver_ai_photos import _jpeg

    post = _post(2, "원고", photos_ready=False)
    body = "도입" + "".join(f"\n## 제목{i}\n" + "x" * 800 for i in range(4))
    post.content = PostContent(title="원고", body_markdown=body)
    wire["repo"] = InMemoryPostRepository([post])
    slots = plan_ai_photos(post.keyword, body, True)
    assert len(slots) == 5
    cache = PhotoCache(web_main.AI_PHOTO_DIR)
    for slot in slots[1:]:
        cache.store(slot.prompt, b"existing")
    store = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH)
    cover = slots[0].prompt
    store.save(2, PhotoCheck(plan_fingerprint(slots), (PhotoGap("", cover, "요청 간격"),)))
    started, resume = Event(), Event()

    def fetch(prompt):
        started.set()
        assert resume.wait(5)
        if failed:
            raise ImageFetchError("503", "오류")
        return b"generated"

    monkeypatch.setattr(web_main, "pollinations_fetch", lambda key: fetch)
    _, desk = web_main._naver_photos(wire["config"], wire["repo"])
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(web_main._publish_approved)
        try:
            assert started.wait(5)
            if upload:
                assert desk.fill_gap(2, 1, _jpeg()).ok
            else:
                assert desk.resolve(2, RESOLVED_WITHOUT_PHOTO)
            decision = store.get(2)
        finally:
            resume.set()
        assert future.result(timeout=5) == 0
    assert store.get(2) == decision
    assert cache.load(cover) == (normalize_upload(_jpeg()) if upload else None)
    assert post.status == PostStatus.PENDING


def _during_lookup(checks, directory, post, upload):
    from src.application.services.photo_gate import PhotoGate
    from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase
    from src.domain.services.photo_check_policy import RESOLVED_WITHOUT_PHOTO
    from src.infrastructure.browser.naver.ai_photos import NaverAiPhotos
    from src.infrastructure.browser.naver.photo_cache import PhotoCache
    from tests.unit.infrastructure.test_naver_ai_photos import _jpeg

    photos = NaverAiPhotos(lambda _: b"", PhotoCache(directory))
    store = JsonPhotoCheckStore(checks)
    desk = PrepareAiPhotosUseCase(InMemoryPostRepository([post]), PhotoGate(photos, store),
                                  photos, store, _Notifier())
    if upload:
        assert desk.fill_gap(2, 1, _jpeg()).ok
    else:
        assert desk.resolve(2, RESOLVED_WITHOUT_PHOTO)


@pytest.mark.parametrize("upload", [False, True])
@pytest.mark.parametrize("separate", [False, True])
def test_첫_조회_중_결정은_다음_실행부터_발행한다(wire, monkeypatch, upload, separate):
    import multiprocessing
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase
    from src.domain.value_objects.photo_check import PhotoGap
    from src.infrastructure.browser.naver.images import normalize_upload
    from src.infrastructure.browser.naver.photo_cache import PhotoCache
    from tests.unit.infrastructure.test_naver_ai_photos import _jpeg

    post = _post(2, "원고", photos_ready=False)
    body = "도입" + "".join(f"\n## 제목{i}\n" + "x" * 800 for i in range(4))
    post.content = PostContent(title="원고", body_markdown=body)
    other = _post(3, "다음 원고", photos_ready=False)
    wire["repo"] = InMemoryPostRepository([post, other])
    slots = plan_ai_photos(post.keyword, body, True)
    assert len(slots) == 5
    cache = PhotoCache(web_main.AI_PHOTO_DIR)
    for slot in slots[1:]:
        cache.store(slot.prompt, b"cached")
    store = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH)
    cover = slots[0].prompt
    store.save(2, PhotoCheck(plan_fingerprint(slots), (PhotoGap("", cover, "요청 간격"),)))
    # 뒤 원고도 재시도 대상으로 맞춰 2행이 먼저 선택된다.
    later = plan_ai_photos(other.keyword, BODY, True)
    for slot in later:
        cache.store(slot.prompt, b"cached")
    store.save(3, PhotoCheck(plan_fingerprint(later), (PhotoGap("", later[0].prompt, "503"),)))
    entered, resume = Event(), Event()
    calls = []
    monkeypatch.setattr(web_main, "pollinations_fetch", lambda k: lambda p: calls.append(p) or b"x")
    original = PrepareAiPhotosUseCase._find

    def pause(self, row):
        if row == 2 and not entered.is_set():
            entered.set()
            assert resume.wait(12)
        return original(self, row)

    monkeypatch.setattr(PrepareAiPhotosUseCase, "_find", pause)
    args = (web_main.PHOTO_CHECKS_PATH, web_main.AI_PHOTO_DIR, post, upload)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(web_main._publish_approved)
        try:
            assert entered.wait(5)
            if separate:
                ctx = multiprocessing.get_context("spawn")
                worker = ctx.Process(target=_during_lookup, args=args)
                worker.start()
                worker.join(10)
                assert worker.exitcode == 0
            else:
                _during_lookup(*args)
            decision = store.get(2)
            assert not decision.open_gaps
        finally:
            resume.set()
        assert future.result(timeout=5) == 0
    assert calls == []
    assert store.get(2) == decision
    assert cache.load(cover) == (normalize_upload(_jpeg()) if upload else None)
    assert post.status == PostStatus.PENDING and other.status == PostStatus.PUBLISHED
    wire["repo"] = InMemoryPostRepository([post])
    assert web_main._publish_approved() == 0
    assert post.status == PostStatus.PUBLISHED and not calls


def test_자동_발행_후_재준비와_겹쳐도_누락_경고를_보낸다(wire, monkeypatch):
    from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase

    post = _post(2, "원고", photos_ready=False)
    body = "도입" + "".join(f"\n## 제목{i}\n" + "x" * 800 for i in range(4))
    post.content = PostContent(title="원고", body_markdown=body)
    wire["repo"] = InMemoryPostRepository([post])
    slots = plan_ai_photos(post.keyword, body, True)
    assert len(slots) == 5
    wire["photo_fail"] = (slots[0].prompt, "사진 보관본 없음")
    store = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH)
    store.save(2, PhotoCheck(plan_fingerprint(slots)))
    latest = PhotoCheck(plan_fingerprint(slots), checked_at="재준비 완료")

    def refresh(self, row):
        assert post.status == PostStatus.PUBLISHED
        store.save(row, latest)
        return post

    monkeypatch.setattr(PrepareAiPhotosUseCase, "_find", refresh)
    assert web_main._publish_approved() == 0
    assert store.get(2) == latest
    warnings = [m for m, level in wire["notifier"].sent if level == "WARNING"]
    assert len(warnings) == 1 and "1장" in warnings[0] and "보관본" in warnings[0]


@pytest.mark.parametrize("legacy", [False, True])
def test_대시보드_수정은_보관본_없으면_편집기_전에_경고한다(wire, tmp_path, monkeypatch, legacy):
    from src.infrastructure.browser.naver import editor
    from src.infrastructure.browser.naver.adapter import NaverBrowserAdapter
    from src.infrastructure.persistence.json_photo_checks import DEFAULT_PHOTO_CHECKS_PATH
    from src.interface.web import platform

    monkeypatch.setattr(web_main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(web_main, "PHOTO_CHECKS_PATH", tmp_path / DEFAULT_PHOTO_CHECKS_PATH)
    monkeypatch.setattr(web_main, "make_browser", platform.make_browser)
    monkeypatch.setattr(NaverBrowserAdapter, "start", lambda self: None)
    monkeypatch.setattr(NaverBrowserAdapter, "stop", lambda self: None)
    monkeypatch.setattr(NaverBrowserAdapter, "login", lambda self: True)
    monkeypatch.setattr(editor, "open_update_editor", lambda *a: pytest.fail("편집기 호출"))
    post = _post(2, "예전 원고", photos_ready=not legacy)
    post.status, post.entry_id = PostStatus.REVISION_PENDING, "123"
    config = wire["config"]
    revise = web_main._build_reviser(config, InMemoryPostRepository([post]),
                                     platform.resolve_platform("naver", config))
    result = revise(2)
    assert result.outcome.value == "failed" and post.status == PostStatus.REVISION_PENDING
    assert "AI 사진 미리 만들기" in result.message and "본문" in result.message
    warnings = [m for m, level in wire["notifier"].sent if level == "WARNING"]
    assert len(warnings) == 1 and "사진 올리기" in warnings[0]


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("success", [True, False])
def test_공개_글_사진_경고는_발행_성공_때만_보낸다(wire, automatic, success):
    post = _post(2, "원고")
    repo = InMemoryPostRepository([post])
    wire["repo"] = repo
    prompt = plan_ai_photos(post.keyword, BODY, True)[0].prompt
    wire["photo_fail"] = (prompt, "사진 보관본 없음")
    if not success:
        wire["browser_kwargs"] = {"publish_error": "편집기 장애"}
    if automatic:
        web_main._publish_approved()
    else:
        config = wire["config"]
        profile = web_main.resolve_platform("naver", config)
        photos = web_main._naver_photos(config, repo)
        web_main._build_publisher(config, repo, profile, photos)(2)
    assert (post.status == PostStatus.PUBLISHED) is success
    alerts = [msg for msg, _ in wire["notifier"].sent if "공개 글을 확인" in msg]
    assert len(alerts) == int(success)


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("case", ["unconfirmed", "exception", "save", "offline", "failed"])
def test_사진_누락은_발행_여부에_맞게_기록하고_알린다(wire, monkeypatch, automatic, case):
    from copy import deepcopy

    from src.domain.entities.post import PUBLISH_UNCONFIRMED

    post = _post(2, "원고")
    repo = wire["repo"] = InMemoryPostRepository([post])
    prompt = plan_ai_photos(post.keyword, BODY, True)[0].prompt
    wire["photo_fail"] = (prompt, "사진 보관본 없음")
    if case == "exception":
        def timeout(self, post):
            raise TimeoutError("응답 없음")

        monkeypatch.setattr(MockBrowserAdapter, "publish", timeout)
    elif case in ("save", "offline"):
        stored = [deepcopy(post)]

        def save(item):
            if item.status == PostStatus.PUBLISHED:
                raise OSError("완료 저장 실패")
            stored[0] = deepcopy(item)

        monkeypatch.setattr(repo, "save", save)
        def read():
            if case == "offline" and stored[0].status == PostStatus.PUBLISHING:
                raise OSError("조회 실패")
            return [deepcopy(stored[0])]

        monkeypatch.setattr(repo, "find_all", read)
    else:
        error = PUBLISH_UNCONFIRMED if case == "unconfirmed" else "편집기 장애"
        wire["browser_kwargs"] = {"publish_error": error}

    if automatic:
        assert web_main._publish_approved() == 1
    else:
        config = wire["config"]
        profile = web_main.resolve_platform("naver", config)
        photos = web_main._naver_photos(config, repo)
        publish = web_main._build_publisher(config, repo, profile, photos)
        if case in ("save", "offline"):
            with pytest.raises(OSError, match="완료 저장 실패"):
                publish(2)
        else:
            assert publish(2).outcome.value == "failed"
    if case in ("save", "offline"):
        assert stored[0].status == PostStatus.PUBLISHING
    check = JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH).get(2)
    assert [g.prompt for g in check.open_gaps] == [prompt]
    warnings = [m for m, level in wire["notifier"].sent if "AI 사진 1장 빠짐" in m]
    assert len(warnings) == 1 and prompt not in warnings[0]
    assert ("공개 글을 확인" in warnings[0]) == (case in ("save", "offline"))
    assert "발행되지 않았습니다" not in warnings[0]
    assert ("블로그에서 발행 여부를 확인" in warnings[0]) == (case == "failed")
    assert ("발행 여부를 먼저 확인" in warnings[0]) == (case in ("unconfirmed", "exception"))


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("cause", ["driver", "editor", "url_timeout", "url_read"])
def test_확인_후_긴_오류도_사진_경고와_복구_제외를_유지한다(wire, monkeypatch, automatic, cause):
    from unittest.mock import Mock

    from src.application.use_cases.batch_recover import BatchRecoverUseCase
    from src.application.use_cases.reset_stuck_posts import ResetStuckPostsUseCase
    from src.infrastructure.browser.naver import editor
    from src.infrastructure.browser.naver.adapter import NaverBrowserAdapter

    post = _post(2, "원고")
    repo = wire["repo"] = InMemoryPostRepository([post])
    prompt = plan_ai_photos(post.keyword, BODY, True)[0].prompt
    long_error = "timeout Stacktrace " + "x" * 500
    clicks = []
    sb = Mock()
    monkeypatch.setattr(editor, "open_editor", lambda *a: None)
    monkeypatch.setattr(editor, "fill_title", lambda *a: None)
    monkeypatch.setattr(editor, "_click_first", lambda sb, selectors, label: clicks.append(label))
    monkeypatch.setattr(editor.time, "sleep", lambda seconds: None)
    if cause in ("driver", "editor"):
        error = RuntimeError if cause == "driver" else editor.NaverEditorError
        monkeypatch.setattr(editor, "_wait_published_url", Mock(side_effect=error(long_error)))
    else:
        monkeypatch.setattr(editor, "PUBLISH_URL_TIMEOUT", 0)
        sb.get_current_url.return_value = long_error
        if cause == "url_read":
            sb.get_current_url.side_effect = RuntimeError(long_error)

    def browser(*args, photo_failures, **kwargs):
        adapter = NaverBrowserAdapter("blog", draft_only=False)
        adapter.start = lambda: None
        adapter.stop = lambda: None
        adapter.login = lambda: True
        adapter._sb = sb
        adapter._save_failure_screenshot = lambda post: None
        adapter._paste_sections = lambda *a: photo_failures.append((prompt, "사진 보관본 없음"))
        return adapter

    monkeypatch.setattr(web_main, "make_browser", browser)
    if automatic:
        assert web_main._publish_approved() == 1
    else:
        config = wire["config"]
        profile = web_main.resolve_platform("naver", config)
        photos = web_main._naver_photos(config, repo)
        assert web_main._build_publisher(config, repo, profile, photos)(2).outcome.value == "failed"
    assert clicks == ["발행 버튼", "발행 확인 버튼"]
    saved = repo.find_failed()[0]
    assert len(saved.error_message) == 200
    assert saved.error_message.startswith(editor.PUBLISH_UNCONFIRMED)
    assert saved.is_publish_unconfirmed() and saved.may_be_on_blog()
    assert web_main.NAVER_PAUSE.reason() is None
    warnings = [m for m, level in wire["notifier"].sent if "AI 사진 1장 빠짐" in m]
    assert len(warnings) == 1 and "발행 여부를 먼저 확인" in warnings[0]
    assert "발행되지 않았습니다" not in warnings[0]
    assert len(JsonPhotoCheckStore(web_main.PHOTO_CHECKS_PATH).get(2).open_gaps) == 1
    assert BatchRecoverUseCase(repo).execute().recovered == 0
    assert BatchRecoverUseCase(repo).execute(force_unknown=True).recovered == 0
    assert ResetStuckPostsUseCase(repo, retry_failed=True).execute() == 0
    assert saved.status == PostStatus.FAILED
