"""NotificationPort — Domain interface for notifications."""
from __future__ import annotations

from abc import ABC, abstractmethod


class NotificationPort(ABC):
    @abstractmethod
    def send(self, message: str, level: str = "INFO") -> bool:
        """알림 전송. level: INFO, WARNING, ERROR.

        Returns:
            True if sent successfully.
        """
        ...

    def send_once(self, message: str, level: str = "INFO") -> bool | None:
        """성공 True, 확정 거부 False, 결과 불명 None."""
        return True if self.send(message, level) else None
