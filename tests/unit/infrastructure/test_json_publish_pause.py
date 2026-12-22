import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from src.infrastructure.persistence.json_publish_pause import JsonPublishPause


@pytest.fixture
def paused(tmp_path):
    path = tmp_path / "pause.json"
    pause = JsonPublishPause(path)
    pause.pause("장애")
    state = json.loads(path.read_text())
    state["paused_at"] = "2024-01-01T11:00:00+09:00"
    path.write_text(json.dumps(state))
    return pause


def test_일자_저장_불가면_발송하지_않는다(paused, monkeypatch):
    sent = []

    def denied(*args, **kwargs):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", denied)
        with pytest.raises(PermissionError):
            paused.remind(lambda: sent.append(1) or True)
    paused.remind(lambda: sent.append(1) or True)
    assert sent == [1]


def test_명시적_전송_실패만_재시도(paused):
    sent = []
    for success in (False, True, True):
        paused.remind(lambda ok=success: sent.append(1) or ok)
    assert sent == [1, 1]


def test_재개는_진행중인_알림과_직렬화된다(paused):
    sending, done, attempted = Event(), Event(), Event()

    def send():
        sending.set()
        assert done.wait(3)
        return True

    def resume():
        attempted.set()
        JsonPublishPause(paused.path).resume()

    with ThreadPoolExecutor(2) as pool:
        reminder = pool.submit(paused.remind, send)
        assert sending.wait(2)
        resumed = pool.submit(resume)
        assert attempted.wait(2)
        try:
            assert not resumed.done() and paused.reason()
        finally:
            done.set()
        reminder.result()
        resumed.result()
    assert paused.reason() is None
    paused.remind(lambda: pytest.fail("재개 후 발송"))


def test_전송_결과_불명은_같은_날_재전송하지_않는다(paused):
    def timeout():
        raise TimeoutError

    with pytest.raises(TimeoutError):
        paused.remind(timeout)
    JsonPublishPause(paused.path).remind(lambda: pytest.fail("중복 전송"))


def test_동시_알림은_한_번만_전송한다(paused):
    sent = []

    def remind():
        JsonPublishPause(paused.path).remind(lambda: sent.append(1) or True)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(remind) for _ in range(2)]
        for future in futures:
            future.result()
    assert sent == [1]


def test_발행_중_접수한_재개가_새_실패를_지우지_않는다(tmp_path):
    pause = JsonPublishPause(tmp_path / "pause.json")
    with ThreadPoolExecutor(1) as pool, pause.protect(2) as finish:
        request = pool.submit(JsonPublishPause(pause.path).resume)
        assert request.result(timeout=1) is False
        finish("새 실패")
    assert pause.reason() == "새 실패"
