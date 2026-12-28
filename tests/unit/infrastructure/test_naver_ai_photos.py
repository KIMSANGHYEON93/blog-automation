"""네이버 카드 이미지(#20, #43) — 준비·발행·미리보기가 같은 카드, 올린 사진 우선, 실패 코드."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re

import pytest
import requests
from PIL import Image

from src.domain.value_objects.content_card import ContentCard
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap
from src.infrastructure.browser.naver import ai_photos
from src.infrastructure.browser.naver.adapter import NaverBrowserAdapter
from src.infrastructure.browser.naver.ai_photos import NaverAiPhotos
from src.infrastructure.browser.naver.photo_cache import DEFAULT_SLOT_PHOTO_DIR, PhotoCache
from src.infrastructure.browser.naver.preview import build_preview_html
from src.infrastructure.image import pollinations_adapter as pa
from src.infrastructure.image.pollinations_adapter import ImageFetchError
from src.infrastructure.persistence.json_photo_checks import JsonPhotoCheckStore
from tests.unit.infrastructure.test_naver_adapter import _post, calls  # noqa: F401 — 픽스처

BODY = "도입\n\n## 설치 방법\n\n- 하나\n- 둘\n\n" \
       "## 요금\n\n<!-- 사진: a laptop on a desk -->\n본문 2"


@pytest.fixture(autouse=True)
def _isolated_interval(monkeypatch, tmp_path):
    monkeypatch.setattr(pa, "FREE_INTERVAL", pa.FreeImageInterval(tmp_path / "interval"))


def _jpeg(color: str = "red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 36), color).save(out, "JPEG")
    return out.getvalue()


def _photos(tmp_path, failures=None) -> NaverAiPhotos:
    return NaverAiPhotos(PhotoCache(tmp_path / "slots"), "브랜드", failures)


def _same_color(data: bytes, color: tuple[int, int, int]) -> bool:
    pixel = Image.open(io.BytesIO(data)).convert("RGB").getpixel((2, 2))
    return all(abs(a - b) <= 6 for a, b in zip(pixel, color))


class TestSameCard:
    """준비·발행기·미리보기가 같은 카드를 쓴다."""

    def test_발행기와_미리보기가_붙이는_파일이_같다(self, calls, tmp_path):  # noqa: F811
        photos = _photos(tmp_path)
        slots = photos.plan("키워드", "제목", BODY, True)
        assert [s.heading for s in slots] == ["", "설치 방법", "요금"]
        assert all(photos.prepare(slot) == "" for slot in slots)

        NaverBrowserAdapter("myblog", draft_only=False, image_fn=photos.image).publish(_post(BODY))
        pasted = [c[1] for c in calls if c[0] == "image"]
        assert len(pasted) == 2  # 대표 + 설치 방법. 줄글인 '요금'은 비운다

        html = build_preview_html("키워드", BODY, title="제목", image_fn=photos.image)
        shown = [base64.b64decode(x) for x in re.findall(r"data:image/jpeg;base64,([^\"]+)", html)]
        assert shown == pasted
        assert "요금 · 카드 없음(목록이나 소제목이 없음)" in html

    def test_카드_키가_본문에_들어가지_않는다(self, calls, tmp_path):  # noqa: F811
        photos = _photos(tmp_path)
        NaverBrowserAdapter("myblog", draft_only=False, image_fn=photos.image).publish(_post(BODY))
        pasted = "".join(c[1] for c in calls if c[0] == "body")
        html = build_preview_html("키워드", BODY, title="제목")
        assert pasted
        for slot in photos.plan("키워드", "제목", BODY, True):
            assert slot.prompt not in pasted and slot.prompt not in html
        assert '"kind"' not in pasted and "a laptop on a desk" not in pasted + html

    def test_템빨_글은_자리가_없다(self, tmp_path):
        assert _photos(tmp_path).plan("키워드", "제목", BODY, False) == []

    def test_외부_요청을_하지_않는다(self, tmp_path, monkeypatch):
        import socket

        def blocked(*args, **kwargs):
            raise AssertionError("네이버 카드는 외부 요청을 하지 않는다")

        monkeypatch.setattr(pa.requests, "get", blocked)
        monkeypatch.setattr(socket.socket, "connect", blocked)
        photos = _photos(tmp_path)
        for slot in photos.plan("키워드", "제목", BODY, True):
            photos.prepare(slot)
            photos.image(slot.prompt)

    def test_이모지는_빼고_그_밖에_없는_글자가_있으면_비운다(self, tmp_path):
        body = "도입\n\n## 준비\n\n- 계정 😀\n- 연결\n\n## 정리\n\n- \U0001215f\n- 끝"
        slots = _photos(tmp_path).plan("키워드", "제목 🎉", body, True)
        assert ContentCard.from_key(slots[0].prompt).title == "제목"
        assert ContentCard.from_key(slots[1].prompt).items[0].name == "계정"
        assert slots[2].empty_reason == "글꼴에 없는 글자가 있음"


class TestUploadsFirst:
    def _slots(self, photos):
        return photos.plan("키워드", "제목", BODY, True)

    def test_올린_사진이_카드보다_우선한다(self, tmp_path):
        photos = _photos(tmp_path)
        _, setup, _ = self._slots(photos)
        assert photos.accept_upload(setup.prompt, _jpeg("blue"))
        assert _same_color(photos.image(setup.prompt), (0, 0, 255))

    def test_본문을_고쳐도_올린_사진은_그_소제목에_남는다(self, tmp_path):
        photos = _photos(tmp_path)
        photos.accept_upload(self._slots(photos)[1].prompt, _jpeg("blue"))
        edited = photos.plan("키워드", "새 제목", BODY.replace("- 둘", "- 셋"), True)[1]
        assert _same_color(photos.image(edited.prompt), (0, 0, 255))

    def test_대표_자리에_올리면_제목을_얹는다(self, tmp_path):
        photos = _photos(tmp_path)
        cover = self._slots(photos)[0]
        photos.accept_upload(cover.prompt, _jpeg("blue"))
        image = photos.image(cover.prompt)
        assert _same_color(image, (0x14, 0x21, 0x3D))  # 왼쪽은 제목을 얹는 남색 판
        assert Image.open(io.BytesIO(image)).size == (64, 36)

    def test_카드가_없는_자리도_올린_사진이_있으면_비우지_않는다(self, tmp_path):
        photos = _photos(tmp_path)
        empty = self._slots(photos)[2]
        assert empty.empty_reason and photos.image(empty.prompt) is None
        photos.accept_upload(empty.prompt, _jpeg("blue"))
        assert self._slots(photos)[2].empty_reason == ""
        assert photos.image(empty.prompt)

    def test_이미지가_아니면_보관하지_않는다(self, tmp_path):
        photos = _photos(tmp_path)
        cover = self._slots(photos)[0]
        assert not photos.accept_upload(cover.prompt, b"not an image")
        assert not list(tmp_path.rglob("*.jpg"))

    def test_예전_보관_폴더의_Pollinations_사진은_쓰지_않는다(self, tmp_path):
        """예전 파일은 프롬프트 해시 이름이라, 새 폴더에 그대로 옮겨도 찾지 않는다."""
        photos = _photos(tmp_path)
        slots = self._slots(photos)
        before = [photos.image(s.prompt) for s in slots]
        old = hashlib.sha256(b"wide illustration, topic: x").hexdigest()[:24] + ".jpg"
        for folder in ("ai", "slots"):
            (tmp_path / folder).mkdir()
            (tmp_path / folder / old).write_bytes(_jpeg("red"))
        assert [photos.image(s.prompt) for s in slots] == before
        assert DEFAULT_SLOT_PHOTO_DIR != "uploads/naver/ai"


class TestFailure:
    def _broken(self, monkeypatch, error):
        def broken(*args):
            raise error
        monkeypatch.setattr(ai_photos, "render_card", broken)

    def test_그리지_못하면_안전한_코드만_남긴다(self, tmp_path, monkeypatch, caplog):
        self._broken(monkeypatch, ValueError("marker-secret"))
        failures: list[tuple[str, str]] = []
        photos = _photos(tmp_path, failures)
        cover, _, empty = photos.plan("키워드", "제목", BODY, True)
        assert photos.prepare(cover) == ai_photos.CARD_ERROR
        assert photos.image(cover.prompt) is None
        assert failures == [(cover.prompt, ai_photos.CARD_ERROR)]
        assert "marker-secret" not in caplog.text
        assert photos.prepare(empty) == "" and photos.image(empty.prompt) is None
        assert len(failures) == 1  # 비우는 자리는 실패가 아니다

    def test_글꼴을_읽지_못하면_준비는_코드_발행은_중단(self, tmp_path, monkeypatch, calls):  # noqa: F811
        self._broken(monkeypatch, OSError("no font"))
        photos = _photos(tmp_path)
        cover = photos.plan("키워드", "제목", BODY, True)[0]
        assert photos.prepare(cover) == ai_photos.CARD_ERROR
        result = NaverBrowserAdapter(
            "myblog", draft_only=False, image_fn=photos.image).publish(_post(BODY))
        assert not result.success and not any(c[0] == "publish" for c in calls)


class TestPhotoCache:
    def test_저장하고_다시_읽는다(self, tmp_path):
        cache = PhotoCache(tmp_path / "slots")
        assert cache.load("p") is None
        cache.store("p", b"jpeg")
        assert cache.load("p") == b"jpeg"

    def test_파일_이름은_해시라_경로를_벗어나지_않는다(self, tmp_path):
        path = PhotoCache(tmp_path).path("../../etc/passwd")
        assert path.parent == tmp_path and path.suffix == ".jpg"


class TestFetchErrorCodes:
    class _Resp:
        def __init__(self, status, body=b"", ctype="image/jpeg"):
            self.status_code, self.content = status, body
            self.headers = {"content-type": ctype}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(f"{self.status_code}", response=self)

    def _code(self, monkeypatch, get) -> str:
        monkeypatch.setattr(pa.requests, "get", get)
        with pytest.raises(ImageFetchError) as e:
            pa.fetch_image("p", api_key="k", seed=1)
        assert isinstance(e.value, RuntimeError)  # 기존 호출부(except RuntimeError) 호환
        return e.value.code

    def test_무료_주소도_402면_요청_간격(self, monkeypatch):
        assert self._code(monkeypatch, lambda *a, **k: self._Resp(402)) == "요청 간격"

    def test_시간_초과(self, monkeypatch):
        def get(*a, **k):
            raise requests.Timeout("slow")
        assert self._code(monkeypatch, get) == "시간 초과"

    def test_연결_실패(self, monkeypatch):
        def get(*a, **k):
            raise requests.ConnectionError("dns")
        assert self._code(monkeypatch, get) == "연결 실패"

    def test_이미지가_아닌_응답(self, monkeypatch):
        resp = self._Resp(200, b"x" * 4096, "text/html")
        assert self._code(monkeypatch, lambda *a, **k: resp) == "이미지 아님"


class TestJsonStore:
    def test_저장하고_읽는다(self, tmp_path):
        store = JsonPhotoCheckStore(tmp_path / "checks.json")
        check = PhotoCheck("abc", (PhotoGap("설치", "prompt 1", "402"),),
                           "2026-12-12T11:00:00", "사진 없이 진행")
        store.save(19, check)
        assert JsonPhotoCheckStore(tmp_path / "checks.json").get(19) == check
        assert store.get(20) is None

    def test_시도_횟수를_저장하고_예전_기록은_1회로_읽는다(self, tmp_path):
        """재리뷰 N4."""
        store = JsonPhotoCheckStore(tmp_path / "checks.json")
        store.save(19, PhotoCheck("abc", (PhotoGap("h", "p", "503"),), "t", "", 2))
        assert JsonPhotoCheckStore(tmp_path / "checks.json").get(19).attempts == 2
        old = tmp_path / "old.json"
        old.write_text('{"version": 1, "rows": {"5": {"plan": "x", "gaps": []}}}', encoding="utf-8")
        assert JsonPhotoCheckStore(old).get(5).attempts == 1

    def test_파일이_없으면_None(self, tmp_path):
        assert JsonPhotoCheckStore(tmp_path / "none.json").get(1) is None

    def test_깨진_파일은_None이고_새로_저장할_수_있다(self, tmp_path):
        path = tmp_path / "checks.json"
        path.write_text("{broken", encoding="utf-8")
        store = JsonPhotoCheckStore(path)
        assert store.get(1) is None
        store.save(1, PhotoCheck("p"))
        assert store.get(1) == PhotoCheck("p")

    def test_한글을_그대로_저장한다(self, tmp_path):
        path = tmp_path / "checks.json"
        JsonPhotoCheckStore(path).save(3, PhotoCheck("p", (PhotoGap("요금", "q", "연결 실패"),)))
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["rows"]["3"]["gaps"][0]["heading"] == "요금"


_WRITER = """
import sys
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap
from src.infrastructure.persistence.json_photo_checks import JsonPhotoCheckStore
store = JsonPhotoCheckStore(sys.argv[1])
first = int(sys.argv[2])
for row in range(first, first + 15):
    store.save(row, PhotoCheck("p", (PhotoGap("h", "q", "402"),), "", "사진 없이 진행"))
"""


class TestConcurrentWrites:
    """qa ①②: 허브와 11:00 launchd가 같은 파일을 함께 써도 기록이 사라지지 않는다."""

    def test_여러_프로세스가_동시에_써도_모든_행이_남는다(self, tmp_path):
        import subprocess
        import sys
        from pathlib import Path

        path = tmp_path / "checks.json"
        root = Path(__file__).resolve().parents[3]
        procs = [
            subprocess.Popen([sys.executable, "-c", _WRITER, str(path), str(first)], cwd=root)
            for first in (0, 100, 200, 300)
        ]
        assert all(p.wait(timeout=60) == 0 for p in procs)

        store = JsonPhotoCheckStore(path)
        for first in (0, 100, 200, 300):
            for row in range(first, first + 15):
                assert store.get(row) is not None, row
        assert store.get(5).resolved == "사진 없이 진행"
        assert not list(tmp_path.glob("*.tmp"))  # 임시 파일이 남지 않는다

    def test_점검_기록_임시_파일_이름이_고정이_아니다(self, tmp_path):
        path = tmp_path / "checks.json"
        path.with_suffix(".tmp").mkdir()  # 예전 고정 이름을 다른 쪽이 쥐고 있는 상황
        JsonPhotoCheckStore(path).save(1, PhotoCheck("p"))
        assert JsonPhotoCheckStore(path).get(1) == PhotoCheck("p")

    def test_사진_보관_임시_파일_이름이_고정이_아니다(self, tmp_path):
        cache = PhotoCache(tmp_path)
        cache.path("p").with_suffix(".tmp").mkdir()
        cache.store("p", b"jpeg")
        assert cache.load("p") == b"jpeg"
        assert [f.name for f in tmp_path.iterdir() if f.suffix != ".tmp"] == [cache.path("p").name]
