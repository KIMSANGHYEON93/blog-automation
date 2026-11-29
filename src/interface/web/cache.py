"""느린 읽기(시트 전체·검색광고 API)를 프로세스 메모리에 잠깐 들고 있는다.

- 신선하면(fresh) 그대로 준다.
- 조금 오래됐으면(max_stale 안) 이전 값을 바로 주고 뒤에서 새로 읽는다.
- 값이 없거나 너무 오래됐으면 읽기를 시작하고 기다린다. wait를 주면 그 시간까지만 — 넘기면 None.

캐시 키는 없다(인스턴스 하나가 값 하나). 실패 로그는 mask_secrets를 거친다.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Generic, TypeVar

from src.domain.services.secret_masking import mask_secrets

logger = logging.getLogger(__name__)

T = TypeVar("T")
_MISSING = object()
GET_ATTEMPTS = 3  # 읽는 사이 invalidate가 겹칠 때 다시 읽는 횟수


def _background(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, daemon=True).start()


class RefreshingCache(Generic[T]):
    def __init__(
        self,
        load: Callable[[], T],
        *,
        fresh_seconds: float,
        max_stale_seconds: float,
        fresh_for: Callable[[T], float] | None = None,  # 값마다 신선 기간(예: 빈 결과는 짧게)
        clock: Callable[[], float] = time.monotonic,
        start: Callable[[Callable[[], None]], None] = _background,
        name: str = "캐시",
    ):
        self._load = load
        self._fresh_seconds = fresh_seconds
        self._max_stale = max_stale_seconds
        self._fresh_for = fresh_for
        self._clock = clock
        self._start = start
        self._name = name
        self._lock = threading.RLock()  # start가 같은 스레드에서 바로 실행돼도(테스트) 막히지 않게
        self._value: object = _MISSING
        self._loaded_at = 0.0
        self._generation = 0  # invalidate마다 +1 — 그 전에 시작한 읽기 결과는 버린다
        self._loading: threading.Event | None = None
        self._loading_generation = -1
        self._error: Exception | None = None

    def warm(self) -> None:
        """뒤에서 미리 읽어 둔다(앱 시작 때). 성공하면 INFO 한 줄 — 운영에서 돌았는지 확인용."""
        with self._lock:
            self._begin_load(announce=True)

    def invalidate(self) -> None:
        """값을 버리고 바로 새로 읽기 시작한다 — 대시보드에서 시트를 고친 직후."""
        with self._lock:
            self._generation += 1
            self._value = _MISSING
            self._begin_load()

    def update(self, change: Callable[[T], T]) -> None:
        """들고 있는 값을 고친다(값이 없으면 아무것도 안 한다)."""
        with self._lock:
            if self._value is not _MISSING:
                self._value = change(self._value)  # type: ignore[arg-type]

    def get(self, wait: float | None = None) -> T | None:
        """값을 준다. wait 안에 못 읽으면 None, 읽기가 실패하면 그 예외를 올린다."""
        for _ in range(GET_ATTEMPTS):
            with self._lock:
                if self._value is not _MISSING:
                    value: T = self._value  # type: ignore[assignment]
                    age = self._clock() - self._loaded_at
                    if age < self._fresh(value):
                        return value
                    event = self._begin_load()
                    if age < self._max_stale:
                        return value
                else:
                    event = self._begin_load()
            if not event.wait(wait):
                return None  # 시간 초과 — 읽기는 뒤에서 계속된다
            with self._lock:
                if self._value is not _MISSING:
                    return self._value  # type: ignore[return-value]
                if self._loading is event and self._error is not None:
                    raise self._error
            # 기다리던 읽기가 끝나기 전에 invalidate됐다 — 결과는 버려졌으니 새 세대를 다시 읽는다
        raise RuntimeError(f"{self._name}: 읽는 동안 계속 무효화돼 값을 얻지 못했습니다")

    def _fresh(self, value: T) -> float:
        return self._fresh_for(value) if self._fresh_for else self._fresh_seconds

    def _begin_load(self, announce: bool = False) -> threading.Event:
        """이번 세대의 읽기가 진행 중이면 그것을, 아니면 새로 시작한다. 잠금 안에서 부른다."""
        loading = self._loading
        if (loading is not None and not loading.is_set()
                and self._loading_generation == self._generation):
            return loading
        event = threading.Event()
        generation = self._generation
        self._loading, self._loading_generation, self._error = event, generation, None
        self._start(lambda: self._run(generation, event, announce))
        return event

    def _run(self, generation: int, event: threading.Event, announce: bool = False) -> None:
        started = time.monotonic()
        try:
            value = self._load()
        except Exception as e:  # 다음 요청이 다시 읽는다 — 값이 있으면 그것을 계속 준다
            logger.warning(f"{self._name} 읽기 실패: {type(e).__name__}: {mask_secrets(e)}")
            with self._lock:
                if generation == self._generation:
                    self._error = e
        else:
            with self._lock:
                kept = generation == self._generation
                if kept:
                    self._value, self._loaded_at = value, self._clock()
            if announce and kept:  # invalidate로 버려진 결과는 '완료'로 남기지 않는다
                size = f"{len(value)}건, " if hasattr(value, "__len__") else ""
                logger.info(f"{self._name} 미리 읽기 완료: {size}"
                            f"{time.monotonic() - started:.1f}초")
        finally:
            event.set()
