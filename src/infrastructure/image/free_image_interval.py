"""키 없는 사진 주소의 IP별 간격을 같은 설치 경로의 프로세스들이 공유한다."""
from __future__ import annotations

import fcntl
import math
import os
import time
from collections.abc import Callable
from pathlib import Path

INTERVAL = 50.0
DEFAULT_PATH = Path(__file__).resolve().parents[3] / ".pollinations-free.last"


class FreeImageInterval:
    def __init__(self, path: Path = DEFAULT_PATH, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.path = path
        self.clock = clock
        self.sleep = sleep

    def _reserve(self) -> float:
        # 대기 후 다시 확인한다. 동시에 깨거나 노트북이 잠들어도 한 번에 한 요청만 보낸다.
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            now = self.clock()
            try:
                last = float(self.path.read_text(encoding="ascii"))
            except FileNotFoundError:
                last = None
            except ValueError:
                last = now
            if last is not None and (not math.isfinite(last) or last < 0 or last > now):
                last = now
            delay = 0.0 if last is None else last + INTERVAL - now
            if 0 < delay < INTERVAL:
                return delay
            # 재부팅·손상·역행이면 지금부터 한 간격을 보수적으로 확보한다.
            with self.path.open("w", encoding="ascii") as state:
                state.write(str(now))
                state.flush()
                os.fsync(state.fileno())
            return max(0.0, delay)

    def acquire(self) -> bool:
        """잠금 밖에서만 대기한다. 시계 정지·과도한 경합·기록 불가 시 요청하지 않는다."""
        for _ in range(12):
            try:
                delay = self._reserve()
            except BlockingIOError:
                self.sleep(0.05)
                continue
            except OSError:
                return False
            if not delay:
                return True
            self.sleep(delay)
        return False
