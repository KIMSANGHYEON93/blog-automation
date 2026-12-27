"""Pollinations — 인증 경로 402 이후 키 없는 대체 경로로 한 번 재요청한다."""
from __future__ import annotations

import pytest
import requests

from src.infrastructure.image import pollinations_adapter as pa


@pytest.fixture(autouse=True)
def _isolated_interval(monkeypatch, tmp_path):
    monkeypatch.setattr(pa, "FREE_INTERVAL", pa.FreeImageInterval(tmp_path / "interval"))


class _Resp:
    def __init__(self, status: int, body: bytes = b"", ctype: str = "image/jpeg"):
        self.status_code, self.content = status, body
        self.headers = {"content-type": ctype}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


def _fake_get(responses: dict[str, _Resp], calls: list[str]):
    def get(url, headers=None, timeout=None):
        calls.append(url)
        host = "gen" if url.startswith(pa._BASE_URL) else "free"
        return responses[host]
    return get


def test_결제_필요면_무료_주소로_다시_받는다(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(pa.requests, "get", _fake_get(
        {"gen": _Resp(402), "free": _Resp(200, b"x" * 2048)}, calls))
    data, url = pa.fetch_image("blue sky", api_key="k", seed=1)
    assert data == b"x" * 2048
    assert url.startswith(pa._FREE_URL) and "nologo=true" in url
    assert len(calls) == 2


def test_키가_없으면_바로_무료_주소(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(pa.requests, "get", _fake_get(
        {"gen": _Resp(401), "free": _Resp(200, b"y" * 2048)}, calls))
    data, _ = pa.fetch_image("blue sky", api_key="", seed=1)
    assert data and len(calls) == 1 and calls[0].startswith(pa._FREE_URL)


def test_서버_오류는_무료로_넘기지_않고_실패(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(pa.requests, "get", _fake_get(
        {"gen": _Resp(500), "free": _Resp(200, b"z" * 2048)}, calls))
    try:
        pa.fetch_image("blue sky", api_key="k", seed=1)
        raise AssertionError("실패해야 한다")
    except RuntimeError:
        pass
    assert len(calls) == 1


def test_두_경로_402는_프롬프트_없이_구분한다(monkeypatch, caplog):
    import traceback

    calls = []

    def get(url, headers, timeout):
        calls.append((url.split("/")[2], bool(headers.get("Authorization"))))
        response = requests.Response()
        response.status_code = 402
        response.url = url
        return response

    monkeypatch.setattr(pa.requests, "get", get)
    prompt, token = "private-scene", "fake-token"
    with pytest.raises(pa.ImageFetchError) as error:
        pa.fetch_image(prompt, api_key=token)
    assert calls == [("gen.pollinations.ai", True), ("image.pollinations.ai", False)]
    assert error.value.code == "요청 간격"
    text = caplog.text + "".join(traceback.format_exception(error.type, error.value, error.tb))
    assert "private-scene" not in text and "fake-token" not in text
    assert "인증 경로" in caplog.text and "대체 경로" in str(error.value)


@pytest.mark.parametrize(("exc", "code"), [
    (requests.Timeout, "시간 초과"), (requests.ConnectionError, "연결 실패"),
])
def test_전송_오류에도_요청_주소를_남기지_않는다(monkeypatch, exc, code):
    def fail(url, **kwargs):
        raise exc(url)

    monkeypatch.setattr(pa.requests, "get", fail)
    with pytest.raises(pa.ImageFetchError) as error:
        pa.fetch_image("private-scene", api_key="test-key")
    assert error.value.code == code
    assert "인증 경로" in str(error.value) and "private-scene" not in str(error.value)


def test_비이미지_헤더_원문은_예외에_없다(monkeypatch):
    response = _Resp(200, b"x" * 2048, "text/plain; marker-header")
    monkeypatch.setattr(pa.requests, "get", lambda *args, **kwargs: response)
    with pytest.raises(pa.ImageFetchError) as error:
        pa.fetch_image("marker-prompt", api_key="marker-key")
    assert error.value.code == "이미지 아님"
    assert "marker-" not in str(error.value)


@pytest.mark.parametrize("status", [200, 402, 503])
def test_무료_402만_한번_더_대기하고_실패도_간격을_쓴다(monkeypatch, tmp_path, status):
    now = [100.0]
    calls = []
    responses = iter([402, 402, status, 200])

    def get(url, headers, timeout):
        calls.append((bool(headers), now[0]))
        return _Resp(next(responses), b"x" * 2048)

    monkeypatch.setattr(pa.requests, "get", get)
    interval = pa.FreeImageInterval(tmp_path / "last", lambda: now[0],
                                    lambda t: now.__setitem__(0, now[0] + t))
    monkeypatch.setattr(pa, "FREE_INTERVAL", interval)
    if status == 200:
        assert pa.fetch_image("a", "key", retry_free=True)[0]
    else:
        with pytest.raises(pa.ImageFetchError) as exc:
            pa.fetch_image("a", "key", retry_free=True)
        assert exc.value.code == ("요청 간격" if status == 402 else "503")
    pa.PollinationsAdapter().generate(pa.ImagePrompt("b"))
    assert calls == [(True, 100), (False, 100), (False, 150), (False, 200)]
