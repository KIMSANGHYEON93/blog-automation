"""상세 화면 '자동 발행 승인'(#16) — 네이버 승인 글을 정해진 시각에 기계가 발행한다.

승인은 지금 본문에만 유효하고(Post.approve_for_auto_publish), 발행 불가 사유가 있으면
거부한다. 발행은 launchd가 `python -m src.interface.web publish-approved`로 한다.
CSRF는 app의 before_request가 모든 POST에 검사한다. JS 없음.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time

from flask import Flask, flash, redirect, url_for

from src.application.use_cases.edit_post import (
    AutoPublishNotSavedError,
    EditPostUseCase,
    PostNotEditableError,
)
from src.domain.exceptions import AutoPublishNotAllowedError


def register_auto_publish_routes(
    app: Flask, editor: EditPostUseCase, at: time, clock: Callable[[], datetime],
) -> None:
    app.jinja_env.globals["auto_publish_time"] = at.strftime("%H:%M")

    @app.post("/posts/<int:row_index>/auto-approve")
    def auto_approve_post(row_index: int):  # type: ignore[no-untyped-def]
        try:
            editor.approve_auto_publish(row_index, clock())
        except PostNotEditableError:
            flash("없는 글은 승인할 수 없습니다.", "error")
        except AutoPublishNotAllowedError as e:
            flash(f"{e} — 고친 뒤 다시 승인하세요.", "error")
        except AutoPublishNotSavedError as e:
            flash(str(e), "error")
        else:
            flash(f"자동 발행을 승인했습니다. 매일 {at:%H:%M}에 먼저 승인된 글부터 1건 발행합니다. "
                  "본문을 고치면 승인이 풀립니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))

    @app.post("/posts/<int:row_index>/auto-revoke")
    def auto_revoke_post(row_index: int):  # type: ignore[no-untyped-def]
        try:
            editor.revoke_auto_publish(row_index)
        except PostNotEditableError:
            flash("없는 글입니다.", "error")
        else:
            flash("자동 발행 승인을 취소했습니다.", "success")
        return redirect(url_for("post_detail", row_index=row_index))
