"""네이버 AI 사진 미리 만들기(#20) — 자리 계획·저장·실패 코드, 그리고 본문에 프롬프트가 없음."""
from __future__ import annotations

import io
import json

import pytest
import requests
from PIL import Image

from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap, PhotoSlot
from src.infrastructure.browser.naver import images
from src.infrastructure.browser.naver.adapter import NaverBrowserAdapter
from src.infrastructure.browser.naver.ai_photos import NaverAiPhotos, plan_ai_photos
from src.infrastructure.browser.naver.photo_cache import PhotoCache
from src.infrastructure.browser.naver.preview import build_preview_html
from src.infrastructure.image import pollinations_adapter as pa
from src.infrastructure.image.pollinations_adapter import ImageFetchError
from src.infrastructure.persistence.json_photo_checks import JsonPhotoCheckStore
from tests.unit.infrastructure.test_naver_adapter import _post, calls  # noqa: F401 — 픽스처

BODY = "도입\n\n## 설치 방법\n\n본문 1\n\n## 요금\n\n<!-- 사진: a laptop on a desk -->\n본문 2"


@pytest.fixture(autouse=True)
def _isolated_interval(monkeypatch, tmp_path):
    monkeypatch.setattr(pa, "FREE_INTERVAL", pa.FreeImageInterval(tmp_path / "interval"))


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(out, "JPEG")
    return out.getvalue()


class TestPlan:
    def test_자리와_프롬프트가_발행기와_같다(self, calls):  # noqa: F811
        seen: list[str] = []

        def image_fn(prompt):
            seen.append(prompt)
            return None

        NaverBrowserAdapter("myblog", draft_only=False, image_fn=image_fn,
                            thumbnail_fn=lambda t, d, k: d).publish(_post(BODY))

        slots = plan_ai_photos("키워드", BODY, allows_ai_photos=True)
        assert [s.prompt for s in slots] == seen
        assert [s.heading for s in slots] == ["", "설치 방법", "요금"]
        assert "a laptop on a desk" in slots[2].prompt

    def test_템빨_글은_자리가_없다(self):
        assert plan_ai_photos("키워드", BODY, allows_ai_photos=False) == []


class TestPromptNeverInBody:
    """요구 5: 프롬프트는 대시보드에만 — 발행 본문과 미리보기에 들어가지 않는다."""

    def test_사진_생성이_실패해도_붙이는_본문에_프롬프트가_없다(self, calls):  # noqa: F811
        NaverBrowserAdapter("myblog", draft_only=False, image_fn=lambda p: None,
                            thumbnail_fn=lambda t, d, k: d).publish(_post(BODY))
        pasted = "".join(c[1] for c in calls if c[0] == "body")
        assert pasted  # 본문은 붙었다
        for slot in plan_ai_photos("키워드", BODY, allows_ai_photos=True):
            assert slot.prompt not in pasted
        assert "blog illustration" not in pasted

    def test_미리보기에도_프롬프트가_없다(self):
        html = build_preview_html("키워드", BODY)
        for slot in plan_ai_photos("키워드", BODY, allows_ai_photos=True):
            assert slot.prompt not in html
        assert "blog illustration" not in html


class TestPhotoCache:
    def test_저장하고_다시_읽는다(self, tmp_path):
        cache = PhotoCache(tmp_path / "ai")
        assert cache.load("p") is None
        cache.store("p", b"jpeg")
        assert cache.load("p") == b"jpeg"

    def test_파일_이름은_프롬프트_해시라_경로를_벗어나지_않는다(self, tmp_path):
        cache = PhotoCache(tmp_path)
        path = cache.path("../../etc/passwd")
        assert path.parent == tmp_path and path.suffix == ".jpg"


class TestImageFn:
    def test_저장된_사진이_있으면_받지_않는다(self, tmp_path, monkeypatch):
        cache = PhotoCache(tmp_path)
        cache.store("p", b"cached")
        monkeypatch.setattr(images, "fetch_image", _boom)
        assert images.pollinations_image_fn("", cache=cache)("p") == b"cached"

    def test_보관본이_없어도_발행은_기다리거나_요청하지_않는다(self, tmp_path, monkeypatch):
        monkeypatch.setattr(images, "fetch_image", _boom)
        monkeypatch.setattr(pa.FREE_INTERVAL, "acquire", _boom)
        failures = []
        assert images.pollinations_image_fn("k", PhotoCache(tmp_path), failures)("p") is None
        assert failures == [("p", "사진 보관본 없음")]

    def test_미리_만들기에서_이미지_아닌_응답은_거부한다(self, monkeypatch):
        monkeypatch.setattr(images, "fetch_image", lambda *a, **kw: (b"not image", "u"))
        with pytest.raises(ImageFetchError) as error:
            images.pollinations_fetch("")("p")
        assert error.value.code == "이미지 아님"


def _boom(*args, **kwargs):
    raise AssertionError("받으면 안 된다")


class TestNaverAiPhotos:
    def test_있으면_성공_없으면_받아서_저장_실패면_코드(self, tmp_path):
        cache = PhotoCache(tmp_path)
        cache.store("cached", b"x")
        fetched: list[str] = []

        def fetch(prompt):
            fetched.append(prompt)
            if prompt == "bad":
                raise ImageFetchError("402", "no credit")
            return b"new"

        photos = NaverAiPhotos(fetch, cache)
        assert photos.prepare(PhotoSlot("", "cached")) == ""
        assert photos.prepare(PhotoSlot("h", "good")) == ""
        assert photos.prepare(PhotoSlot("h", "bad")) == "402"
        assert fetched == ["good", "bad"]
        assert cache.load("good") == b"new"

    def test_계획은_plan_ai_photos(self, tmp_path):
        photos = NaverAiPhotos(lambda p: b"", PhotoCache(tmp_path))
        assert photos.plan("키워드", BODY, True) == plan_ai_photos("키워드", BODY, True)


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


class TestAcceptUpload:
    """빈 자리에 올린 사진 — 그 자리 프롬프트로 보관해 발행이 AI 사진 대신 쓴다."""

    def _photos(self, tmp_path):
        def no_fetch(prompt):
            raise AssertionError("올린 사진은 받지 않는다")
        cache = PhotoCache(tmp_path)
        return NaverAiPhotos(no_fetch, cache), cache

    def test_올린_사진을_JPEG로_보관하고_미리_만들기가_다시_받지_않는다(self, tmp_path):
        photos, cache = self._photos(tmp_path)
        png = io.BytesIO()
        Image.new("RGB", (16, 9), "blue").save(png, "PNG")
        assert photos.accept_upload("p1", png.getvalue())
        stored = cache.load("p1")
        assert stored is not None and Image.open(io.BytesIO(stored)).format == "JPEG"
        assert photos.prepare(PhotoSlot("설치", "p1")) == ""

    def test_이미지가_아니면_보관하지_않는다(self, tmp_path):
        photos, cache = self._photos(tmp_path)
        assert not photos.accept_upload("p1", b"not an image")
        assert cache.load("p1") is None


@pytest.mark.parametrize("kind", ["header", "exception", "code"])
def test_사진_오류에는_안전한_코드만_남는다(kind, monkeypatch, tmp_path, caplog):
    secret = "marker-header marker-error https://example.invalid/marker-url marker-key marker-body"

    def broken(*args, **kwargs):
        if kind == "header":
            return TestFetchErrorCodes._Resp(200, b"bad", "text/html; " + secret)
        if kind == "code":
            raise ImageFetchError(secret, secret)
        raise ValueError(secret)

    if kind == "code":
        monkeypatch.setattr(images, "fetch_image", broken)
    else:
        monkeypatch.setattr(pa.requests, "get", broken)
    slot = PhotoSlot("marker-heading", "marker-prompt")
    failures = []
    assert images.pollinations_image_fn("marker-key", failures=failures)(slot.prompt) is None
    photos = NaverAiPhotos(images.pollinations_fetch("marker-key"), PhotoCache(tmp_path))
    code = photos.prepare(slot)
    assert "marker-" not in caplog.text
    assert failures[0][1] == "사진 보관본 없음"
    assert code == ("이미지 아님" if kind == "header" else "사진 요청 오류")


def test_다른_행에서_같은_사진을_올린_경우도_생성본으로_덮지_않는다(tmp_path):
    cache = PhotoCache(tmp_path)

    def fetch(prompt):
        PhotoCache(tmp_path).store(prompt, b"user")
        return b"generated"

    assert NaverAiPhotos(fetch, cache).prepare(PhotoSlot("", "same")) == ""
    assert cache.load("same") == b"user"
