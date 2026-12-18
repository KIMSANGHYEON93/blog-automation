"""HTML 최적화 모듈 테스트."""
from __future__ import annotations

from bs4 import BeautifulSoup

from src.infrastructure.seo.html_optimizer import optimize_html, validate_responsive


class TestOptimizeHtml:
    def test_img_첫번째_fetchpriority_high(self):
        """본문 맨 앞 img → fetchpriority="high", lazy 제거 (LCP candidate)."""
        html = '<html><body><img src="test.jpg"></body></html>'
        result = optimize_html(html)
        assert 'fetchpriority="high"' in result
        assert 'decoding="async"' in result
        assert 'loading="lazy"' not in result

    def test_img_두번째부터_lazy_loading(self):
        """두 번째 img부터 loading="lazy" 적용."""
        html = (
            '<html><body>'
            '<img src="first.jpg">'
            '<img src="second.jpg">'
            '</body></html>'
        )
        result = optimize_html(html)
        assert 'fetchpriority="high"' in result
        assert 'loading="lazy"' in result

    def test_img_반응형_스타일_추가(self):
        """width/height 미지정 img → max-width:100% 스타일."""
        html = '<html><body><img src="test.jpg"></body></html>'
        result = optimize_html(html)
        assert "max-width:100%" in result
        assert "height:auto" in result

    def test_img_width_height_있으면_스타일_안추가(self):
        """width/height 지정 img → max-width 스타일 미추가."""
        html = '<html><body><img src="test.jpg" width="300" height="200"></body></html>'
        result = optimize_html(html)
        assert "max-width:100%" not in result

    def test_iframe_lazy_추가(self):
        """iframe에 loading="lazy" 부여."""
        html = '<html><body><iframe src="https://example.com"></iframe></body></html>'
        result = optimize_html(html)
        assert 'loading="lazy"' in result

    def test_viewport_메타_주입(self):
        """viewport 없는 HTML → 자동 주입."""
        html = "<html><head><title>Test</title></head><body></body></html>"
        result = optimize_html(html)
        assert 'name="viewport"' in result
        assert "width=device-width" in result


    def test_figure_반응형_스타일_추가(self):
        """<figure> 태그에 max-width:100% 반응형 스타일 추가."""
        html = (
            '<html><body>'
            '<figure><img src="https://images.unsplash.com/photo-123"></figure>'
            '</body></html>'
        )
        result = optimize_html(html)
        assert "max-width:100%" in result
        assert "margin-left:auto" in result
        assert "margin-right:auto" in result

    def test_figure_내부_img_fetchpriority(self):
        """<figure> 안 첫 img는 LCP candidate로 fetchpriority='high'."""
        html = (
            '<html><body>'
            '<figure><img src="https://images.unsplash.com/photo-123"></figure>'
            '</body></html>'
        )
        result = optimize_html(html)
        assert 'fetchpriority="high"' in result

    def test_여러_unsplash_이미지_lazy_loading(self):
        """첫 img 외 나머지는 loading='lazy'."""
        html = (
            '<html><body>'
            '<figure><img src="https://images.unsplash.com/hero"'
            ' fetchpriority="high" decoding="async"></figure>'
            '<figure><img src="https://images.unsplash.com/section1"'
            ' loading="lazy" decoding="async"></figure>'
            '<figure><img src="https://images.unsplash.com/section2"'
            ' loading="lazy" decoding="async"></figure>'
            '</body></html>'
        )
        result = optimize_html(html)
        assert 'fetchpriority="high"' in result
        assert result.count('loading="lazy"') == 2


class TestLcpHints:
    """#13: 첫 이미지 우선순위는 본문 맨 앞일 때만, preload는 쓰지 않는다."""

    def test_요약문_뒤_첫_이미지는_fetchpriority_없음(self):
        """첫 블록이 텍스트면 첫 이미지는 LCP가 아니다 — 첫 페인트와 경쟁시키지 않는다."""
        html = '<p class="lead">요약</p><p><img src="https://kroki.io/a.svg"></p>'
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_본문_맨_앞_p_안_이미지는_fetchpriority(self):
        html = '<p><img src="https://images.unsplash.com/hero"></p><p>본문</p>'
        result = optimize_html(html)
        assert result.count('fetchpriority="high"') == 1

    def test_h1_다음_이미지도_맨_앞으로_본다(self):
        html = '<h1>제목</h1><figure><img src="hero.jpg"></figure><p>본문</p>'
        result = optimize_html(html)
        assert 'fetchpriority="high"' in result

    def test_앞쪽_style_script는_건너뛴다(self):
        html = '<style>p{}</style>\n<p><img src="hero.jpg"></p><p>본문</p>'
        result = optimize_html(html)
        assert 'fetchpriority="high"' in result

    def test_래퍼_div_안_첫_문단이_텍스트면_깊은_이미지에_fetchpriority_없음(self):
        """#19: 첫 블록이 래퍼여도 그 안의 첫 의미 있는 블록을 본다."""
        html = '<div><p>요약</p><p><img src="a.jpg"></p></div>'
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_래퍼_div_안_첫_블록이_이미지면_fetchpriority(self):
        html = '<div>\n<figure><img src="hero.jpg"></figure><p>요약</p></div>'
        result = optimize_html(html)
        assert result.count('fetchpriority="high"') == 1

    def test_겹친_래퍼도_첫_블록이_텍스트면_없음(self):
        html = '<div><section><h2>소제목</h2><p><img src="a.jpg"></p></section></div>'
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_맨_앞_HTML_주석이_있으면_붙이지_않는다(self):
        """기존 동작 유지: 주석으로 시작하는 본문은 맨 앞 이미지로 보지 않는다."""
        html = '<!-- 메모 --><p><img src="hero.jpg"></p>'
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_빈_HTML_주석도_다른_주석과_같이_붙이지_않는다(self):
        """#21: 주석은 내용과 상관없이 맨 앞 판정을 멈춘다(빈 주석 `<!---->`도 같다)."""
        html = '<!----><p><img src="hero.jpg"></p>'
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_링크로_감싼_맨_앞_이미지는_fetchpriority(self):
        html = '<p><a href="https://example.com"><img src="hero.jpg"></a></p><p>본문</p>'
        result = optimize_html(html)
        assert result.count('fetchpriority="high"') == 1

    def test_figure_안_링크로_감싼_맨_앞_이미지는_fetchpriority(self):
        html = (
            '<figure><a href="https://example.com"><img src="hero.jpg"></a>'
            "<figcaption>설명</figcaption></figure><p>본문</p>"
        )
        result = optimize_html(html)
        assert result.count('fetchpriority="high"') == 1

    def test_br_앞의_이미지는_맨_앞으로_본다(self):
        html = '<p><img src="hero.jpg"><br>사진 설명</p><p>본문</p>'
        result = optimize_html(html)
        assert result.count('fetchpriority="high"') == 1

    def test_br_뒤의_이미지는_맨_앞으로_보지_않는다(self):
        """#21: br은 화면에 줄을 만드는 요소라 텍스트·주석처럼 판정을 멈춘다."""
        html = '<p><br><img src="hero.jpg"></p>'
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_아주_깊은_중첩도_RecursionError_없이_맨_앞_이미지를_찾는다(self):
        depth = 1500
        html = "<div>" * depth + '<img src="hero.jpg">' + "</div>" * depth
        result = optimize_html(html)
        assert result.count('fetchpriority="high"') == 1

    def test_아주_깊은_중첩_맨_앞이_텍스트면_없음(self):
        depth = 1500
        html = "<div>" * depth + '요약<img src="a.jpg">' + "</div>" * depth
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_맨_앞이_아닌_히어로에_미리_심은_fetchpriority는_지운다(self):
        """#21 A안: n8n inject_images.js가 첫 H2 앞 히어로에 high를 미리 심는다."""
        html = (
            '<p class="lead">요약</p>'
            '<figure><img src="hero.jpg" fetchpriority="high"></figure>'
            "<h2>소제목</h2><p>본문</p>"
        )
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_맨_앞_이미지에_미리_심은_fetchpriority는_유지한다(self):
        html = (
            '<figure><img src="hero.jpg" fetchpriority="high"></figure>'
            '<p>요약</p><p><img src="b.jpg" fetchpriority="high"></p>'
        )
        imgs = BeautifulSoup(optimize_html(html), "html.parser").find_all("img")
        assert [img.get("fetchpriority") for img in imgs] == ["high", None]

    def test_맨_앞이_텍스트면_모든_이미지의_fetchpriority를_지운다(self):
        html = (
            "<p>요약</p>"
            '<p><img src="a.jpg" fetchpriority="high"></p>'
            '<p><img src="b.jpg" fetchpriority="low"></p>'
        )
        result = optimize_html(html)
        assert "fetchpriority" not in result

    def test_첫_이미지에_lazy를_새로_붙이지_않는다(self):
        """맨 앞이 아니어도 첫 화면일 수 있으므로 lazy는 붙이지 않는다(기존 동작 유지)."""
        html = '<p>요약</p><p><img src="a.jpg"></p>'
        result = optimize_html(html)
        assert 'loading="lazy"' not in result

    def test_preload_link를_만들지_않는다(self):
        html = '<p><img src="https://images.unsplash.com/hero"></p>'
        result = optimize_html(html)
        assert 'rel="preload"' not in result

    def test_완전한_문서도_preload_없음(self):
        html = '<html><head></head><body><img src="hero.jpg"></body></html>'
        result = optimize_html(html)
        assert 'rel="preload"' not in result


class TestResourceHints:
    """#13: 첫 화면 밖 오리진은 preconnect 대신 dns-prefetch."""

    def test_preconnect를_추가하지_않는다(self):
        html = '<p>요약</p><p><img src="https://kroki.io/a.svg"></p>'
        result = optimize_html(html)
        assert "preconnect" not in result

    def test_알려진_오리진은_dns_prefetch(self):
        html = '<p>요약</p><p><img src="https://kroki.io/a.svg"></p>'
        result = optimize_html(html)
        assert '<link href="https://kroki.io" rel="dns-prefetch"/>' in result
        assert '<link href="https://images.unsplash.com" rel="dns-prefetch"/>' in result

    def test_link_오리진도_dns_prefetch(self):
        html = (
            '<html><head><link rel="stylesheet" href="https://cdn.example.com/a.css">'
            '</head><body></body></html>'
        )
        result = optimize_html(html)
        assert '<link href="https://cdn.example.com" rel="dns-prefetch"/>' in result
        assert "preconnect" not in result

    def test_기존_preconnect는_건드리지_않는다(self):
        html = (
            '<html><head><link rel="preconnect" href="https://fonts.example.com">'
            '</head><body></body></html>'
        )
        result = optimize_html(html)
        assert result.count("preconnect") == 1

    def test_dns_prefetch_중복_없음(self):
        html = (
            '<html><head><link rel="dns-prefetch" href="https://kroki.io">'
            '</head><body></body></html>'
        )
        result = optimize_html(html)
        assert result.count('href="https://kroki.io"') == 1

    def test_두번_적용해도_같다(self):
        html = '<p>요약</p><p><img src="https://kroki.io/a.svg"></p>'
        once = optimize_html(html)
        assert optimize_html(once) == once


class TestValidateResponsive:
    def test_validate_responsive_문제_감지(self):
        """고정 width px → 경고 반환."""
        html = '<html><body><div style="width: 500px">content</div></body></html>'
        issues = validate_responsive(html)
        assert any("고정 width px" in issue for issue in issues)
        assert any("viewport" in issue for issue in issues)

    def test_validate_responsive_정상(self):
        """문제 없는 HTML → 빈 리스트."""
        html = (
            "<html><head>"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "</head><body>"
            '<img src="test.jpg" loading="lazy">'
            "</body></html>"
        )
        issues = validate_responsive(html)
        assert issues == []
