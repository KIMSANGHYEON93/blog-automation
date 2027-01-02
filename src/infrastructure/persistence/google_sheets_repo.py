"""GoogleSheetsPostRepository — PostRepository implementation using gspread."""
from __future__ import annotations

import contextlib
import json
import logging
import time
from datetime import datetime

import gspread
import requests
from google.auth.exceptions import TransportError
from google.oauth2.service_account import Credentials as GoogleCredentials
from gspread import Cell
from gspread.http_client import BackOffHTTPClient
from gspread.utils import ValueInputOption

from src.domain.entities.post import Post
from src.domain.ports.post_repository import PostRepository
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.persistence.column_map import (
    COL,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PUBLISHED,
    STATUS_PUBLISHING,
    STATUS_REVISING,
    STATUS_REVISION_PENDING,
    STATUS_WAITING,
)

logger = logging.getLogger(__name__)

SCOPES = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]

# 시트 R열에 섞여 있는 형식들 (저장은 항상 첫 번째 형식)
_DATETIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


def parse_sheet_datetime(raw: str) -> datetime | None:
    """시트 날짜 문자열을 datetime으로 변환. 해석 불가 값은 None.

    None이면 save()가 해당 셀을 건드리지 않으므로, 시트 일련번호처럼
    형식을 모르는 값이 덮어써지지 않는다.
    """
    value = (raw or "").strip()
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _parse_int(raw: str) -> int:
    try:
        return int((raw or "").strip() or 0)
    except ValueError:
        return 0


def _format_dt(value: datetime | None) -> str:
    return value.strftime(_DATETIME_FORMATS[0]) if value else ""


# n8n 'Sheets Update (중복스킵)'이 일부러 쓰는 상태값 — 보류로 읽되 경고하지 않는다
N8N_HOLD_STATUSES = frozenset({"중복스킵"})



def _verification_note(verified: dict) -> str:
    """검증 LLM 의견과 틀렸다고 본 문장. 네이버판은 llm_reason, 티스토리판은 reason에 남긴다."""
    reason = str(verified.get("llm_reason") or verified.get("reason") or "")
    claims = [c for c in verified.get("inaccurate_claims") or [] if isinstance(c, str)]
    if not claims:
        return reason
    quoted = " ".join(f"「{c}」" for c in claims)
    return f"{reason} — 확인할 문장: {quoted}" if reason else f"확인할 문장: {quoted}"

# 첫 연결(토큰 발급)이 SSL EOF로 끊기면 BackOffHTTPClient는 다시 시도하지 않는다 —
# 00:00 키워드 발굴이 25일 중 6일 이렇게 죽었다(2026-10~11). 끊긴 연결만 간격을 두고 다시 연다
_CONNECT_RETRY_DELAYS = (5, 15, 45)
_TRANSIENT_CONNECT_ERRORS = (TransportError, requests.exceptions.ConnectionError,
                             requests.exceptions.Timeout)
_sleep = time.sleep


def _open_spreadsheet(client: gspread.Client, sheet_name: str) -> gspread.Spreadsheet:
    for delay in _CONNECT_RETRY_DELAYS:
        try:
            return client.open(sheet_name)
        except _TRANSIENT_CONNECT_ERRORS as e:
            logger.warning(f"Google Sheets 연결 끊김 — {delay}초 뒤 다시 시도: {e}")
            _sleep(delay)
    return client.open(sheet_name)


class GoogleSheetsPostRepository(PostRepository):
    def __init__(self, creds_path: str, sheet_name: str, worksheet: str = ""):
        creds = GoogleCredentials.from_service_account_file(creds_path, scopes=SCOPES)
        client = gspread.authorize(creds, http_client=BackOffHTTPClient)
        spreadsheet = _open_spreadsheet(client, sheet_name)
        # 빈 값이면 첫 탭(티스토리). 네이버 글은 같은 파일의 naver_calendar 탭에 둔다.
        self._sheet = spreadsheet.worksheet(worksheet) if worksheet else spreadsheet.sheet1
        self._header_row = 1  # 1행은 헤더

    @staticmethod
    def _parse_status(raw: str) -> PostStatus:
        """시트의 상태 문자열을 PostStatus로 변환. 비표준 값은 HOLD 처리."""
        if not raw:
            return PostStatus.PENDING
        try:
            return PostStatus(raw)
        except ValueError:
            if raw not in N8N_HOLD_STATUSES:
                logger.warning("알 수 없는 상태값 '%s' → HOLD 처리", raw)
            return PostStatus.HOLD

    def _row_to_post(self, row_values: list, row_index: int) -> Post:
        def get(col_key: str) -> str:
            idx = COL[col_key] - 1
            return row_values[idx] if idx < len(row_values) else ""

        content = None
        body = get("content")
        if body:
            content = PostContent(
                title=get("title"),
                body_markdown=body,
                meta_description=get("meta_desc"),
                faq_schema=get("faq"),
                tags=get("tags"),
                thumbnail_url=get("thumbnail_url"),
                internal_link_keywords=get("internal_links"),
                references=get("references"),
            )

        # Haiku검증(W열)의 JSON에서 점수·판정 사유를 읽는다.
        quality_score = 0
        verification_note = ""
        verification_failure = ""
        raw_verified = get("verified")
        if raw_verified:
            try:
                verified_data = json.loads(raw_verified)
                if isinstance(verified_data, dict):
                    if verified_data.get("passed") is False:
                        reason = verified_data.get("reason")
                        verification_failure = (
                            reason.strip() if isinstance(reason, str) else ""
                        ) or "검증 미통과"
                    quality_score = int(verified_data.get("quality_score", 0))
                    verification_note = _verification_note(verified_data)
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

        # CWV 측정값 파싱
        cwv_lcp: float | None = None
        cwv_cls: float | None = None
        raw_lcp = get("cwv_lcp")
        raw_cls = get("cwv_cls")
        if raw_lcp:
            with contextlib.suppress(ValueError, TypeError):
                cwv_lcp = float(raw_lcp)
        if raw_cls:
            with contextlib.suppress(ValueError, TypeError):
                cwv_cls = float(raw_cls)

        post = Post(
            row_index=row_index,
            keyword=get("keyword"),
            category=get("category"),
            content_type=get("content_type").strip(),
            content=content,
            status=self._parse_status(get("status")),
            published_url=get("published_url"),
            published_at=parse_sheet_datetime(get("published_at")),
            error_message=get("error_msg"),
            entry_id=get("entry_id"),
            quality_score=quality_score,
            verification_note=verification_note,
            verification_failure=verification_failure,
            cwv_lcp=cwv_lcp,
            cwv_cls=cwv_cls,
            revision_count=_parse_int(get("revision_count")),
            revised_at=parse_sheet_datetime(get("revised_at")),
            retry_count=_parse_int(get("retry_count")),
            next_retry_at=parse_sheet_datetime(get("next_retry_at")),
            verified_body_hash=get("verified_body_hash").strip(),
            approved_body_hash=get("approved_body_hash").strip(),
        )

        raw_links = get("internal_links")
        if raw_links:
            try:
                parsed = json.loads(raw_links)
                if isinstance(parsed, list):
                    post.internal_link_keywords = [str(k) for k in parsed]
            except (json.JSONDecodeError, TypeError):
                pass

        return post

    def find_pending(self, limit: int = 5) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            if status_val == STATUS_PENDING:
                result.append(self._row_to_post(row, i))
                if len(result) >= limit:
                    break
        return result

    def find_stuck(self) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            if status_val == STATUS_PUBLISHING:
                result.append(self._row_to_post(row, i))
        return result

    def find_failed(self) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            if status_val == STATUS_FAILED:
                result.append(self._row_to_post(row, i))
        return result

    def find_published(self, limit: int = 50) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            if status_val == STATUS_PUBLISHED:
                result.append(self._row_to_post(row, i))
                if len(result) >= limit:
                    break
        return result

    def find_cwv_unchecked(self, limit: int = 10) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        cwv_col = COL["cwv_checked_at"] - 1
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            cwv_val = row[cwv_col] if len(row) > cwv_col else ""
            if status_val == STATUS_PUBLISHED and not cwv_val.strip():
                result.append(self._row_to_post(row, i))
                if len(result) >= limit:
                    break
        return result

    def find_revision_pending(self, limit: int = 5) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            if status_val == STATUS_REVISION_PENDING:
                result.append(self._row_to_post(row, i))
                if len(result) >= limit:
                    break
        return result

    def find_revising_stuck(self) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            if status_val == STATUS_REVISING:
                result.append(self._row_to_post(row, i))
        return result

    def find_all(self) -> list[Post]:
        all_rows = self._sheet.get_all_values()
        result = []
        for i, row in enumerate(all_rows[self._header_row:], start=self._header_row + 1):
            result.append(self._row_to_post(row, i))
        return result

    def save(self, post: Post) -> None:
        row = post.row_index
        updates = {
            COL["status"]: post.status.value,
            COL["error_msg"]: post.error_message,
            COL["published_url"]: post.published_url,
            COL["retry_count"]: str(post.retry_count) if post.retry_count else "",
            COL["next_retry_at"]: _format_dt(post.next_retry_at),
            COL["verified_body_hash"]: post.verified_body_hash,
            COL["approved_body_hash"]: post.approved_body_hash,
        }
        if post.published_at:  # 최초 발행일 — 수정 발행은 바꾸지 않는다(Post.mark_revised)
            updates[COL["published_at"]] = _format_dt(post.published_at)
        if post.entry_id:
            updates[COL["entry_id"]] = post.entry_id
        if post.revised_at:  # 자동·수동 수정 모두 Post 값으로 기록
            updates[COL["revision_count"]] = str(post.revision_count)
            updates[COL["revised_at"]] = _format_dt(post.revised_at)

        # 마이그레이션 전 시트(격자가 AH까지)에는 새 열을 쓰지 않는다 — 쓰면 저장 전체가 실패한다
        width = getattr(self._sheet, "col_count", None) or max(COL.values())
        cells = [
            Cell(row=row, col=col, value=value) for col, value in updates.items() if col <= width
        ]
        self._sheet.update_cells(cells)
        logger.debug(f"시트 업데이트: row={row}, status={post.status.value}")

    def save_content(self, post: Post) -> None:
        content = post.content
        values = {
            COL["title"]: content.title if content else "",
            COL["content"]: content.body_markdown if content else "",
            COL["tags"]: content.tags if content else "",
            COL["category"]: post.category,
        }
        cells = [Cell(row=post.row_index, col=col, value=v or "") for col, v in values.items()]
        self._sheet.update_cells(cells)
        logger.info(f"본문 수정 저장: row={post.row_index}")

    def save_cwv_record(
        self, row_index: int,
        lcp: float, cls_score: float,
    ) -> None:
        cells = [
            Cell(row=row_index, col=COL["cwv_lcp"], value=f"{lcp:.2f}"),
            Cell(row=row_index, col=COL["cwv_cls"], value=f"{cls_score:.3f}"),
            Cell(
                row=row_index, col=COL["cwv_checked_at"],
                value=datetime.now().strftime("%Y-%m-%d %H:%M"),
            ),
        ]
        self._sheet.update_cells(cells)
        logger.debug(f"CWV 기록: row={row_index}, LCP={lcp:.2f}, CLS={cls_score:.3f}")

    def set_note(self, row_index: int, note: str) -> None:
        """비고(Y열) — 대시보드 '본문 생성'이 n8n에 그 행만 생성하라고 표시할 때 쓴다."""
        self._sheet.update_cell(row_index, COL["note"], note)

    def save_category(self, row_index: int, category: str) -> None:
        self._sheet.update_cell(row_index, COL["category"], category)
        logger.debug(f"카테고리 저장: row={row_index}, category={category}")

    def count_published_today(self) -> int:
        today_str = datetime.now().strftime("%Y-%m-%d")
        all_rows = self._sheet.get_all_values()
        count = 0
        pub_at_col = COL["published_at"] - 1
        for row in all_rows[self._header_row:]:
            status_val = row[COL["status"] - 1] if len(row) >= COL["status"] else ""
            pub_at_val = row[pub_at_col] if len(row) > pub_at_col else ""
            if status_val == STATUS_PUBLISHED and pub_at_val.startswith(today_str):
                count += 1
        return count

    def save_thumbnail_url(self, row_index: int, thumbnail_url: str) -> None:
        self._sheet.update_cell(row_index, COL["thumbnail_url"], thumbnail_url)
        logger.debug(f"썸네일 URL 저장: row={row_index}, url={thumbnail_url[:80]}")

    def add_keyword_row(self, keyword: str) -> int:
        all_rows = self._sheet.get_all_values()
        next_no = len(all_rows)  # 헤더 제외한 데이터 수 + 1
        new_row_index = len(all_rows) + 1

        row_data = [""] * max(COL.values())
        row_data[COL["no"] - 1] = str(next_no)
        row_data[COL["keyword"] - 1] = keyword
        row_data[COL["status"] - 1] = STATUS_WAITING
        row_data[COL["created_at"] - 1] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 뒤쪽 빈 열은 보내지 않는다 — 새 열(AN 등)을 머리글에 아직 안 넣은 탭의 격자를 넘지 않게
        last = max(i for i, value in enumerate(row_data) if value) + 1
        self._sheet.append_row(row_data[:last], value_input_option=ValueInputOption.raw)
        logger.info(f"키워드 등록: row={new_row_index}, keyword={keyword}")
        return new_row_index
