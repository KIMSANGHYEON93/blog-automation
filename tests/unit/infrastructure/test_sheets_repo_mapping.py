"""GoogleSheetsPostRepository 행 ↔ Post 매핑 — 재시도·수정 이력·검증 지문 열 (gspread 없이)."""
from __future__ import annotations

import json
import logging
from datetime import datetime

import pytest

from src.domain.entities.post import Post
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.persistence.column_map import COL
from src.infrastructure.persistence.google_sheets_repo import GoogleSheetsPostRepository


class FakeSheet:
    def __init__(self, col_count: int = max(COL.values())):
        self.col_count = col_count
        self.cells: dict[tuple[int, int], str] = {}

    def update_cells(self, cells) -> None:
        for c in cells:
            assert c.col <= self.col_count, f"격자 밖 열 {c.col}"
            self.cells[(c.row, c.col)] = c.value

    def row(self, row: int) -> list[str]:
        width = max(col for (_, col) in self.cells) if self.cells else 0
        return [self.cells.get((row, col), "") for col in range(1, width + 1)]


def _repo(sheet: FakeSheet) -> GoogleSheetsPostRepository:
    repo = GoogleSheetsPostRepository.__new__(GoogleSheetsPostRepository)
    repo._sheet = sheet
    repo._header_row = 1
    return repo


def _row(**values: str) -> list[str]:
    row = [""] * max(COL.values())
    row[COL["keyword"] - 1] = "OAuth 개념"
    for key, value in values.items():
        row[COL[key] - 1] = value
    return row


def test_재시도_정보는_저장_후_다시_읽어도_유지된다():
    sheet = FakeSheet()
    repo = _repo(sheet)
    retry_at = datetime(2026, 10, 9, 13, 0, 0)
    post = Post(row_index=5, keyword="OAuth 개념", status=PostStatus.FAILED,
                error_message="timeout", retry_count=2, next_retry_at=retry_at)

    repo.save(post)
    back = repo._row_to_post(sheet.row(5), 5)

    assert back.retry_count == 2
    assert back.next_retry_at == retry_at


def test_새_열이_없는_예전_시트_행은_기본값():
    old_row = _row(status="발행실패")[: COL["revision_reason"]]  # A~AH까지만
    post = _repo(FakeSheet())._row_to_post(old_row, 5)
    assert post.retry_count == 0 and post.next_retry_at is None
    assert post.verified_body_hash == "" and post.approved_body_hash == ""


def test_새_열을_아직_안_만든_시트에는_그_열을_쓰지_않는다():
    sheet = FakeSheet(col_count=COL["revision_reason"])  # 마이그레이션 전 격자
    post = Post(row_index=5, keyword="k", status=PostStatus.FAILED, retry_count=1)
    _repo(sheet).save(post)  # 격자 밖 쓰기면 FakeSheet가 실패시킨다
    assert sheet.cells[(5, COL["status"])] == "발행실패"


def test_수정_이력은_Post_값으로_기록하고_최초_발행일은_덮지_않는다():
    sheet = FakeSheet()
    first = datetime(2026, 9, 1, 9, 0, 0)
    revised = datetime(2026, 10, 9, 10, 0, 0)
    post = Post(row_index=5, keyword="k", status=PostStatus.PUBLISHED, published_at=first,
                entry_id="1", published_url="https://t/1", revision_count=3, revised_at=revised)

    _repo(sheet).save(post)
    back = _repo(sheet)._row_to_post(sheet.row(5), 5)

    assert back.published_at == first
    assert back.revised_at == revised
    assert back.revision_count == 3


def test_검증_지문과_승인_지문을_저장하고_읽는다():
    sheet = FakeSheet()
    post = Post(row_index=5, keyword="k", verified_body_hash="aa", approved_body_hash="bb")
    _repo(sheet).save(post)
    back = _repo(sheet)._row_to_post(sheet.row(5), 5)
    assert (back.verified_body_hash, back.approved_body_hash) == ("aa", "bb")


def test_검증_의견과_틀렸다고_본_문장을_읽는다():
    verified = json.dumps({
        "quality_score": 65, "llm_reason": "크레딧 수치가 근거와 다름",
        "inaccurate_claims": ["초당 12크레딧이 듭니다", "Gen-9 모델"],
    }, ensure_ascii=False)
    post = _repo(FakeSheet())._row_to_post(_row(verified=verified), 5)
    assert post.quality_score == 65
    assert post.verification_note == (
        "크레딧 수치가 근거와 다름 — 확인할 문장: 「초당 12크레딧이 듭니다」 「Gen-9 모델」"
    )
    # 티스토리판은 llm_reason 없이 reason만 남긴다
    tistory = json.dumps({"quality_score": 95, "reason": "좋음"})
    assert _repo(FakeSheet())._row_to_post(_row(verified=tistory), 5).verification_note == "좋음"


def test_n8n이_쓰는_중복스킵은_경고_없이_보류로_읽는다(caplog):
    with caplog.at_level(logging.WARNING):
        assert GoogleSheetsPostRepository._parse_status("중복스킵") is PostStatus.HOLD
    assert "알 수 없는 상태값" not in caplog.text


def test_정말_모르는_상태값은_보류로_읽고_경고한다(caplog):
    with caplog.at_level(logging.WARNING):
        assert GoogleSheetsPostRepository._parse_status("이상한값") is PostStatus.HOLD
    assert "알 수 없는 상태값 '이상한값'" in caplog.text



def test_D열_콘텐츠유형을_읽는다():
    post = _repo(FakeSheet())._row_to_post(_row(content_type="템빨"), 5)
    assert post.content_type == "템빨"
    assert not post.allows_ai_photos


def test_AN열_발행승인지문은_더_이상_쓰지_않는다():
    """#28: 승인 없이 자동 발행 — 저장할 때 AN열(40번째)을 건드리지 않는다(예전 값은 그대로)."""
    sheet = FakeSheet()
    sheet.cells[(5, 40)] = "abcd|2026-12-09T16:30:05"
    _repo(sheet).save(Post(row_index=5, keyword="k"))
    assert sheet.cells[(5, 40)] == "abcd|2026-12-09T16:30:05"


def test_키워드_등록은_빈_뒤쪽_열을_보내지_않는다():
    """AN열(#16)을 더해도 머리글이 AM까지인 탭에 등록 행이 격자를 넘지 않게 한다."""
    class AppendSheet:
        appended: list[str] = []

        def get_all_values(self):
            return [["헤더"]]

        def append_row(self, row, value_input_option=None):
            AppendSheet.appended = row

    repo = GoogleSheetsPostRepository.__new__(GoogleSheetsPostRepository)
    repo._sheet = AppendSheet()
    repo._header_row = 1

    repo.add_keyword_row("OAuth 개념")

    assert len(AppendSheet.appended) == COL["created_at"]
    assert AppendSheet.appended[COL["keyword"] - 1] == "OAuth 개념"


@pytest.mark.parametrize(("raw", "expected_score"), [
    ("", 0),
    ("{broken", 0),
    ("[]", 0),
    ('{"quality_score":"invalid"}', 0),
    ('{"quality_score":90}', 90),
    ('{"quality_score":90,"passed":true}', 90),
    ('{"quality_score":90,"passed":"false"}', 90),
    ('{"quality_score":90,"passed":0}', 90),
])
def test_검증_실패가_명시되지_않은_행은_기존_점수_기준을_따른다(raw, expected_score):
    row = _row(status="발행대기", content="x" * 3500, verified=raw)
    post = _repo(FakeSheet())._row_to_post(row, 5)

    assert post.quality_score == expected_score
    assert post.publish_blockers(strict_placeholders=True) == post.publish_blockers()
    assert bool(post.publish_blockers()) == (expected_score < 70)


@pytest.mark.parametrize("score", [90, "invalid"])
def test_네이버_검증_실패_사유는_LLM_의견과_별도로_읽는다(score):
    verified = json.dumps({
        "quality_score": score,
        "passed": False,
        "reason": "구조 검사 실패: 키워드 반복 과다",
        "llm_reason": "사실 관계는 정확함",
    })
    row = _row(status="발행대기", content="x" * 3500, verified=verified)
    post = _repo(FakeSheet())._row_to_post(row, 5)

    assert "자동 검증 실패: 구조 검사 실패: 키워드 반복 과다" in post.publish_blockers(
        strict_placeholders=True,
    )
    # 티스토리는 같은 검증 셀이라도 기존 점수 규칙을 사용한다.
    assert bool(post.publish_blockers()) == (score == "invalid")


def test_검수필요_초안은_보류로_표시하고_수정한_본문을_유지한_채_복원한다():
    from src.application.use_cases.edit_post import EditPostUseCase
    from src.application.use_cases.list_posts import summarize

    class ReviewSheet(FakeSheet):
        def get_all_values(self):
            return [[], self.row(2)]

    sheet = ReviewSheet()
    values = _row(
        status="검수필요", title="새 제목", content="새 본문", tags="새 태그",
        meta_desc="새 설명", error_msg="검증 실패", verified='{"passed":false,"quality_score":0}',
    )
    sheet.cells = {(2, col): value for col, value in enumerate(values, 1)}
    repo = _repo(sheet)
    view = summarize(repo.find_all()[0])
    assert view.status is PostStatus.HOLD
    assert view.can_edit and view.can_restore and not view.can_publish
    assert (view.title, view.body_markdown, view.tags) == ("새 제목", "새 본문", "새 태그")
    assert (view.meta_description, view.error_message) == ("새 설명", "검증 실패")

    editor = EditPostUseCase(repo)
    editor.edit(2, title="수정 제목", body="수정 본문", tags="태그", category="IT")
    assert repo.find_all()[0].status is PostStatus.HOLD
    editor.restore(2)
    restored = summarize(repo.find_all()[0])
    assert restored.status is PostStatus.PENDING
    assert (restored.title, restored.body_markdown) == ("수정 제목", "수정 본문")
    assert restored.needs_approval and not restored.can_publish
