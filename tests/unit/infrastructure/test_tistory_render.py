"""티스토리 본문 변환 — 발행·수정 발행·미리보기가 같은 함수를 쓴다."""
from __future__ import annotations

from pathlib import Path

from src.domain.entities.post import Post
from src.domain.value_objects.post_content import PostContent
from src.domain.value_objects.post_status import PostStatus
from src.infrastructure.browser.html_transformer import (
    MOBILE_AD_NAVER_FALLBACK,
    MOBILE_AD_SLOTS,
    MOBILE_AD_WRAP_ABOVE,
    MOBILE_SYSTEM_FONT_STYLE,
    RUM_SNIPPET,
    append_faq_schema,
    append_naver_cta,
    prepend_mobile_font_style,
)
from src.infrastructure.browser.naver.content import build_naver_html
from src.infrastructure.browser.tistory_render import render_tistory_html

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "tistory_render_golden.html"
BODY = (
    "## IaC란?\n\nIaC는 인프라를 코드로 관리합니다. Terraform을 많이 씁니다.\n\n"
    "![다이어그램](https://example.com/a.png)\n\n"
    "## 작동 원리\n\n### 선언형\n\n원하는 상태를 적습니다. "
    "[공식 문서](https://developer.hashicorp.com/terraform)\n\n"
    "```python\nprint('hi')\n```\n\n"
    "| 도구 | 방식 |\n|---|---|\n| Terraform | 선언형 |\n\n"
    "## FAQ\n\n**Q. 어렵나요?**\n\n아닙니다.\n"
)


def sample_post() -> Post:
    post = Post(
        row_index=7, keyword="IaC란", status=PostStatus.PENDING,
        content=PostContent(
            title="IaC란? 개념 정리", body_markdown=BODY,
            meta_description="IaC 개념과 작동 원리를 정리했습니다.",
            faq_schema='[{"question": "어렵나요?", "answer": "아닙니다."}]',
            internal_link_keywords='["Terraform"]',
        ),
        quality_score=90,
    )
    post.internal_link_map = {"Terraform": "https://kimsanghyeon.tistory.com/100"}
    return post


def test_변환_결과는_골든_파일과_같다():
    assert render_tistory_html(sample_post(), "kimsanghyeon") == GOLDEN.read_text(encoding="utf-8")


def test_내부_링크_매핑이_없으면_링크를_넣지_않는다():
    post = sample_post()
    post.internal_link_map = None
    assert "kimsanghyeon.tistory.com/100" not in render_tistory_html(post, "kimsanghyeon")


CTA_URL = "https://blog.naver.com/sangpedia"


def test_CTA_주소가_없으면_그대로():
    assert append_naver_cta("<p>본문</p>", "") == "<p>본문</p>"


def test_CTA_블록은_문구와_새_탭_링크를_가진다():
    html = append_naver_cta("<p>본문</p>", CTA_URL)
    assert html.startswith("<p>본문</p>")
    assert 'href="https://blog.naver.com/sangpedia"' in html
    assert 'target="_blank"' in html and 'rel="noopener"' in html
    assert "IT·AI 실무 글을 네이버 블로그에도 올립니다. 이웃 추가하고 새 글 받아 보세요." in html
    assert ">네이버 블로그 이웃 추가</a>" in html


def test_CTA_주소는_이스케이프한다():
    assert '"><script>' not in append_naver_cta("<p>x</p>", 'https://x/"><script>')


def test_렌더링하면_CTA가_본문_끝_RUM_블록_바로_앞에_붙는다():
    html = render_tistory_html(sample_post(), "kimsanghyeon", CTA_URL)
    assert html.endswith("</div>\n" + RUM_SNIPPET)
    assert html.rfind("네이버 블로그 이웃 추가") > html.rfind("application/ld+json")


def test_CTA가_없으면_골든_그대로():
    assert render_tistory_html(sample_post(), "kimsanghyeon", "") == GOLDEN.read_text(
        encoding="utf-8"
    )


def test_FAQ_스키마의_script_닫는_태그는_본문을_깨지_못한다():
    faq = '[{"question": "q", "answer": "</script><img src=x onerror=alert(1)>"}]'
    out = append_faq_schema("본문", faq)
    assert out.count("</script>") == 1
    assert "<img" not in out


def _post_with_photo() -> Post:
    post = sample_post()
    post.content = PostContent(
        title="t",
        body_markdown="본문입니다.\n\n[[사진:a1.jpg]]\n\n출처: https://x.com (캡처 2026-10-08)",
    )
    post.internal_link_map = {}
    return post


def test_업로더가_없으면_사진_표시_대신_자리_표시를_보인다():
    # 미리보기 — 업로드하지 않는다
    html = render_tistory_html(_post_with_photo(), "kimsanghyeon")
    assert "[[사진" not in html and "발행할 때" in html


def test_업로더가_있으면_치환자를_넣는다():
    html = render_tistory_html(_post_with_photo(), "kimsanghyeon",
                               photo=lambda name: f"[##_Image|kage@k/{name}|CDM|1.3|{{}}_##]")
    assert "[##_Image|kage@k/a1.jpg" in html and "[[사진" not in html


def test_미리보기는_직접_올린_사진을_그대로_보여준다(tmp_path, monkeypatch):
    from src.infrastructure.browser import tistory_photos
    (tmp_path / "a1.jpg").write_bytes(b"\xff\xd8jpeg")
    monkeypatch.setattr(tistory_photos, "PHOTO_DIR", tmp_path)
    html = render_tistory_html(_post_with_photo(), "kimsanghyeon")
    # 미리보기 CSP는 sandbox라 쿠키가 안 실린다 — 주소 대신 본문에 직접 넣는다
    assert 'src="data:image/jpeg;base64,/9hqcGVn"' in html and "발행할 때" not in html


# --- #33 모바일 시스템 글꼴 <style> ---------------------------------------------------


def test_티스토리_본문은_head_다음_첫머리에_글꼴_style_한_블록을_가진다():
    html = render_tistory_html(sample_post(), "kimsanghyeon", CTA_URL)
    after_head = html.split("</head>", 1)[1]
    assert after_head.startswith(MOBILE_SYSTEM_FONT_STYLE + '<p class="post-summary"')
    assert html.count("<style>") == 1


FONT_RULE_31 = (  # #31 비공개 글에서 티스토리가 그대로 남긴 글꼴 규칙 — 바뀌면 안 된다
    ".tit_blogview,.blogview_content p,.blogview_content li,.blogview_content h2,"
    ".blogview_content h3,.blogview_content h4,.blogview_content td,.blogview_content th,"
    '.blogview_content blockquote{font-family:-apple-system,BlinkMacSystemFont,'
    '"Apple SD Gothic Neo","Malgun Gothic",sans-serif!important}'
)
# 실제 저장 HTML(2026-12-01)에서 스크립트·본문 내용만 뺀 조각: /m/717의 article.mobile-article
# (광고 칸 셋 — 본문 위 인벤토리 ins, 본문 위·아래 revenue_unit_wrap)과 /717 스킨의 div.article-view
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _soup(name: str):
    from bs4 import BeautifulSoup

    return BeautifulSoup((FIXTURES / name).read_text(encoding="utf-8"), "html.parser")


def _reserved(soup) -> list:
    return soup.select(MOBILE_AD_SLOTS)


def test_글꼴_규칙은_31_그대로이고_광고_예약은_화면_폭_높이로_같은_블록에_있다():
    # 채워진 반응형 광고는 높이 = 화면 폭(360·390·412 실측, backups/lcp719_s45/MIDAD_FINDINGS.md).
    # 300px 예약은 60~112px 모자라 채워질 때 본문을 밀었다. 430px(큰 폰) 위는 측정이 없어 막는다.
    # 미채움이어도 칸을 지킨다(#4 칸 고정): 위 래퍼는 숨김을 이기고,
    # 인벤토리 칸은 네이버 대체 광고가 물려받는다.
    assert (
        f"<style>{FONT_RULE_31}{MOBILE_AD_SLOTS}{{min-height:min(100vw,430px)}}"
        f"{MOBILE_AD_WRAP_ABOVE}{{display:block!important}}"
        f"{MOBILE_AD_NAVER_FALLBACK}{{min-height:calc(min(100vw,430px) + 80px)}}</style>"
    ) == MOBILE_SYSTEM_FONT_STYLE
    assert MOBILE_SYSTEM_FONT_STYLE.count("<style>") == 1
    assert all(s.startswith(".mobile-article>") for s in MOBILE_AD_SLOTS.split(","))


def test_배치_B에서도_본문_위_래퍼는_잡고_본문_아래_래퍼는_뺀다():
    # 티스토리는 요청마다 배치 A(717: 위에 ins·wrap)와 B(719: 위에 wrap만)를 섞어 준다
    soup = _soup("tistory_m719_ad_slots.html")
    article = soup.select_one("article.mobile-article")
    content = article.select_one(":scope > .blogview_content")
    above_wrap = content.find_previous_sibling("div", class_="revenue_unit_wrap")
    below_wrap = content.find_next_sibling("div", class_="revenue_unit_wrap")
    reserved = {id(el) for el in _reserved(soup)}
    assert above_wrap is not None and id(above_wrap) in reserved
    assert below_wrap is not None and id(below_wrap) not in reserved
    # 범위는 #45 그대로: 인벤토리 ins는 위치와 상관없이 잡힌다(B에서는 본문 뒤라 CLS와 무관)
    ins = article.select_one(':scope > ins.adsbygoogle[data-ad-type="inventory"]')
    assert id(ins) in reserved and id(ins) in {id(el) for el in content.find_next_siblings()}
    assert len(reserved) == 2


def test_본문_안에는_광고_칸이_없어_새_선택자가_필요_없다():
    # "본문 중간 광고 래퍼"로 센 것은 우리 <style> 속 선택자 글자였다(MIDAD_FINDINGS.md)
    for name in ("tistory_m717_ad_slots.html", "tistory_m719_ad_slots.html"):
        content = _soup(name).select_one(".blogview_content")
        assert content.select("ins.adsbygoogle, .revenue_unit_wrap") == []


def test_모바일은_본문_위_광고_2칸에만_걸리고_본문_아래_칸은_빠진다():
    soup = _soup("tistory_m717_ad_slots.html")
    article = soup.select_one("article.mobile-article")
    content = article.select_one(":scope > .blogview_content")
    slots = article.select(":scope > ins.adsbygoogle, :scope > .revenue_unit_wrap")
    assert len(slots) == 3  # 실제 /m/ 구조: 위 2칸 + 아래 1칸
    # bs4 Tag의 ==는 내용 비교라 위·아래 revenue_unit_wrap(내용 같음)을 가리지 못한다 — id로 본다
    before = {id(el) for el in content.find_previous_siblings()}
    above = [id(el) for el in slots if id(el) in before]
    assert [id(el) for el in _reserved(soup)] == above and len(above) == 2
    below = article.select_one(":scope > .blogview_content ~ .revenue_unit_wrap")
    assert below is not None and id(below) not in {id(el) for el in _reserved(soup)}


def test_데스크톱_스킨_광고에는_하나도_걸리지_않는다():
    soup = _soup("tistory_d717_ad_slots.html")
    assert soup.select("ins.adsbygoogle") and soup.select(".revenue_unit_wrap")
    assert _reserved(soup) == []


def test_AdSense가_ins의_style을_다시_써도_계속_걸린다():
    # 예전 선택자 [style*="margin:50px"]는 style 재직렬화("margin: 50px 0px; …")에 풀렸다(#45 qa)
    soup = _soup("tistory_m717_ad_slots.html")
    ins = soup.select_one('article.mobile-article > ins.adsbygoogle[data-ad-type="inventory"]')
    ins["style"] = "margin: 50px 0px; display: block; height: 0px;"
    ins["data-adsbygoogle-status"] = "done"
    assert ins in _reserved(soup)


def test_글꼴_style은_두_번_넣지_않는다():
    once = prepend_mobile_font_style("<p>본문</p>")
    assert once == MOBILE_SYSTEM_FONT_STYLE + "<p>본문</p>"
    assert prepend_mobile_font_style(once) == once


def test_head가_없으면_맨_앞에_head가_있으면_그_뒤에_넣는다():
    assert prepend_mobile_font_style("<head><link/></head><p>x</p>") == (
        "<head><link/></head>" + MOBILE_SYSTEM_FONT_STYLE + "<p>x</p>"
    )
    assert prepend_mobile_font_style("") == ""


def test_네이버_본문에는_글꼴_style을_넣지_않는다():
    html = build_naver_html(BODY)
    assert MOBILE_SYSTEM_FONT_STYLE not in html and "<style" not in html


# --- #4 칸 고정: 광고가 비어도 본문 위 칸이 접히지 않는다 ---------------------------------------
# 티스토리 /m/ index.css가 접는다:
#   .revenue_unit_wrap:has(ins[data-ad-status=unfilled]){display:none}
#   ins.adsbygoogle[data-ad-status=unfilled]{display:none!important}
# 인벤토리 ins가 비면 티스토리 JS가 바로 뒤 NaverAd에 네이버 대체 광고를 그린다
# (배치 A에서는 본문 위).
# 헤드리스 412폭 미채움 CLS: 배치 A 0.99 → 0, 배치 B 0.40 → 0.


def _unfilled(soup):
    for ins in soup.select("ins.adsbygoogle"):
        ins["data-ad-status"] = "unfilled"
    return soup


def test_숨김을_이기는_규칙은_본문_위_래퍼에만_걸린다():
    for name in ("tistory_m717_ad_slots.html", "tistory_m719_ad_slots.html"):
        soup = _unfilled(_soup(name))
        content = soup.select_one(".blogview_content")
        kept = soup.select(MOBILE_AD_WRAP_ABOVE)
        assert len(kept) == 1 and kept[0] in content.find_previous_siblings()
        assert all("revenue_unit_wrap" in el["class"] for el in kept)  # ins는 숨김 그대로


def test_인벤토리가_비면_본문_위_네이버_대체_광고가_그_칸을_물려받는다():
    soup = _soup("tistory_m717_ad_slots.html")  # 배치 A: ins → NaverAd → wrap → 본문
    assert soup.select(MOBILE_AD_NAVER_FALLBACK) == []  # 채워지기 전·채워졌을 때는 예약 없음
    naver = _unfilled(soup).select(MOBILE_AD_NAVER_FALLBACK)
    assert [el.get("data-react-app") for el in naver] == ["NaverAd"]


def test_배치_B에서는_본문_뒤_네이버_대체_광고를_잡지_않는다():
    assert _unfilled(_soup("tistory_m719_ad_slots.html")).select(MOBILE_AD_NAVER_FALLBACK) == []


def test_데스크톱_스킨은_칸_고정_규칙에도_걸리지_않는다():
    soup = _unfilled(_soup("tistory_d717_ad_slots.html"))
    assert soup.select(MOBILE_AD_WRAP_ABOVE) == [] and soup.select(MOBILE_AD_NAVER_FALLBACK) == []
