"""NaverBrowserAdapter 흐름 테스트 — editor 모듈을 가짜로 바꿔 브라우저 없이 검증."""
import pytest

from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.infrastructure.browser.naver import adapter as adapter_mod
from src.infrastructure.browser.naver import editor
from src.infrastructure.browser.naver import login as login_mod
from src.infrastructure.browser.naver.adapter import DRAFT_ONLY_MESSAGE, NaverBrowserAdapter
from src.infrastructure.browser.naver.card_plan import plan_cards
from src.infrastructure.browser.naver.login import LoginOutcome

PUBLISHED = "https://blog.naver.com/myblog/223456789012"


@pytest.fixture
def calls(monkeypatch):
    log: list[tuple] = []
    monkeypatch.setattr(editor, "open_editor", lambda sb, blog: log.append(("open", blog)))
    monkeypatch.setattr(editor, "fill_title", lambda sb, t: log.append(("title", t)))
    monkeypatch.setattr(editor, "focus_body", lambda sb: log.append(("focus",)))
    monkeypatch.setattr(editor, "paste_html", lambda sb, h, p: log.append(("body", h)))
    monkeypatch.setattr(editor, "paste_image", lambda sb, data: log.append(("image", data)) or True)
    monkeypatch.setattr(editor, "save_draft", lambda sb: log.append(("draft",)))

    def fake_publish(sb, tags, category=""):
        log.append(("publish", tags))
        log.append(("category", category))
        return PUBLISHED

    monkeypatch.setattr(editor, "publish", fake_publish)
    monkeypatch.setattr(adapter_mod.time, "sleep", lambda s: None)
    return log


def _post(body: str = "## 소제목\n\n본문", tags: str = "API, #쿠버네티스") -> Post:
    content = PostContent(title="제목", body_markdown=body, tags=tags)
    return Post(row_index=2, keyword="키워드", content=content)


def test_직접_올린_사진은_사진_폴더에서_읽어_붙인다(calls, tmp_path):
    (tmp_path / "a1.jpg").write_bytes(b"jpeg")
    NaverBrowserAdapter("myblog", photo_dir=str(tmp_path)).publish(
        _post("## 소제목\n\n본문\n\n[[사진:a1.jpg]]"))
    assert ("image", b"jpeg") in calls


def test_사진_파일이_없으면_건너뛰고_계속한다(calls, tmp_path):
    result = NaverBrowserAdapter("myblog", draft_only=False, photo_dir=str(tmp_path)).publish(
        _post("## 소제목\n\n본문\n\n[[사진:gone.jpg]]"))
    assert result.success
    assert not any(c[0] == "image" for c in calls)


def test_draft_only_saves_and_reports_not_published(calls):
    result = NaverBrowserAdapter("myblog").publish(_post())
    assert not result.success
    assert result.error == DRAFT_ONLY_MESSAGE
    assert ("draft",) in calls
    assert not any(c[0] == "publish" for c in calls)


def test_public_publish_returns_url_and_log_no(calls):
    result = NaverBrowserAdapter("myblog", draft_only=False).publish(_post())
    assert result.success
    assert result.url == PUBLISHED
    assert result.entry_id == "223456789012"
    assert ("title", "제목") in calls
    assert ("publish", ["API", "쿠버네티스"]) in calls


def test_editor_error_becomes_failed_result(calls, monkeypatch):
    def broken(sb, html, plain):
        raise editor.NaverEditorError("본문 붙여넣기가 반영되지 않음")

    monkeypatch.setattr(editor, "paste_html", broken)
    result = NaverBrowserAdapter("myblog", draft_only=False).publish(_post())
    assert not result.success
    assert "붙여넣기" in result.error


def test_empty_body_is_rejected_before_opening_editor(calls):
    result = NaverBrowserAdapter("myblog").publish(_post(body=""))
    assert not result.success
    assert calls == []


def test_write_url_uses_redirect_write_entry():
    # /postwrite 는 블로그 홈으로 튕기는 경우가 있었다(2026-09-23 실측)
    assert editor.write_url("myblog") == (
        "https://blog.naver.com/myblog?Redirect=Write&categoryNo=0"
    )


@pytest.fixture
def update_calls(calls, monkeypatch):
    monkeypatch.setattr(editor, "open_update_editor",
                        lambda sb, blog, log_no: calls.append(("open_update", log_no)))
    monkeypatch.setattr(editor, "replace_title", lambda sb, t: calls.append(("replace_title", t)))
    monkeypatch.setattr(editor, "clear_body", lambda sb: calls.append(("clear",)))
    monkeypatch.setattr(editor, "body_text_length", lambda sb: 5000)
    return calls


def _published(entry_id: str = "223456789012") -> Post:
    post = _post()
    post.published_url, post.entry_id = PUBLISHED, entry_id
    return post


def test_수정은_기존_글을_열어_제목을_바꾸고_본문을_비운_뒤_다시_붙인다(update_calls):
    result = NaverBrowserAdapter("myblog", draft_only=False).update(_published())
    assert result.success and result.url == PUBLISHED
    kinds = [c[0] for c in update_calls]
    assert kinds[:3] == ["open_update", "replace_title", "clear"]
    assert kinds.index("clear") < kinds.index("body") < kinds.index("publish")
    assert ("open_update", "223456789012") in update_calls
    assert ("replace_title", "제목") in update_calls


def test_글_번호는_발행_URL에서도_얻는다(update_calls):
    NaverBrowserAdapter("myblog", draft_only=False).update(_published(entry_id=""))
    assert ("open_update", "223456789012") in update_calls


def test_글_번호가_없으면_에디터를_열지_않는다(update_calls):
    result = NaverBrowserAdapter("myblog", draft_only=False).update(_post())
    assert not result.success
    assert update_calls == []


def test_붙인_본문이_모자라면_발행을_누르지_않는다(update_calls, monkeypatch):
    # 네이버는 발행을 눌러야 수정이 저장된다 — 누르지 않으면 기존 글은 그대로다
    monkeypatch.setattr(editor, "body_text_length", lambda sb: 0)
    result = NaverBrowserAdapter("myblog", draft_only=False).update(_published())
    assert not result.success and "기존 글은 그대로" in result.error
    assert not any(c[0] == "publish" for c in update_calls)


def test_시험_모드면_수정을_저장하지_않는다(update_calls):
    result = NaverBrowserAdapter("myblog").update(_published())
    assert not result.success
    assert not any(c[0] in ("publish", "draft") for c in update_calls)


class _FakeSb:
    def __init__(self):
        self.screenshots: list[str] = []

    def save_screenshot(self, path: str) -> None:
        self.screenshots.append(path)


def test_실패하면_스크린샷을_남긴다(calls, monkeypatch, tmp_path):
    def broken(sb, html, plain):
        raise editor.NaverEditorError("본문 붙여넣기가 반영되지 않음")

    monkeypatch.setattr(editor, "paste_html", broken)
    adapter = NaverBrowserAdapter("myblog", draft_only=False, screenshot_dir=str(tmp_path))
    fake = _FakeSb()
    adapter._sb = fake
    adapter.publish(_post())
    assert len(fake.screenshots) == 1
    assert fake.screenshots[0].startswith(str(tmp_path))
    assert "row2" in fake.screenshots[0]


def test_브라우저가_없어도_스크린샷_단계에서_죽지_않는다(calls, monkeypatch, tmp_path):
    def broken(sb, html, plain):
        raise editor.NaverEditorError("실패")

    monkeypatch.setattr(editor, "paste_html", broken)
    adapter = NaverBrowserAdapter("myblog", draft_only=False, screenshot_dir=str(tmp_path))
    assert not adapter.publish(_post()).success  # _sb None — 예외 없이 실패 결과


def test_발행_URL_미확인은_수동_확인_필요로_표시(calls, monkeypatch):
    def unconfirmed(sb, tags, category=""):
        raise editor.NaverEditorError(
            f"발행 후 글 URL을 확인하지 못함 — {editor.PUBLISH_UNCONFIRMED}"
        )

    monkeypatch.setattr(editor, "publish", unconfirmed)
    result = NaverBrowserAdapter("myblog", draft_only=False).publish(_post())
    assert not result.success
    assert editor.PUBLISH_UNCONFIRMED in result.error


class _EditorSb:
    """본문 붙여넣기 판정용 가짜 — 붙여넣으면 셀렉터별 개수가 바뀐다."""

    def __init__(self, before: dict, after: dict):
        self.counts, self._after = before, after

    def is_element_visible(self, selector):
        return True

    def click(self, selector):
        pass

    def execute_script(self, script, selector):
        return self.counts.get(selector, 0)

    def paste(self):
        self.counts = self._after


def _paste_with(monkeypatch, sb):
    monkeypatch.setattr(editor.time, "sleep", lambda s: None)
    monkeypatch.setattr(editor, "_dispatch_paste_in_input_buffer", lambda s, h, p: sb.paste())
    editor.paste_html(sb, "<p>본문</p>", "본문")


def test_표_없는_본문은_컴포넌트가_늘지_않아도_글자가_늘면_성공(monkeypatch):
    # 2026-09-23 실측: 텍스트만 있는 본문은 기존 텍스트 컴포넌트 하나에 들어가 .se-component 2→2
    # 2026-09-24 실측: 빈 문단에 한 줄을 붙이면 문단 수도 2→2 — 글자 수로 판정한다
    sb = _EditorSb(
        before={".se-component": 2, ".se-text-paragraph": 0},
        after={".se-component": 2, ".se-text-paragraph": 12},
    )
    _paste_with(monkeypatch, sb)  # 예외 없음


def test_글자가_그대로면_붙여넣기_실패(monkeypatch):
    sb = _EditorSb(
        before={".se-component": 2, ".se-text-paragraph": 2},
        after={".se-component": 2, ".se-text-paragraph": 2},
    )
    with pytest.raises(editor.NaverEditorError, match="붙여넣기"):
        _paste_with(monkeypatch, sb)


def test_발행_확인_뒤_일반_예외도_수동_확인_필요로_바꾼다(monkeypatch):
    # 확인 버튼을 누른 뒤에는 실제로 발행됐을 수 있다 — 재발행하지 않게 표식을 남겨야 한다
    monkeypatch.setattr(editor, "_click_first", lambda sb, s, name: None)
    monkeypatch.setattr(editor.time, "sleep", lambda s: None)

    def driver_died(sb):
        raise RuntimeError("chrome not reachable")

    monkeypatch.setattr(editor, "_wait_published_url", driver_died)
    with pytest.raises(editor.NaverEditorError, match=editor.PUBLISH_UNCONFIRMED):
        editor.publish(object(), [])


class _UrlSb:
    """발행 확인 뒤 주소가 차례로 바뀌는 가짜 브라우저."""

    def __init__(self, urls: list[str]):
        self._urls = urls

    def switch_to_default_content(self):
        pass

    def get_current_url(self):
        return self._urls.pop(0) if len(self._urls) > 1 else self._urls[0]


def test_수정_화면_주소는_발행_완료로_보지_않는다(monkeypatch):
    # 2026-09-29 실측: 수정 화면 주소에도 logNo가 있어 누르자마자 '완료'로 판단했다
    monkeypatch.setattr(editor, "_click_first", lambda sb, s, name: None)
    monkeypatch.setattr(editor.time, "sleep", lambda s: None)
    form = "https://blog.naver.com/b?Redirect=Update&logNo=224421344442"
    post = "https://blog.naver.com/b/224421344442"
    sb = _UrlSb([form, form, form, post])
    assert editor.publish(sb, []) == post


def _sectioned_post(n_headings: int) -> Post:
    body = "도입 문장.\n\n" + "\n\n".join(
        f"## 소제목{i}\n\n본문{i}.\n\n- 가\n- 나" for i in range(n_headings)
    )
    return _post(body=body)


def test_사진은_도입부_대표와_소제목마다_최대_5장(calls):
    prompts: list[str] = []

    def image_fn(prompt):
        prompts.append(prompt)
        return b"jpg"

    adapter = NaverBrowserAdapter("myblog", draft_only=False, image_fn=image_fn)
    assert adapter.publish(_sectioned_post(6)).success
    kinds = [c[0] for c in calls if c[0] in ("image", "body")]
    assert kinds[:3] == ["image", "body", "body"]  # 대표 사진 → 도입부 → 첫 소제목
    assert kinds.count("image") == 5
    assert "키워드" in prompts[0]
    assert "소제목0" in prompts[1]


def test_카드로_만들_내용이_없는_자리는_건너뛰고_발행한다(calls):
    body = "도입\n\n## 줄글\n\n본문.\n\n## 목록\n\n- 가\n- 나"
    adapter = NaverBrowserAdapter(
        "myblog", draft_only=False, image_fn=lambda p: None if '"none"' in p else b"jpg")
    assert adapter.publish(_post(body)).success
    assert adapter.images_uploaded == 2


def test_사진은_소제목_바로_아래(calls):
    adapter = NaverBrowserAdapter("myblog", draft_only=False, image_fn=lambda p: b"jpg")
    adapter.publish(_sectioned_post(1))
    order = [c for c in calls if c[0] in ("image", "body")]
    assert "소제목0" in order[2][1] and order[3][0] == "image" and "본문0" in order[4][1]


def test_사진_생성이_실패해도_발행한다(calls):
    adapter = NaverBrowserAdapter("myblog", draft_only=False, image_fn=lambda p: None)
    assert adapter.publish(_sectioned_post(2)).success
    assert not any(c[0] == "image" for c in calls)


def test_사진_함수가_없으면_사진_없이(calls):
    assert NaverBrowserAdapter("myblog", draft_only=False).publish(_sectioned_post(2)).success
    assert not any(c[0] == "image" for c in calls)


class _LayerSb:
    """발행 레이어 가짜 — 보이는 셀렉터와 클릭·입력 기록."""

    def __init__(self, visible, existing_tags: int = 0):
        self.visible, self.log = set(visible), []
        self.existing_tags = existing_tags

    def is_element_visible(self, selector):
        return selector in self.visible

    def execute_script(self, script, selector):
        return self.existing_tags if selector == editor.sel.EXISTING_TAGS else 0

    def click(self, selector):
        self.log.append(("click", selector))

    def add_text(self, selector, text):
        self.log.append(("add_text", text))

    def type(self, selector, text):
        self.log.append(("type", text))


def test_태그는_지우지_않고_이어_쓴다(monkeypatch):
    # sb.type은 입력란을 지운 뒤 쓴다 — 마지막 태그만 남았다(2026-09-23 실측)
    monkeypatch.setattr(editor.time, "sleep", lambda s: None)
    sb = _LayerSb({editor.sel.TAG_INPUT[0]})
    editor._fill_tags(sb, ["가", "나", "다"])
    assert [e for e in sb.log if e[0] == "add_text"] == [
        ("add_text", "가\n"), ("add_text", "나\n"), ("add_text", "다\n"),
    ]
    assert not any(e[0] == "type" for e in sb.log)


def test_수정할_때는_기존_태그를_지우고_새로_넣는다(monkeypatch):
    # 수정 화면은 기존 태그를 불러온다 — 뺀 태그가 남지 않게 백스페이스로 하나씩 지운다
    # (2026-09-29 실측: 백스페이스 1번에 태그 1개)
    from selenium.webdriver.common.keys import Keys

    monkeypatch.setattr(editor.time, "sleep", lambda s: None)
    sb = _LayerSb({editor.sel.TAG_INPUT[0]}, existing_tags=2)
    editor._fill_tags(sb, ["가"])
    assert [e[1] for e in sb.log if e[0] == "add_text"] == [
        Keys.BACKSPACE, Keys.BACKSPACE, "가\n",
    ]


def test_카테고리는_목록에서_이름이_같은_항목을_고른다(monkeypatch):
    monkeypatch.setattr(editor.time, "sleep", lambda s: None)
    option = editor.sel.CATEGORY_OPTION.format(name="TechNova")
    sb = _LayerSb({editor.sel.CATEGORY_BUTTON[0], option})
    assert editor._select_category(sb, "TechNova") is True
    assert sb.log == [("click", editor.sel.CATEGORY_BUTTON[0]), ("click", option)]


def test_없는_카테고리면_기본값으로_두고_목록을_닫는다(monkeypatch):
    monkeypatch.setattr(editor.time, "sleep", lambda s: None)
    sb = _LayerSb({editor.sel.CATEGORY_BUTTON[0]})
    assert editor._select_category(sb, "없는카테고리") is False
    assert sb.log == [("click", editor.sel.CATEGORY_BUTTON[0])] * 2


def test_발행에_시트_카테고리를_넘긴다(calls):
    post = _post()
    post.category = "TechNova"
    NaverBrowserAdapter("myblog", draft_only=False).publish(post)
    assert ("category", "TechNova") in calls


def test_발행_뒤_공개_글을_점검해_경고를_돌려준다(calls, monkeypatch):
    stats = {"category": "낙서장", "tags": 2, "images": 1, "quotes": 1, "orphan_numbers": 0}
    monkeypatch.setattr(editor, "collect_post_stats", lambda sb, url: stats)
    post = _post()
    post.category = "TechNova"
    result = NaverBrowserAdapter("myblog", draft_only=False).publish(post)
    assert result.success
    assert "카테고리가 '낙서장'(기대 'TechNova')" in result.warnings


def test_점검이_실패해도_발행은_성공으로(calls, monkeypatch):
    def broken(sb, url):
        raise RuntimeError("page timeout")

    monkeypatch.setattr(editor, "collect_post_stats", broken)
    result = NaverBrowserAdapter("myblog", draft_only=False).publish(_post())
    assert result.success
    assert result.warnings == ("발행 후 점검을 하지 못함: page timeout",)


def test_업로드_확인이_늦어도_붙인_사진은_한_장으로_센다(calls, monkeypatch):
    # 2026-09-26 실측: 45초 안에 확인 못 한 사진이 늦게 올라가 6장이 됐다
    def unconfirmed(sb, data):
        calls.append(("image", data))
        return False

    monkeypatch.setattr(editor, "paste_image", unconfirmed)
    adapter = NaverBrowserAdapter("myblog", draft_only=False, image_fn=lambda p: b"jpg")
    adapter.publish(_sectioned_post(6))
    assert sum(1 for c in calls if c[0] == "image") == 5


def _relogin_adapter(monkeypatch, outcome, session_ok=True, already=False):
    """already: 로그인 전 세션 확인 결과, session_ok: 로그인 제출 뒤 확인 결과."""
    adapter = NaverBrowserAdapter("myblog")
    monkeypatch.setattr(adapter, "start", lambda: setattr(adapter, "_sb", object()))
    monkeypatch.setattr(adapter, "stop", lambda: setattr(adapter, "_sb", None))
    adapter.submitted = []
    monkeypatch.setattr(login_mod, "auto_login",
                        lambda sb, i, p: adapter.submitted.append(True) or outcome)
    checks = iter([already, session_ok])
    monkeypatch.setattr(editor, "is_logged_in", lambda sb, blog: next(checks))
    return adapter


def test_relogin_세션이_살아_있으면_로그인을_제출하지_않는다(monkeypatch):
    # 네이버 로그인 화면은 로그인된 세션에서도 그대로 열린다 — 제출하면 캡차가 뜬다(2026-10-29)
    adapter = _relogin_adapter(monkeypatch, LoginOutcome.BLOCKED, already=True)
    ok, message = adapter.relogin("id", "pw")
    assert ok and "이미 로그인" in message
    assert adapter.submitted == []
    assert adapter._sb is None


def test_relogin_성공(monkeypatch):
    adapter = _relogin_adapter(monkeypatch, LoginOutcome.SUCCESS)
    assert adapter.relogin("id", "pw") == (True, "네이버 로그인 성공")
    assert adapter._sb is None  # 브라우저를 닫았다


def test_relogin_실패는_안내_문구(monkeypatch):
    adapter = _relogin_adapter(monkeypatch, LoginOutcome.WRONG_PASSWORD)
    ok, message = adapter.relogin("id", "pw")
    assert not ok and "NAVER_LOGIN_PW" in message


def test_relogin_로그인은_됐지만_블로그_세션_확인_실패(monkeypatch):
    adapter = _relogin_adapter(monkeypatch, LoginOutcome.SUCCESS, session_ok=False)
    ok, message = adapter.relogin("id", "pw")
    assert not ok and "직접 확인" in message


def test_relogin_값이_없으면_브라우저를_열지_않는다(monkeypatch):
    adapter = _relogin_adapter(monkeypatch, LoginOutcome.SUCCESS)
    started = []
    monkeypatch.setattr(adapter, "start", lambda: started.append(True))
    ok, message = adapter.relogin("", "")
    assert not ok and "NAVER_LOGIN_ID" in message and started == []


class _CookieSb:
    def __init__(self, cookies):
        self.driver = type("Driver", (), {"get_cookies": lambda _self: cookies})()


@pytest.mark.parametrize(("cookies", "expected"), [
    ([{"name": "NID_AUT", "value": "x", "expiry": 1824000000}], True),
    ([{"name": "NID_AUT", "value": "x"}], False),
])
def test_세션이_브라우저를_다시_열어도_남는지_쿠키로_판정(cookies, expected):
    adapter = NaverBrowserAdapter("myblog")
    adapter._sb = _CookieSb(cookies)
    assert adapter.session_persists() is expected


# 템빨 유형(시트 D열 '템빨') — 게임 화면으로 오인될 카드 이미지를 만들지 않는다
# (plans/temppal 10 문서 5장 B)
def _temppal_post(body: str) -> Post:
    post = _post(body=body)
    post.content_type = "템빨"
    return post


def test_템빨_유형은_AI_사진을_만들지_않고_직접_올린_사진만_붙인다(calls, tmp_path):
    (tmp_path / "a1.jpg").write_bytes(b"mine")
    prompts: list[str] = []
    adapter = NaverBrowserAdapter("myblog", draft_only=False, photo_dir=str(tmp_path),
                                  image_fn=lambda p: prompts.append(p) or b"ai")
    body = "도입.\n\n## 소제목0\n\n<!-- 사진: game hero -->\n본문0.\n\n[[사진:a1.jpg]]"
    assert adapter.publish(_temppal_post(body)).success
    assert prompts == []
    assert [c for c in calls if c[0] == "image"] == [("image", b"mine")]
    assert adapter.images_uploaded == 1


def test_템빨_유형은_수정_발행에서도_AI_사진을_만들지_않는다(update_calls):
    prompts: list[str] = []
    post = _temppal_post("도입.\n\n## 소제목0\n\n본문0.")
    post.published_url, post.entry_id = PUBLISHED, "223456789012"
    adapter = NaverBrowserAdapter("myblog", draft_only=False,
                                  image_fn=lambda p: prompts.append(p) or b"ai")
    assert adapter.update(post).success
    assert prompts == []
    assert not any(c[0] == "image" for c in update_calls)


def test_템빨_유형의_발행_후_점검은_AI_사진을_세지_않는다(calls, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(editor, "collect_post_stats", lambda sb, url: object())
    monkeypatch.setattr(adapter_mod, "check_published",
                        lambda stats, **kw: seen.update(kw) or [])
    adapter = NaverBrowserAdapter("myblog", draft_only=False, image_fn=lambda p: b"ai")
    adapter.publish(_temppal_post("## 소제목0\n\n본문0.\n\n[[사진:a1.jpg]]"))
    assert seen["max_images"] == 1  # 직접 올린 사진 1장만


def test_다른_유형은_지금처럼_AI_사진을_만든다(calls):
    prompts: list[str] = []
    post = _sectioned_post(2)
    post.content_type = "활용법"
    adapter = NaverBrowserAdapter("myblog", draft_only=False,
                                  image_fn=lambda p: prompts.append(p) or b"ai")
    assert adapter.publish(post).success
    assert len(prompts) == 3  # 대표 + 소제목 2개


def test_수정_전_보관본이_없는_모든_자리를_알리고_편집기를_열지_않는다(update_calls):
    post = _published()
    body = "도입\n## 설치\n- 가\n- 나\n## 설정\n- 다\n- 라"
    post.content = PostContent(title="제목", body_markdown=body)
    browser = NaverBrowserAdapter("blog", draft_only=False, image_fn=lambda p: None)
    result = browser.update(post)
    assert not result.success and not update_calls
    for label in ("대표", "설치", "설정", "카드 이미지 준비"):
        assert label in result.error


def test_수정_중_사진_붙이기_실패하면_저장하지_않는다(update_calls, monkeypatch):
    monkeypatch.setattr(editor, "paste_image", lambda sb, data: False)
    browser = NaverBrowserAdapter("blog", draft_only=False, image_fn=lambda p: b"jpeg")
    result = browser.update(_published())
    assert not result.success and "사진" in result.error
    assert not any(c[0] == "publish" for c in update_calls)


def test_수정에서_생략한_자리만_보관본_없이_허용한다(update_calls):
    post = _published()
    post.content = PostContent(title="제목", body_markdown="도입\n## 설치\n- 가\n- 나")
    skip = plan_cards(post.keyword, "제목", post.content.body_markdown, True)[0].prompt
    browser = NaverBrowserAdapter("blog", draft_only=False,
                                  image_fn=lambda p: None if p == skip else b"jpeg",
                                  omitted=lambda *args: frozenset({skip}))
    assert browser.update(post).success
    assert update_calls.count(("image", b"jpeg")) == 1


def test_직접_올린_사진도_없으면_수정을_막는다(update_calls, tmp_path):
    post = _published()
    post.content = PostContent(title="제목", body_markdown="도입\n[[사진:gone.jpg]]")
    result = NaverBrowserAdapter("blog", draft_only=False, photo_dir=str(tmp_path)).update(post)
    assert not update_calls and "사진 올리기" in result.error


def test_수정_후_공개_사진이_일부만_남아도_경고한다(update_calls, monkeypatch):
    post = _published()
    post.content = PostContent(title="제목", body_markdown="도입\n## 설치\n- 가\n- 나")
    monkeypatch.setattr(editor, "collect_post_stats", lambda *a: {"images": 1})
    browser = NaverBrowserAdapter("blog", draft_only=False, image_fn=lambda p: b"jpeg")
    result = browser.update(post)
    assert result.success and any("사진 1장" in w and "2장" in w for w in result.warnings)


@pytest.mark.parametrize("fault", ["corrupt", "unreadable", "empty", "no_font"])
@pytest.mark.parametrize("skip", [False, True])
def test_대표_사진_오류는_생략한_경우만_발행한다(calls, tmp_path, monkeypatch, fault, skip):
    from src.domain.value_objects.content_card import ContentCard
    from src.infrastructure.browser.naver import ai_photos
    from src.infrastructure.browser.naver.photo_cache import PhotoCache

    post = _post("도입" + "".join(f"\n## 제목{i}\n- 가\n- 나" for i in range(4)))
    cache = PhotoCache(tmp_path)
    slots = plan_cards(post.keyword, "제목", post.content.body_markdown, True)
    names = [ContentCard.from_key(slot.prompt).slot_id for slot in slots]
    for name in names[1:]:
        cache.store(name, b"jpeg")
    if fault != "no_font":  # 글꼴이 없으면 올린 사진이 아니라 카드를 그리다 실패한다
        cache.store(names[0], b"" if fault == "empty" else b"not-jpeg")
    original = cache.load

    def load(name):
        if name == names[0]:
            assert not skip
            if fault == "unreadable":
                raise PermissionError
        return original(name)

    def no_font(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(cache, "load", load)
    if fault == "no_font":
        monkeypatch.setattr(ai_photos, "render_card", no_font)
    adapter = NaverBrowserAdapter(
        "blog", draft_only=False, image_fn=ai_photos.NaverAiPhotos(cache).image,
        omitted=lambda *a: frozenset({slots[0].prompt}) if skip else frozenset(),
    )
    result = adapter.publish(post)
    assert result.success is skip
    assert any(c[0] == "publish" for c in calls) is skip
    if skip:
        assert adapter.images_uploaded == 4
    else:
        assert "사진" in result.error
