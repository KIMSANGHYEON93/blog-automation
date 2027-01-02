"""환경변수로 기존 알림 어댑터를 조립하고 작업 오류를 전달한다."""
from __future__ import annotations

import contextlib
import os
from typing import Callable

from gspread.exceptions import APIError

from src.domain.ports.notification_port import NotificationPort


def build_notification() -> NotificationPort:
    """알림 어댑터 조립. 환경변수 미설정 시 NullAdapter."""
    slack_url = os.getenv("SLACK_WEBHOOK_URL", "")
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat = os.getenv("TELEGRAM_CHAT_ID", "")

    if slack_url:
        from src.infrastructure.notification.slack_adapter import SlackNotificationAdapter
        return SlackNotificationAdapter(webhook_url=slack_url)
    if telegram_token and telegram_chat:
        from src.infrastructure.notification.telegram_adapter import (
            TelegramNotificationAdapter,
        )
        return TelegramNotificationAdapter(
            bot_token=telegram_token, chat_id=telegram_chat,
        )

    from src.infrastructure.notification.null_adapter import NullNotificationAdapter
    return NullNotificationAdapter()


def send_error(build: Callable[[], NotificationPort], message: str) -> None:
    """알림 실패가 작업의 종료 상태를 바꾸지 않게 한 번만 전송한다."""
    with contextlib.suppress(Exception):
        build().send(message, level="ERROR")


def sheet_job_error_summary(error: Exception) -> str:
    """외부 오류 원문 대신 검증된 HTTP 코드만 알림에 포함한다."""
    if isinstance(error, APIError) and type(error.code) is int and 400 <= error.code <= 599:
        return f"시트 API 오류 (HTTP {error.code})"
    return "실행 오류 (작업 로그 확인)"
