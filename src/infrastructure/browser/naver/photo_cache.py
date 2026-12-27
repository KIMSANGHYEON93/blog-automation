"""미리 만든 AI 사진 보관(#20) — 프롬프트 해시를 파일 이름으로 `uploads/naver/ai/`에 둔다.

승인 전에 만든 사진을 발행 때 그대로 쓴다. 시드도 프롬프트로 정해지므로(images.py)
다시 받아도 같은 그림이지만, 발행 시각에 Pollinations가 402를 주면 받을 수 없다.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from pathlib import Path

DEFAULT_AI_PHOTO_DIR = "uploads/naver/ai"


class PhotoCache:
    def __init__(self, directory: str | Path):
        self._dir = Path(directory)

    def path(self, prompt: str) -> Path:
        # 프롬프트(LLM이 쓴 장면 설명 포함)는 경로에 쓰지 않는다 — 해시만
        name = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:24]
        return self._dir / f"{name}.jpg"

    def load(self, prompt: str) -> bytes | None:
        path = self.path(prompt)
        return path.read_bytes() if path.is_file() else None

    def store(self, prompt: str, data: bytes, *, only_if_missing: bool = False) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self.path(prompt)
        # 임시 파일 이름은 매번 새로 — 허브와 11:00 발행이 같은 사진을 함께 써도 엉키지 않게
        fd, temp = tempfile.mkstemp(dir=self._dir, prefix=f".{path.stem}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            if only_if_missing:
                # 다른 행에서도 같은 프롬프트를 쓸 수 있다. 생성본은 기존 파일을 교체하지 않는다.
                with contextlib.suppress(FileExistsError):
                    os.link(temp, path)
                Path(temp).unlink()
            else:
                os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
