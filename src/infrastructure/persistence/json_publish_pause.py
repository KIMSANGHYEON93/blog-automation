"""예약 실행과 허브가 공유한다. 파일이 없을 때만 자동 발행 허용."""
from __future__ import annotations

import fcntl
import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable
from uuid import uuid4

from src.domain.ports.publish_pause import Finish, PendingPublication, Restore, Verify
from src.domain.services.secret_masking import mask_secrets


class JsonPublishPause:
    def __init__(self, path: Path):
        self.path = path

    def reason(self) -> str | None:
        return self._read()[0]

    def _read(self) -> tuple[str | None, str | None, bool]:
        identity = None
        try:
            with self.path.open(encoding="utf-8") as source:
                info = os.fstat(source.fileno())
                identity = f"{info.st_ino}-{info.st_mtime_ns}-{info.st_size}"
                state = json.load(source)
            reason = state["reason"]
            if state["paused"] is True and isinstance(reason, str) and reason.strip():
                key = state.get("id") or identity
                return mask_secrets(reason), key, bool(state.get("protecting"))
        except FileNotFoundError:
            return None, None, False
        except (OSError, ValueError, KeyError, TypeError):
            logging.exception("자동 발행 중단 상태 읽기 실패")
        return "중단 기록을 읽을 수 없습니다. 파일과 권한을 확인하세요.", identity, False

    def snapshot(self) -> tuple[str | None, str | None]:
        reason, key, protecting = self._read()
        if protecting:
            # 프로세스 종료로 남은 보호 기록만 사람이 확인 후 해제할 수 있다.
            try:
                with self._locked(wait=False):
                    reason, key, _ = self._read()
            except BlockingIOError:
                return "자동 발행 진행 중 — 결과 저장 대기", None
            except OSError:
                return reason, None
        return reason, key

    @contextmanager
    def _locked(self, wait: bool = True) -> Iterator[None]:
        # 상태 파일은 교체되므로 별도 파일의 inode를 잠근다.
        with self.path.with_suffix(".json.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def _write(
        self, reason: str, protecting: bool = False, pending: PendingPublication | None = None,
    ) -> None:
        state = {"id": uuid4().hex, "protecting": protecting,
                 "paused": True, "reason": mask_secrets(reason),
                 "paused_at": datetime.now().astimezone().isoformat()}
        if pending:
            state.update(row=pending.row, published_day=pending.day.isoformat(),
                         url=pending.url, before_call=pending.before_call)
        self._persist(state)

    def _persist(self, state: dict[str, object]) -> None:
        with NamedTemporaryFile(dir=self.path.parent, prefix=self.path.name,
                                delete=False, mode="w", encoding="utf-8") as out:
            temp = Path(out.name)
            try:
                json.dump(state, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
                temp.replace(self.path)
            except OSError:
                # 교체만 금지된 경우에도 재시작 뒤 차단한다. 기존 보호 기록은 보존한다.
                try:
                    os.link(temp, self.path)
                except OSError:
                    logging.exception("자동 발행 보호 기록 대체 저장 불가")
                raise
            finally:
                temp.unlink(missing_ok=True)

    def pause(self, reason: str) -> None:
        with self._locked():
            self._write(reason)

    @contextmanager
    def protect(self, row: int, manual: Verify | None = None) -> Iterator[Finish]:
        """수동 발행도 같은 잠금 아래 보호하고 실패 시 기존 중단을 복원한다."""
        with self._locked():
            previous = None
            if self.reason():
                if manual is None or not self._confirmed(manual):
                    raise OSError("이전 발행 기록 미확인")
                previous = json.loads(self.path.read_text(encoding="utf-8"))
            self._write(f"{row}행 발행 결과 기록 미완료 — 시트 복구 후 재개",
                        protecting=True, pending=PendingPublication(row, date.today()))

            def finish(result: str | PendingPublication | Restore | None) -> None:
                if result is Restore.PREVIOUS and previous is not None:
                    self._persist(previous)
                elif result is None or result is Restore.PREVIOUS:
                    self.path.unlink(missing_ok=True)
                elif isinstance(result, PendingPublication):
                    if result.before_call:
                        detail = "발행 요청 전 저장 오류 — 원본 발행대기 확인 후 재개"
                    else:
                        detail = "외부 발행 완료 — 시트 발행일과 URL 복구 후 재개"
                    self._write(f"{result.row}행 {result.day} {detail}", pending=result)
                else:
                    self._write(result)

            yield finish

    def remind(self, send: Callable[[], bool | None]) -> None:
        """발송 여부가 불분명하면 예약을 유지한다. 명시적인 실패만 재시도한다."""
        with self._locked():
            if not self.path.exists():
                return
            state = json.loads(self.path.read_text(encoding="utf-8"))
            started = datetime.fromisoformat(state["paused_at"])
            today = datetime.now().astimezone().date()
            if started.astimezone().date() >= today:
                return
            marker = self.path.with_suffix(".json.reminder")
            key = f"{started.isoformat()} {today}"
            if marker.exists() and marker.read_text(encoding="utf-8") == key:
                return
            marker.write_text(key, encoding="utf-8")
            if send() is False:
                marker.unlink(missing_ok=True)

    def _confirmed(self, verify: Verify | None) -> bool:
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return True
        except (ValueError, OSError):
            return False
        if not isinstance(state, dict) or state.get("paused") is not True:
            return False
        if "row" not in state:
            return not state.get("protecting") and "published_day" not in state
        try:
            pending = PendingPublication(state["row"], date.fromisoformat(state["published_day"]),
                                         state.get("url", ""), state.get("before_call") is True)
            return verify is not None and verify(pending)
        except Exception:
            logging.exception("발행 결과 시트 대조 실패")
            return False

    def reconciled(self, verify: Verify) -> bool:
        with self._locked():
            return self._confirmed(verify)

    def resume(self, expected: str | None = None, verify: Verify | None = None) -> bool:
        reason, key = self.snapshot()
        if not reason:
            return expected is None
        if not key or (expected is not None and expected != key):
            return False
        with self._locked():
            if self._read()[1] != key or not self._confirmed(verify):
                return False
            self.path.unlink(missing_ok=True)
            return True
