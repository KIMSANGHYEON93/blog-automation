"""관리자 비밀번호 초기화·변경.

- 초기화 `python -m src.interface.web reset-password`: 비밀번호를 잊었을 때 쓰는 기능이라
  웹이 아니라 이 Mac의 터미널에서만 돈다(로그인 없이 열리는 웹 초기화 화면은 그 자체가 공격 경로다).
- 변경(PasswordChanger): 로그인한 관리자가 현재 비밀번호를 확인한 뒤 대시보드에서 바꾼다(#35).

둘 다 해시와 함께 세션 시크릿도 새로 만든다 — 세션은 서명 쿠키라 비밀번호만 바꾸면
폰·브라우저에 남은 기존 로그인이 그대로 살아 있다.
"""
from __future__ import annotations

import os
import re
import secrets
import tempfile
import threading
from pathlib import Path
from typing import NamedTuple

from flask import Flask
from werkzeug.security import generate_password_hash

from src.interface.web.auth import AdminAuthenticator

MIN_PASSWORD_LENGTH = 12
_OWNER_ONLY = 0o600


class ResetResult(NamedTuple):
    password_hash: str
    secret_key: str


def set_env_values(text: str, values: dict[str, str]) -> str:
    """KEY=값 줄을 그 자리에서 바꾸고, 없는 키는 끝에 덧붙인다. 나머지 줄은 그대로."""
    pending = dict(values)
    lines = []
    for line in text.splitlines():
        match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)=", line)
        key = match.group(1) if match else ""
        lines.append(f"{key}={pending.pop(key)}" if key in pending else line)
    lines += [f"{key}={value}" for key, value in pending.items()]
    return "\n".join(lines) + "\n"


def reset_admin_password(env_path: Path, password: str) -> ResetResult:
    """해시·세션 시크릿을 바꿔 .env를 원자적으로 다시 쓴다(0600). 새 값을 돌려준다."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"비밀번호는 {MIN_PASSWORD_LENGTH}자 이상이어야 합니다")
    result = ResetResult(generate_password_hash(password), secrets.token_urlsafe(48))
    text = set_env_values(env_path.read_text(encoding="utf-8"), {
        # 해시에 $가 있어 dotenv 변수 치환을 막으려 작은따옴표로 감싼다
        "DASHBOARD_ADMIN_PASSWORD_HASH": f"'{result.password_hash}'",
        "DASHBOARD_SECRET_KEY": result.secret_key,
    })
    # 같은 디렉터리의 임시 파일에 쓴 뒤 교체 — 중간에 죽어도 .env가 반쯤 쓰인 채 남지 않는다
    fd, tmp = tempfile.mkstemp(dir=env_path.parent, prefix=".env.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, _OWNER_ONLY)
        os.replace(tmp, env_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return result


class PasswordChanger:
    """웹에서 바꾼 비밀번호를 .env와 실행 중인 앱 모두에 한 번에 반영한다(허브 재시작 불필요).

    허브의 두 앱(naver·tistory)은 이 객체와 그 인증기를 함께 쓴다. 바꾸면
    ① .env 해시·시크릿 교체(재시작 뒤에도 유지) ② 공유 인증기 해시 교체(두 앱 즉시 새 비밀번호)
    ③ 붙은 앱 모두의 SECRET_KEY 교체(기존 서명 쿠키 무효 → 다른 기기·탭 로그인 모두 끊김).
    .env 저장이 실패하면 ②·③은 하지 않는다 — 실행 중인 상태와 파일이 어긋나지 않게.
    """

    def __init__(self, env_path: Path, authenticator: AdminAuthenticator):
        self._env_path = env_path
        self.authenticator = authenticator
        self._apps: list[Flask] = []
        self._lock = threading.Lock()

    def attach(self, app: Flask) -> None:
        self._apps.append(app)

    def change(self, password: str) -> None:
        with self._lock:
            result = reset_admin_password(self._env_path, password)
            self.authenticator.replace_hash(result.password_hash)
            for app in self._apps:
                app.config["SECRET_KEY"] = result.secret_key
