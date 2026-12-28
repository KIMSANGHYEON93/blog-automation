"""사람이 올린 네이버 사진 — 저장 전 재인코딩과 대표 썸네일."""
import io

import pytest
from PIL import Image

from src.infrastructure.browser.naver.images import normalize_upload, save_photo


def test_직접_올린_사진은_회전을_반영하고_EXIF를_빼서_저장한다(tmp_path):
    # 폰 사진은 EXIF에 위치(GPS)가 있을 수 있고, 회전 정보를 버리면 옆으로 누운 채 올라간다
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: 시계 방향 90도
    Image.new("RGB", (40, 20), (10, 20, 30)).save(buf, "JPEG", exif=exif)
    name = save_photo(buf.getvalue(), tmp_path)
    saved = (tmp_path / name).read_bytes()
    assert b"Exif" not in saved[:40]
    assert Image.open(io.BytesIO(saved)).size == (20, 40)


def test_이미지가_아니면_저장하지_않는다(tmp_path):
    assert save_photo(b"not an image", tmp_path) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("fmt", ["TIFF", "GIF", "BMP", "PDF"])
def test_JPEG_PNG가_아닌_형식은_디코더를_거치지_않고_거부(tmp_path, fmt):
    # 업로드는 외부 입력 — Pillow 취약점 대부분이 TIFF·PSD·EPS·PDF 등 다른 형식 파서에 있다
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, fmt)
    assert save_photo(buf.getvalue(), tmp_path) is None
    assert normalize_upload(buf.getvalue()) is None


def test_PNG_스크린샷은_저장한다(tmp_path):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "PNG")
    assert save_photo(buf.getvalue(), tmp_path)


def _jpeg_with_exif() -> bytes:
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "camera"
    Image.new("RGB", (32, 18), (240, 200, 180)).save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def _fits(limit):
    return lambda line: len(line) <= limit


def test_제목은_너비에_맞춰_줄바꿈한다():
    from src.infrastructure.browser.naver.images import wrap_title

    assert wrap_title("감마 AI PPT 만들기 초보자도 10분 만에 끝내는 가이드", _fits(14)) == [
        "감마 AI PPT 만들기", "초보자도 10분 만에", "끝내는 가이드",
    ]


def test_콜론_뒤에서_먼저_줄을_바꾼다():
    from src.infrastructure.browser.naver.images import wrap_title

    assert wrap_title("노션 AI 사용법: 업무 효율 높이는 가이드", _fits(30)) == [
        "노션 AI 사용법:", "업무 효율 높이는 가이드",
    ]


def test_세_줄을_넘으면_None():
    from src.infrastructure.browser.naver.images import wrap_title

    assert wrap_title("가나 다라 마바 사아 자차 카타", _fits(4)) is None  # 한 단어씩 6줄


def test_썸네일은_같은_크기의_JPEG이고_배경과_다르다():
    from src.infrastructure.browser.naver.images import title_thumbnail

    background = _jpeg_with_exif()
    out = title_thumbnail("MCP란 무엇일까요? AI 연동 표준 쉬운 정리", background, keyword="MCP란")
    image = Image.open(io.BytesIO(out))
    assert image.format == "JPEG" and image.size == (32, 18)
    assert out != normalize_upload(background)


def test_글꼴이_없으면_배경을_그대로_쓴다(tmp_path):
    from src.infrastructure.browser.naver.images import title_thumbnail

    background = normalize_upload(_jpeg_with_exif())
    assert title_thumbnail("제목", background, font_path=str(tmp_path / "없음.ttc")) == background
