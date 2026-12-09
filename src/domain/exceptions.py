"""Domain exception hierarchy."""


class DomainError(Exception):
    """Base exception for all domain errors."""


class InvalidStatusTransitionError(DomainError):
    """Raised when a post status transition violates business rules."""

    def __init__(self, current_status, target_status):
        self.current_status = current_status
        self.target_status = target_status
        super().__init__(
            f"Cannot transition from {current_status.value} to {target_status.value}"
        )


class PostNotPublishableError(DomainError):
    """Raised when attempting to publish a post that is not in publishable state."""


class ContentMissingError(DomainError):
    """Raised when post content is required but missing."""


class DailyPublishLimitError(DomainError):
    """Raised when the blog platform's daily publish limit is reached."""


class PostNotRevisableError(DomainError):
    """수정 불가 상태에서 수정 시도 시 발생."""


class LoginFailedError(DomainError):
    """블로그 플랫폼 로그인 실패.

    조용히 return하면 exit 0이 되어 launchd가 성공으로 기록하고,
    장애가 몇 달간 드러나지 않는다(2026-05-06 ~ 09-21 실제 사례).
    예외로 올려 main()의 알림·non-zero 종료 경로를 타게 한다.
    """


class LoginChallengeError(LoginFailedError):
    """로그인 제출 뒤 카카오 보안문제(캡차) 화면이 떴다.

    사람만 풀 수 있고, 자동으로 다시 시도하면 계정 제한으로 번질 수 있다.
    일반 로그인 실패와 구분해 그날 자동 로그인을 멈추는 데 쓴다.
    """


class LoginBlockedError(LoginFailedError):
    """오늘 캡차가 감지돼 자동 로그인을 시도하지 않고 건너뛰었다.

    다음 날 또는 사람이 로그인에 성공하면 풀린다.
    """


class AutoPublishNotAllowedError(DomainError):
    """발행을 막는 사유가 있는 글에 자동 발행 승인을 시도했다(#16).

    [[직접 해 보니]] 미입력·품질 점수 미달 등 — 승인으로 게이트를 넘을 수 없다.
    """

    def __init__(self, blockers: list[str]):
        self.blockers = list(blockers)
        super().__init__("자동 발행 승인 불가: " + ", ".join(self.blockers))
