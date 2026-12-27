import io
import logging
import os
from contextlib import closing
from unittest.mock import MagicMock, patch

import pytest

from src.infrastructure.image import pollinations_adapter as pa


@pytest.fixture(autouse=True)
def _isolated_interval(monkeypatch, tmp_path):
    monkeypatch.setattr(pa, "FREE_INTERVAL", pa.FreeImageInterval(tmp_path / "interval"))


@pytest.mark.parametrize("status", [200, 402])
def test_헤더_경고에서_사진_요청만_가린다(status, tmp_path, capsys, caplog):
    def connect(self):
        self.sock = MagicMock()
        self.is_verified = True
        self.sock.makefile.return_value = io.BytesIO(
            f"HTTP/1.1 {status} Test\r\nContent-Type: image/jpeg\r\n".encode()
            + b"Content-Length: 50000\r\nBAD_HEADER_SENT\r\n\r\n" + b"a" * 50000
        )

    import sys
    path = tmp_path / "output.log"
    root = logging.getLogger()
    network = logging.getLogger("urllib3.connection")
    # SeleniumBase가 상위 urllib3 로거의 수준을 ERROR로 바꾸어도 두 버전의 경고를 검사한다.
    caplog.set_level(logging.WARNING, logger=network.name)
    caplog.set_level(logging.WARNING, logger="urllib3.connectionpool")
    with closing(logging.FileHandler(path)) as file:
        stream = logging.StreamHandler(sys.stdout)
        root.addHandler(file)
        root.addHandler(stream)
        try:
            with patch("urllib3.connection.HTTPSConnection.connect", connect), \
                    patch("socket.socket.connect", side_effect=AssertionError), \
                    patch.dict(os.environ, {}, clear=True):
                if status == 200:
                    assert len(pa.fetch_image("PROMPT_SENT", "KEY_SENT")[0]) == 50000
                else:
                    with pytest.raises(pa.ImageFetchError) as error:
                        pa.fetch_image("PROMPT_SENT", "KEY_SENT")
                    assert error.value.code == "요청 간격"
            network.warning("다른 경고 유지")
            network.warning("Failed to parse headers (url=%s): %s", "다른 요청", "유지")
        finally:
            root.removeHandler(file)
            root.removeHandler(stream)
    for output in (path.read_text(), capsys.readouterr().out):
        assert "다른 경고 유지" in output and "다른 요청" in output
        for marker in ("PROMPT_SENT", "KEY_SENT", "BAD_HEADER_SENT", "Traceback", "https://"):
            assert marker not in output
        assert "인증 경로 응답 헤더 파싱 경고" in output
        if status == 402:
            assert "대체 경로 응답 헤더 파싱 경고" in output
