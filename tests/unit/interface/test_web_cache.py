"""RefreshingCache — 느린 읽기(시트·검색광고 API)를 잠깐 들고 있다가 뒤에서 새로 읽는다."""
from __future__ import annotations

import threading

import pytest

from src.interface.web.cache import RefreshingCache


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Loader:
    """부를 때마다 1, 2, 3…을 돌려준다. fail=True면 예외."""

    def __init__(self):
        self.calls = 0
        self.fail = False

    def __call__(self) -> int:
        self.calls += 1
        if self.fail:
            raise RuntimeError("시트 읽기 실패 key=AIzaFAKE_secret_value")
        return self.calls


class Deferred:
    """백그라운드 실행을 붙잡아 두었다가 run()에서 돌린다."""

    def __init__(self):
        self.pending: list = []

    def __call__(self, fn) -> None:
        self.pending.append(fn)

    def run(self) -> None:
        pending, self.pending = self.pending, []
        for fn in pending:
            fn()


def _cache(loader, start=None, clock=None, **kw):
    kw.setdefault("fresh_seconds", 30)
    kw.setdefault("max_stale_seconds", 600)
    return RefreshingCache(loader, clock=clock or Clock(), start=start or (lambda fn: fn()), **kw)


def test_처음에는_읽고_신선한_동안은_다시_읽지_않는다():
    loader, clock = Loader(), Clock()
    cache = _cache(loader, clock=clock)
    assert cache.get() == 1
    clock.now += 29
    assert cache.get() == 1
    assert loader.calls == 1


def test_조금_오래되면_이전_값을_바로_주고_뒤에서_새로_읽는다():
    loader, clock, bg = Loader(), Clock(), Deferred()
    cache = _cache(loader, clock=clock, start=bg)
    cache.warm()
    bg.run()
    clock.now += 31
    assert cache.get() == 1  # 기다리지 않는다
    assert len(bg.pending) == 1
    assert cache.get() == 1 and len(bg.pending) == 1  # 이미 읽는 중이면 또 시작하지 않는다
    bg.run()
    assert cache.get() == 2


def test_너무_오래되면_새로_읽을_때까지_기다린다():
    loader, clock = Loader(), Clock()
    cache = _cache(loader, clock=clock)
    cache.get()
    clock.now += 601
    assert cache.get() == 2


def test_wait를_넘기면_None을_주고_읽기는_계속된다():
    gate = threading.Event()

    def slow() -> int:
        gate.wait(2)
        return 7

    cache = RefreshingCache(slow, fresh_seconds=30, max_stale_seconds=600)
    assert cache.get(wait=0.01) is None
    gate.set()
    assert cache.get(wait=2) == 7


def test_invalidate하면_값을_버리고_바로_새로_읽기_시작한다():
    loader, bg = Loader(), Deferred()
    cache = _cache(loader, start=bg)
    cache.warm()
    bg.run()
    cache.invalidate()
    assert len(bg.pending) == 1  # 다음 화면이 오기 전에 읽기 시작
    bg.run()
    assert cache.get() == 2


def test_invalidate_전에_시작한_읽기_결과는_버린다():
    loader, bg = Loader(), Deferred()
    cache = _cache(loader, start=bg)
    cache.warm()  # 쓰기 전 시트를 읽는 중
    old = bg.pending.pop()
    cache.invalidate()
    old()  # 늦게 끝난 옛 읽기 — 저장하지 않는다
    assert cache.get(wait=0) is None
    bg.run()
    assert cache.get() == 2


def test_값이_없을_때_읽기가_실패하면_예외를_올리고_다음_요청에서_다시_읽는다(caplog):
    loader = Loader()
    loader.fail = True
    cache = _cache(loader)
    with pytest.raises(RuntimeError):
        cache.get()
    loader.fail = False
    assert cache.get() == 2
    assert "AIzaFAKE_secret_value" not in caplog.text  # 로그에 키를 남기지 않는다
    assert "RuntimeError" in caplog.text


def test_새로_읽기가_실패해도_이전_값을_계속_준다():
    loader, clock = Loader(), Clock()
    cache = _cache(loader, clock=clock)
    cache.get()
    loader.fail = True
    clock.now += 31
    assert cache.get() == 1


def test_빈_결과는_짧게만_들고_있는다():
    calls = []

    def load() -> list[str]:
        calls.append(1)
        return [] if len(calls) == 1 else ["RAG란"]

    clock = Clock()
    cache = RefreshingCache(load, fresh_seconds=1800, max_stale_seconds=86400,
                            fresh_for=lambda v: 1800 if v else 60,
                            clock=clock, start=lambda fn: fn())
    assert cache.get() == []
    clock.now += 61
    cache.get()  # 이전 값([])을 주며 뒤에서 새로 읽는다(여기선 즉시)
    assert cache.get() == ["RAG란"]


def test_update로_들고_있는_값을_고친다():
    cache = RefreshingCache(lambda: ["a", "b"], fresh_seconds=30, max_stale_seconds=600,
                            start=lambda fn: fn())
    cache.update(lambda v: [x for x in v if x != "a"])  # 값이 없으면 아무것도 안 한다
    assert cache.get() == ["a", "b"]
    cache.update(lambda v: [x for x in v if x != "a"])
    assert cache.get() == ["b"]


def test_읽는_사이_invalidate되면_None_대신_새로_읽은_값을_준다():
    loader = Loader()
    pending: list = []
    cache = _cache(loader, start=pending.append)
    cache.warm()  # 읽기 A 진행 중
    got: list = []
    getter = threading.Thread(target=lambda: got.append(cache.get()))
    getter.start()
    threading.Event().wait(0.05)  # getter가 A를 기다리는 중
    cache.invalidate()  # 읽기 B 시작
    pending.pop(0)()  # 늦게 끝난 A — 버려진다
    threading.Event().wait(0.05)
    pending.pop(0)()  # B
    getter.join(2)
    assert got == [2]  # A(1)는 버리고 B(2)


def test_계속_무효화되면_None이_아니라_오류를_올린다():
    holder: list = []

    def invalidated_while_loading(fn):
        holder[0].invalidate_generation_only()  # 읽기가 끝나기 직전마다 다른 요청이 시트를 고쳤다
        fn()

    class Racing(RefreshingCache):
        def invalidate_generation_only(self):
            with self._lock:
                self._generation += 1

    cache = Racing(lambda: 1, fresh_seconds=30, max_stale_seconds=600,
                   start=invalidated_while_loading)
    holder.append(cache)
    with pytest.raises(RuntimeError, match="무효화"):
        cache.get()


def test_warm이_성공하면_INFO_한_줄을_남긴다(caplog):
    caplog.set_level("INFO", logger="src.interface.web.cache")
    cache = RefreshingCache(lambda: [1, 2, 3], fresh_seconds=30, max_stale_seconds=600,
                            start=lambda fn: fn(), name="tistory 목록")
    cache.warm()
    infos = [r for r in caplog.records if r.levelname == "INFO"]
    assert len(infos) == 1
    assert "tistory 목록" in infos[0].getMessage() and "3건" in infos[0].getMessage()
    cache.invalidate()  # 미리 읽기가 아닌 읽기는 남기지 않는다(30초마다 쌓이지 않게)
    cache.get()
    assert len([r for r in caplog.records if r.levelname == "INFO"]) == 1


def test_warm이_실패하면_INFO는_없고_마스킹된_경고만(caplog):
    caplog.set_level("INFO", logger="src.interface.web.cache")
    loader = Loader()
    loader.fail = True
    _cache(loader).warm()
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "AIzaFAKE_secret_value" not in caplog.text
