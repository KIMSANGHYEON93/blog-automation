"""네이버 블로그 발행용 순수 변환 함수 테스트 (브라우저 불필요)."""
from src.infrastructure.browser.naver.content import (
    MAX_TAGS,
    build_naver_html,
    normalize_tags,
    parse_blog_id,
    parse_log_no,
    post_url,
)


class TestBuildNaverHtml:
    def test_소제목은_인용구_박스로(self):
        html = build_naver_html("## 소제목\n\n본문 문단")
        assert "<h2" not in html
        assert "<blockquote><p>소제목</p></blockquote>" in html

    def test_문장마다_가운데_정렬_한_줄_문단_사이_빈_줄(self):
        html = build_naver_html("첫 문장이에요. 둘째 문장인가요? 셋째!\n\n다음 문단이에요.")
        center = '<p style="text-align:center">'
        assert f"{center}첫 문장이에요.</p>{center}둘째 문장인가요?</p>{center}셋째!</p>" in html
        assert f"셋째!</p><p><br/></p>{center}다음 문단이에요.</p>" in html

    def test_목록_안의_문장은_그대로(self):
        html = build_naver_html("- 가. 나.\n- 다")
        assert "text-align:center" not in html

    def test_문장_안_굵게는_유지(self):
        html = build_naver_html("이건 **중요**해요. 끝이에요.")
        assert "<strong>중요</strong>해요.</p>" in html

    def test_drops_toc_because_anchor_links_break_in_smart_editor(self):
        md = "## 첫째\n\n가\n\n## 둘째\n\n나"
        html = build_naver_html(md)
        assert "toc-container" not in html
        assert 'href="#' not in html

    def test_empty_markdown_returns_empty(self):
        assert build_naver_html("") == ""
        assert build_naver_html("   ") == ""


class TestNormalizeTags:
    def test_strips_hash_and_whitespace(self):
        assert normalize_tags(["#API ", " 쿠버네티스"]) == ["API", "쿠버네티스"]

    def test_removes_duplicates_and_empty(self):
        assert normalize_tags(["a", "", "a", "#", "b"]) == ["a", "b"]

    def test_limits_to_naver_maximum(self):
        tags = [f"t{i}" for i in range(MAX_TAGS + 5)]
        assert len(normalize_tags(tags)) == MAX_TAGS


class TestParseLogNo:
    def test_pretty_url(self):
        assert parse_log_no("https://blog.naver.com/myblog/223456789012") == "223456789012"

    def test_postview_query_url(self):
        url = "https://blog.naver.com/PostView.naver?blogId=myblog&logNo=223456789012&x=1"
        assert parse_log_no(url) == "223456789012"

    def test_mobile_url(self):
        assert parse_log_no("https://m.blog.naver.com/myblog/223456789012") == "223456789012"

    def test_editor_url_has_no_log_no(self):
        assert parse_log_no("https://blog.naver.com/myblog/postwrite") == ""
        assert parse_log_no("") == ""


class TestParseBlogId:
    # 로그인 아이디와 블로그 주소가 다를 수 있다(kuk6475 → sangpedia, 2026-09-23 실측)
    def test_blog_home_url(self):
        assert parse_blog_id("https://blog.naver.com/sangpedia") == "sangpedia"

    def test_ignores_query(self):
        assert parse_blog_id("https://blog.naver.com/sangpedia?Redirect=Write") == "sangpedia"

    def test_login_page_is_not_a_blog(self):
        assert parse_blog_id("https://nid.naver.com/nidlogin.login") == ""


def test_post_url():
    assert post_url("myblog", "123") == "https://blog.naver.com/myblog/123"


class TestSplitSections:
    def test_도입부와_소제목별로_나눈다(self):
        from src.infrastructure.browser.naver.content import split_sections

        md = "도입 문장.\n\n## 첫째\n\n가 문단.\n\n## 둘째\n\n나 문단."
        assert split_sections(md) == [
            ("", "도입 문장."),
            ("첫째", "가 문단."),
            ("둘째", "나 문단."),
        ]

    def test_도입부가_없으면_빈_도입부를_만들지_않는다(self):
        from src.infrastructure.browser.naver.content import split_sections

        assert split_sections("## 첫째\n\n가.") == [("첫째", "가.")]


class TestNumberedSteps:
    def test_문장_바로_아래_번호_목록도_목록으로(self):
        # 2026-09-24 실측: 빈 줄 없이 붙은 '1.'이 문단으로 합쳐져 번호만 윗줄에 남았다
        html = build_naver_html("설명이에요.\n1. 첫째 단계예요.\n2. 둘째 단계예요.")
        assert "<ol>" in html
        assert "첫째 단계예요.</li>" in html
        assert "1.</p>" not in html

    def test_번호_뒤에서는_문장을_자르지_않는다(self):
        html = build_naver_html("Q1. 요금은 얼마인가요? 버전 3.5 기준이에요.")
        assert '<p style="text-align:center">Q1. 요금은 얼마인가요?</p>' in html


class TestLayoutBlocks:
    def test_대표_사진_도입부_소제목_사진_본문_순서(self):
        from src.infrastructure.browser.naver.content import layout_blocks

        md = "도입.\n\n## 첫째\n\n가.\n\n## 둘째\n\n나."
        assert layout_blocks(md, max_images=5) == [
            ("image", ""), ("text", "도입."),
            ("text", "## 첫째"), ("image", "첫째"), ("text", "가."),
            ("text", "## 둘째"), ("image", "둘째"), ("text", "나."),
        ]

    def test_사진은_상한까지만(self):
        from src.infrastructure.browser.naver.content import layout_blocks

        md = "도입.\n\n" + "\n\n".join(f"## h{i}\n\n본문{i}." for i in range(6))
        assert sum(1 for kind, _ in layout_blocks(md, max_images=5) if kind == "image") == 5

    def test_사진_설명_주석이_있으면_그_장면을_그린다(self):
        from src.infrastructure.browser.naver.content import layout_blocks

        md = "## 첫째\n\n<!-- 사진: a person at a laptop -->\n가."
        assert layout_blocks(md, max_images=5) == [
            ("text", "## 첫째"), ("image", "a person at a laptop"), ("text", "가."),
        ]

    def test_직접_올린_사진은_표시_자리에_넣는다(self):
        from src.infrastructure.browser.naver.content import layout_blocks

        md = "## 둘째\n\n나.\n\n[[사진:a1.jpg]]\n\n다."
        assert layout_blocks(md, max_images=5) == [
            ("text", "## 둘째"), ("image", "둘째"), ("text", "나."),
            ("photo", "a1.jpg"), ("text", "다."),
        ]

    def test_직접_올린_사진은_AI_사진_상한과_따로_센다(self):
        from src.infrastructure.browser.naver.content import layout_blocks

        md = "## 둘째\n\n[[사진:a1.jpg]]"
        assert layout_blocks(md, max_images=0) == [("text", "## 둘째"), ("photo", "a1.jpg")]

    def test_예전_직접_해_보니_표시_줄은_붙이지_않는다(self):
        """#28: 사람 입력을 없앴다 — 예전 초안에 남은 표시 줄은 블로그에 올리지 않는다."""
        from src.infrastructure.browser.naver.content import layout_blocks

        md = "## 둘째\n\n나.\n\n[[직접 해 보니]] 해 보고 답해 주세요. 확인할 것: 됐나요?\n\n다."
        assert layout_blocks(md, max_images=0) == [("text", "## 둘째"), ("text", "나.\n\n다.")]
