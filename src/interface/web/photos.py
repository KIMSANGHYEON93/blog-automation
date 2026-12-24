"""네이버 글 화면 'AI 사진'(#20) — 미리 만들기, 빠진 자리 프롬프트 복사·자리별 사진 올리기,
'사진 없이 진행'.

미리 만들기는 작업 실행기(kind 'photos')로 돌린다 — 사진 5장에 1~2분이라 요청 안에서 하지 않는다.
CSRF는 app의 before_request가 모든 POST에 검사한다. 복사 버튼은 static/copy.js(CSP script-src
'self') — 스크립트가 없어도 프롬프트 칸은 읽기 전용 글상자라 길게 눌러 복사할 수 있다.
"""
from __future__ import annotations

from typing import Protocol

from flask import Flask, abort, flash, redirect, request, url_for

from src.application.services.photo_gate import PhotoGate, PhotoStatus
from src.application.use_cases.list_posts import PostSummary
from src.application.use_cases.prepare_ai_photos import GapFillResult, PrepareAiPhotosUseCase
from src.domain.services.photo_check_policy import RESOLVED_BY_UPLOAD, RESOLVED_WITHOUT_PHOTO
from src.interface.web.jobs import PublishJobRunner


class _Reader(Protocol):
    def get(self, row_index: int) -> PostSummary | None: ...


class PhotoDesk:
    """대시보드가 쓰는 사진 점검 창구 — 화면 상태와 해제."""

    def __init__(self, gate: PhotoGate, prepare: PrepareAiPhotosUseCase):
        self.gate = gate  # 자동 발행 대상 선택(PublishReadyPostUseCase)도 같은 기준을 쓴다
        self._prepare = prepare

    def status(self, post: PostSummary) -> PhotoStatus | None:
        if not post.body_markdown:
            return None
        return self.gate.status_of(
            post.row_index, post.keyword, post.body_markdown, post.ai_photos,
        )

    def resolve_upload(self, row_index: int) -> bool:
        return self._prepare.resolve(row_index, RESOLVED_BY_UPLOAD)

    def resolve_without_photo(self, row_index: int) -> bool:
        return self._prepare.resolve(row_index, RESOLVED_WITHOUT_PHOTO)

    def fill_gap(self, row_index: int, number: int, data: bytes) -> GapFillResult:
        return self._prepare.fill_gap(row_index, number, data)


def register_photo_routes(
    app: Flask, desk: PhotoDesk, reader: _Reader, runner: PublishJobRunner,
) -> None:
    app.jinja_env.globals["photo_status"] = desk.status
    app.jinja_env.globals["photo_check_enabled"] = runner.enabled("photos")

    @app.post("/posts/<int:row_index>/photos/prepare")
    def prepare_photos(row_index: int):  # type: ignore[no-untyped-def]
        if not runner.enabled("photos") or reader.get(row_index) is None:
            abort(404)
        job_id = runner.submit(row_index, kind="photos")
        if job_id is None:
            flash("이미 진행 중인 작업이 있습니다. 끝난 뒤 다시 시도하세요.", "error")
            return redirect(url_for("post_detail", row_index=row_index))
        return redirect(url_for("job_status", job_id=job_id))

    @app.post("/posts/<int:row_index>/photos/skip")
    def skip_photos(row_index: int):  # type: ignore[no-untyped-def]
        if reader.get(row_index) is None:
            abort(404)
        if desk.resolve_without_photo(row_index):
            flash("빠진 사진 없이 진행합니다 — 그 자리는 비운 채 발행됩니다. "
                  "이제 발행할 수 있습니다(자동 발행 대상).", "success")
        else:
            flash("해제할 빠진 사진이 없습니다.", "info")
        return redirect(url_for("post_detail", row_index=row_index))

    @app.post("/posts/<int:row_index>/photos/gap/<int:number>")
    def fill_photo_gap(row_index: int, number: int):  # type: ignore[no-untyped-def]
        """빈 자리 하나에 직접 만든 사진을 넣는다 — 그 소제목 아래에 붙고, 본문은 그대로."""
        if reader.get(row_index) is None:
            abort(404)
        upload = request.files.get("photo")
        result = desk.fill_gap(row_index, number, upload.read() if upload else b"")
        if not result.ok:
            flash(result.message, "error")
        elif result.remaining:
            flash(f"{result.message}. 빈 자리가 {result.remaining}곳 남았습니다.", "success")
        else:
            flash(f"{result.message}. 빈 자리를 모두 채웠습니다 — 이제 발행할 수 있습니다"
                  "(자동 발행 대상).", "success")
        return redirect(url_for("post_detail", row_index=row_index))
