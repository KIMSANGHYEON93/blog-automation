"""예약 작업 진입점의 실패 알림. 외부 시트와 텔레그램은 호출하지 않는다."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from gspread.exceptions import APIError

from scripts import update_dashboard
from src.domain.value_objects.brain_term import BrainTerm
from src.domain.value_objects.keyword_suggestion import KeywordSuggestion
from src.infrastructure.persistence.in_memory_repo import InMemoryPostRepository
from src.infrastructure.seo import keyword_researcher
from src.interface import cli

PRIVATE = "token=private-token https://docs.google.com/spreadsheets/d/private-sheet"


@pytest.fixture
def sheet_error():
    response = Mock()
    response.json.return_value = {"error": {"code": 403, "message": PRIVATE}}
    return APIError(response)


def assert_alert(notifier, task, detail):
    notifier.send.assert_called_once()
    message = notifier.send.call_args.args[0]
    assert task in message and detail in message
    assert "private-token" not in message and "private-sheet" not in message


@pytest.fixture
def keyword_job(monkeypatch):
    notifier = Mock()
    repo = InMemoryPostRepository()
    query = KeywordSuggestion(keyword="OpenTelemetry", impressions=10, position=3)
    monkeypatch.setattr(cli, "load_dotenv", Mock())
    monkeypatch.setattr(cli, "setup_logging", Mock())
    monkeypatch.setattr(cli, "_build_notification", lambda: notifier)
    monkeypatch.setattr(cli.sys, "argv", ["cli", "--discover-keywords", "--auto-register"])
    config = SimpleNamespace(
        google_creds="fake", sheet_name="fake", site_profile_path="absent.json",
        tistory_blog="example", validate=Mock(),
    )
    monkeypatch.setattr(cli.Config, "from_env", lambda: config)
    monkeypatch.setattr(cli, "GoogleSheetsPostRepository", Mock(return_value=repo))
    monkeypatch.setattr(
        keyword_researcher, "GscKeywordResearchAdapter",
        lambda: SimpleNamespace(fetch_queries=Mock(return_value=[query])),
    )
    monkeypatch.setattr(
        cli, "SheetsBrainTermAdapter",
        lambda **kw: SimpleNamespace(fetch_terms=lambda: [
            BrainTerm(name="Kubernetes", definition="설명"),
        ]),
    )
    return notifier, repo


def test_키워드_시트_연결_실패는_한번만_알리고_원래_예외를_유지(
    keyword_job, sheet_error, caplog,
):
    notifier, _ = keyword_job
    notifier.send.side_effect = RuntimeError("알림 실패")
    cli.GoogleSheetsPostRepository.side_effect = sheet_error

    with pytest.raises(APIError) as caught:
        cli.main()

    assert caught.value is sheet_error
    assert PRIVATE in caplog.text
    assert_alert(notifier, "키워드 등록", "403")


def test_키워드_등록과_보충_쓰기가_실패해도_한번만_알린다(
    monkeypatch, keyword_job, sheet_error, caplog,
):
    notifier, repo = keyword_job
    notifier.send.side_effect = RuntimeError("알림 실패")
    write = Mock(side_effect=sheet_error)
    monkeypatch.setattr(repo, "add_keyword_row", write)

    assert cli.main() is None

    assert write.call_count == 2
    assert PRIVATE in caplog.text
    assert_alert(notifier, "키워드 등록", "시트 쓰기 실패 2건")


def test_키워드_등록_성공은_알리지_않는다(keyword_job):
    notifier, repo = keyword_job

    cli.main()

    assert [post.keyword for post in repo.find_all()] == ["OpenTelemetry"]
    notifier.send.assert_not_called()


@pytest.fixture
def dashboard_job(monkeypatch, tmp_path):
    creds = tmp_path / "fake.json"
    creds.touch()
    notifier = Mock()
    monkeypatch.setattr(update_dashboard, "_build_notification", lambda: notifier, raising=False)
    monkeypatch.setattr(update_dashboard.sys, "argv", ["dashboard", "--creds", str(creds)])
    monkeypatch.delenv("TISTORY_BLOG", raising=False)
    book = Mock()
    book.sheet1.get_all_values.return_value = [[]]
    connect = Mock(return_value=book)
    monkeypatch.setattr(update_dashboard, "connect", connect)
    for name in (
        "update_dashboard_tab", "fill_keyword_meta", "update_keyword_pyramid",
        "update_pipeline_log", "update_sheet2_references", "update_usage_guide",
    ):
        monkeypatch.setattr(update_dashboard, name, Mock())
    return notifier, connect


@pytest.mark.parametrize("phase", ["connect", "write"])
def test_대시보드_실패는_한번만_알리고_원래_예외를_유지(dashboard_job, sheet_error, phase):
    notifier, connect = dashboard_job
    notifier.send.side_effect = RuntimeError("알림 실패")
    operation = connect if phase == "connect" else update_dashboard.update_dashboard_tab
    operation.side_effect = sheet_error

    with pytest.raises(APIError) as caught:
        update_dashboard.main()

    assert caught.value is sheet_error
    assert PRIVATE in str(caught.value)
    assert_alert(notifier, "성과 대시보드 갱신", "403")


def test_대시보드_갱신_성공은_알리지_않는다(dashboard_job):
    notifier, _ = dashboard_job

    update_dashboard.main()

    update_dashboard.update_dashboard_tab.assert_called_once()
    notifier.send.assert_not_called()
