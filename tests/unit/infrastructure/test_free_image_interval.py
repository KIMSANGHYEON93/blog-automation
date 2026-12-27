import fcntl
import multiprocessing
import time

import pytest

from src.infrastructure.image.free_image_interval import FreeImageInterval


def _reserve(path, now, result):

    def sleep(delay):
        with path.with_suffix(".lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with now.get_lock():
            now.value += delay

    def clock():
        seen[0] = now.value
        return seen[0]

    seen = [0]
    interval = FreeImageInterval(path, clock, sleep)
    result.put((interval.acquire(), seen[0]))


def test_프로세스가_달라도_간격을_공유하고_대기_중_잠금이_없다(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    path = tmp_path / "last"
    result = ctx.Queue()
    clock = ctx.Value("d", 100)
    workers = [ctx.Process(target=_reserve, args=(path, clock, result)) for _ in range(3)]
    for p in workers:
        p.start()
        p.join(10)
        assert p.exitcode == 0
    assert sorted(result.get(timeout=1) for _ in workers) == [(True, t) for t in (100, 150, 200)]


@pytest.mark.parametrize("content", ["invalid", "nan", "inf", "999999999999", ""])
def test_손상과_시계_역행은_한_간격만_기다린다(tmp_path, content):
    path = tmp_path / "last"
    path.write_text(content)
    now = [100.0]
    interval = FreeImageInterval(path, lambda: now[0], lambda t: now.__setitem__(0, now[0] + t))
    assert interval.acquire()
    assert now[0] == 150


def test_정지된_시계는_무한대기_없이_차단(tmp_path):
    interval = FreeImageInterval(tmp_path / "last", lambda: 10.0, lambda t: None)
    assert interval.acquire()
    assert not interval.acquire()


def _compete(path, clock, barrier, results):
    def advance(delay):
        if delay < 1:  # 잠금 경합 시 다른 프로세스에 실행 기회를 준다.
            time.sleep(delay)
            return
        with clock.get_lock():
            clock.value += delay

    def read():
        seen[0] = clock.value
        return seen[0]

    seen = [0]
    barrier.wait(timeout=10)
    assert FreeImageInterval(path, read, advance).acquire()
    results.put(seen[0])


def test_동시에_시작해도_같은_차례를_받지_않는다(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    results, clock, barrier = ctx.Queue(), ctx.Value("d", 100), ctx.Barrier(3)
    args = (tmp_path / "last", clock, barrier, results)
    workers = [ctx.Process(target=_compete, args=args) for _ in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(15)
        assert worker.exitcode == 0
    times = sorted(results.get(timeout=1) for _ in workers)
    assert all(b - a >= 50 for a, b in zip(times, times[1:]))


def test_잠금_보유자가_멈추면_요청을_포기한다(tmp_path):
    path = tmp_path / "last"
    waits = []
    with path.with_suffix(".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert not FreeImageInterval(path, sleep=waits.append).acquire()
    assert 0 < sum(waits) < 1
    assert not path.exists()
