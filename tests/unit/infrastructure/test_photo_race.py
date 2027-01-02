"""사진 생성 중 허브에서 반영한 업로드와 생략은 예약 작업보다 우선한다."""
import multiprocessing

import pytest

from src.application.services.photo_gate import PhotoGate
from src.application.use_cases.prepare_ai_photos import PrepareAiPhotosUseCase
from src.domain.services.photo_check_policy import RESOLVED_WITHOUT_PHOTO, plan_fingerprint
from src.domain.value_objects.content_card import ContentCard
from src.domain.value_objects.photo_check import PhotoCheck, PhotoGap
from src.infrastructure.browser.naver import ai_photos
from src.infrastructure.browser.naver.ai_photos import NaverAiPhotos, omitted_prompts
from src.infrastructure.browser.naver.images import normalize_upload
from src.infrastructure.browser.naver.photo_cache import PhotoCache
from src.infrastructure.persistence.json_photo_checks import JsonPhotoCheckStore
from tests.unit.application.test_prepare_ai_photos import World, _post
from tests.unit.infrastructure.test_naver_ai_photos import _jpeg

TITLE = "AI 보안 점검법"


def _world(root):
    w = World(posts=[_post(body="본문")])
    w.photos = NaverAiPhotos(PhotoCache(root))
    w.checks = JsonPhotoCheckStore(root / "checks.json")
    w.gate = PhotoGate(w.photos, w.checks)
    w.use_case = PrepareAiPhotosUseCase(w.repo, w.gate, w.photos, w.checks, w.notifier)
    return w


def _decision(root, action):
    w = _world(root)
    if action == "upload":
        assert w.use_case.fill_gap(2, 1, _jpeg(), w.checks.get(2).gap_id(1)).ok
    else:
        assert w.use_case.resolve(2, RESOLVED_WITHOUT_PHOTO)


@pytest.mark.parametrize("action", ["upload", "skip"])
@pytest.mark.parametrize("fail", [False, True])
def test_별도_프로세스의_결정을_생성_완료가_덮지_않는다(tmp_path, monkeypatch, action, fail):
    def render(card, brand):
        worker = multiprocessing.get_context("spawn").Process(
            target=_decision, args=(tmp_path, action),
        )
        worker.start()
        worker.join(10)
        if worker.is_alive():
            worker.terminate()
            pytest.fail("요청 중 잠금 유지")
        assert worker.exitcode == 0
        if fail:
            raise TimeoutError
        return b"generated"

    monkeypatch.setattr(ai_photos, "render_card", render)
    w = _world(tmp_path)
    slots = w.gate.slots(w.post())
    slot, = slots
    gap = PhotoGap(slot.heading, slot.prompt, "503")
    w.checks.save(2, PhotoCheck(plan_fingerprint(slots), (gap,)))
    w.use_case.execute(2)
    check = w.checks.get(2)
    if action == "upload":
        slot_id = ContentCard.from_key(slot.prompt).slot_id
        assert PhotoCache(tmp_path).load(slot_id) == normalize_upload(_jpeg())
        assert not check.gaps
    else:
        assert check.resolved == RESOLVED_WITHOUT_PHOTO
        assert omitted_prompts(w.checks, 2, w.post().keyword, TITLE, "본문") == {slot.prompt}
        assert not omitted_prompts(w.checks, 3, w.post().keyword, TITLE, "본문")
        assert not omitted_prompts(w.checks, 2, "다른 글", TITLE, "본문")
    assert not w.notifier.sent
