"""JsonPhotoCheckStore — 글별 카드 이미지 점검 기록을 로컬 JSON 파일 하나에 둔다(#20).

시트에는 쓰지 않는다(사용자 결정 2026-12-12: 시트 쓰기·스키마 변경 없음).
형식: {"version": 1, "rows": {"19": {"plan", "checked_at", "resolved", "gaps": [...]}}}
파일이 깨졌으면 기록이 없는 것으로 본다 — 발행 쪽은 '미리 만들기 필요'로 막혀 안전하다.
허브(대시보드)와 11:00 launchd 발행은 다른 프로세스라, 읽고 고쳐 쓰는 동안 옆 잠금 파일에
fcntl.flock을 잡고 임시 파일은 매번 새 이름으로 만든다 — 한쪽 기록이 덮여 사라지지 않게.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.domain.ports.photo_check_port import PhotoCheckPort
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap

logger = logging.getLogger(__name__)

DEFAULT_PHOTO_CHECKS_PATH = "uploads/naver/photo_checks.json"
_VERSION = 1


class JsonPhotoCheckStore(PhotoCheckPort):
    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.RLock()  # 대시보드는 요청마다 스레드 — 읽고 고쳐 쓰는 사이를 막는다

        self._guarded = False

    @contextmanager
    def guard(self, row_index: int, expected: PhotoCheck | None) -> Iterator[bool]:
        with self._lock, self._file_lock():
            yield self.get(row_index) == expected

    def get(self, row_index: int) -> PhotoCheck | None:
        with self._lock:
            raw = self._read().get(str(row_index))
        return _decode(raw) if isinstance(raw, dict) else None

    def save(self, row_index: int, check: PhotoCheck) -> None:
        with self._lock, self._file_lock():
            rows = self._read()
            rows[str(row_index)] = _encode(check)
            self._write(rows)

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        """프로세스 사이 잠금 — 허브와 publish-approved가 같은 파일을 고쳐 쓸 때."""
        # 호출자는 항상 RLock을 보유한다. guard 안의 save는 같은 파일 잠금을 재사용한다.
        if self._guarded:
            yield
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._path.with_name(self._path.name + ".lock")
        with open(lock_path, "a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            self._guarded = True
            try:
                yield
            finally:
                self._guarded = False
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning(f"사진 점검 기록을 읽지 못함 — 없는 것으로 봄: {self._path} ({e})")
            return {}
        rows = data.get("rows") if isinstance(data, dict) else None
        return rows if isinstance(rows, dict) else {}

    def _write(self, rows: dict[str, Any]) -> None:
        text = json.dumps({"version": _VERSION, "rows": rows}, ensure_ascii=False, indent=1)
        fd, temp = tempfile.mkstemp(
            dir=self._path.parent, prefix=f".{self._path.stem}.", suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
            os.replace(temp, self._path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise


def _encode(check: PhotoCheck) -> dict[str, Any]:
    return {
        "plan": check.plan_fingerprint,
        "checked_at": check.checked_at,
        "resolved": check.resolved,
        "attempts": check.attempts,
        "gaps": [
            {"heading": g.heading, "prompt": g.prompt, "error_code": g.error_code}
            for g in check.gaps
        ],
    }


def _decode(raw: dict[str, Any]) -> PhotoCheck | None:
    try:
        gaps = tuple(
            PhotoGap(str(g["heading"]), str(g["prompt"]), str(g["error_code"]))
            for g in raw.get("gaps", [])
        )
        return PhotoCheck(
            str(raw["plan"]), gaps, str(raw.get("checked_at", "")), str(raw.get("resolved", "")),
            int(raw.get("attempts", 1)),  # 예전 기록은 1회로 본다(#28 N4)
        )
    except (KeyError, TypeError, ValueError) as e:
        logger.warning(f"사진 점검 기록 형식 오류 — 없는 것으로 봄: {e}")
        return None
