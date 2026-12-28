"""사람이 자리에 올린 사진 보관(#43) — `uploads/naver/slots/`에 자리 이름의 해시로 둔다.

예전 `uploads/naver/ai/`에는 Pollinations 사진(워터마크 있음)과 올린 사진이 섞여 있고 파일만으로
구별할 수 없어 읽지 않는다. 이 폴더에는 사람이 올린 사진만 들어온다.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

DEFAULT_SLOT_PHOTO_DIR = "uploads/naver/slots"


class PhotoCache:
    def __init__(self, directory: str | Path):
        self._dir = Path(directory)

    def path(self, name: str) -> Path:
        # 자리 이름(키워드·소제목)은 경로에 쓰지 않는다 — 해시만
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]
        return self._dir / f"{digest}.jpg"

    def load(self, name: str) -> bytes | None:
        path = self.path(name)
        return path.read_bytes() if path.is_file() else None

    def store(self, name: str, data: bytes) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self.path(name)
        # 임시 파일 이름은 매번 새로 — 허브와 11:00 발행이 같은 사진을 함께 써도 엉키지 않게
        fd, temp = tempfile.mkstemp(dir=self._dir, prefix=f".{path.stem}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
