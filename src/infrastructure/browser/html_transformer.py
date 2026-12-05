"""html_transformer — HTML post-processing: lazy loading, nofollow, FAQ schema, validation."""
from __future__ import annotations

import logging
import re
from html import escape

logger = logging.getLogger(__name__)


def extract_first_image_url(html: str) -> str:
    """HTML 본문에서 첫 번째 <img> src URL 추출 — ThumbnailService 위임."""
    from src.domain.services.thumbnail_service import ThumbnailService
    return ThumbnailService.extract_first_image_url(html)


def add_lazy_loading(html_text: str) -> str:
    """<img> 태그에 loading="lazy" 속성을 추가. 첫 번째 이미지는 제외 (LCP candidate)."""
    if not html_text:
        return html_text
    count = 0

    def _replace_img(match: re.Match) -> str:
        nonlocal count
        count += 1
        tag: str = match.group(0)
        if count == 1:
            # 첫 번째 이미지: LCP candidate이므로 lazy loading 미적용
            return tag
        return '<img loading="lazy" ' + tag[5:]

    return re.sub(r"<img\s(?!.*loading=)", _replace_img, html_text)


def add_nofollow_to_external_links(html_text: str, blog_name: str) -> str:
    """외부 링크 <a> 태그에 rel="nofollow noopener" target="_blank" 추가.

    내부 링크 (같은 블로그 도메인)는 제외.
    """
    if not html_text:
        return html_text

    internal_pattern = re.compile(
        rf'https?://({re.escape(blog_name)}\.tistory\.com|tistory\.com)',
        re.IGNORECASE,
    )

    def _process_anchor(match: re.Match) -> str:
        tag: str = match.group(0)
        href_match = re.search(r'href="([^"]*)"', tag)
        if not href_match:
            return tag
        href = href_match.group(1)
        # 내부 링크, 앵커, 빈 href는 건드리지 않음
        if not href or href.startswith('#') or internal_pattern.search(href):
            return tag
        # 이미 rel이 있으면 건드리지 않음
        if 'rel=' in tag:
            return tag
        # target="_blank"과 rel 추가
        tag = tag.rstrip('>')
        if 'target=' not in tag:
            tag += ' target="_blank"'
        tag += ' rel="nofollow noopener">'
        return tag

    return re.sub(r'<a\s[^>]*>', _process_anchor, html_text)


def validate_html(html_text: str) -> bool:
    """HTML 변환 결과를 검증 — HtmlValidationService 위임."""
    from src.domain.services.html_validation import HtmlValidationService

    svc = HtmlValidationService()
    result = svc.validate(html_text)

    # 기존 로깅 유지
    for error in result.errors:
        logger.warning(f"HTML 검증: {error}")
    for warning in result.warnings:
        logger.warning(f"HTML 검증 경고: {warning}")

    # FAQ LD+JSON 스키마 존재 여부 (info only — 주입 전 호출이므로 통과)
    if html_text and '<script type="application/ld+json">' not in html_text:
        logger.info("validate_html: FAQ LD+JSON 스키마 미포함 (faq_schema 없는 글)")

    return result.passed


SUMMARY_LEAD_CLASS = "post-summary"

# 본문 맨 앞의 텍스트 없는 블록(히어로 figure, 이미지만 있는 p)과 제목 h1
_LEADING_BLOCK = re.compile(
    r"\s*(?:<figure\b[^>]*>.*?</figure>"
    r"|<p>\s*(?:<a\b[^>]*>\s*)?<img\b[^>]*>\s*(?:</a>\s*)?</p>"
    r"|<h1\b[^>]*>.*?</h1>)",
    re.IGNORECASE | re.DOTALL,
)


def insert_summary_lead(html_text: str, summary: str) -> str:
    """요약문을 본문 첫 텍스트 블록으로 삽입.

    Tistory는 post API에 description 필드가 없고 본문 첫 텍스트로 meta description을
    자동 생성한다. 요약을 목차/도입부보다 앞(히어로 이미지·H1 제목 뒤)에 두어
    검색 스니펫이 '목차…' 대신 요약문이 되게 한다.
    """
    import html as html_lib

    normalized = " ".join((summary or "").split())
    if not html_text or not normalized or f'class="{SUMMARY_LEAD_CLASS}"' in html_text:
        return html_text

    pos = 0
    while True:
        match = _LEADING_BLOCK.match(html_text, pos)
        if not match:
            break
        pos = match.end()

    lead = f'<p class="{SUMMARY_LEAD_CLASS}">{html_lib.escape(normalized, quote=False)}</p>'
    return html_text[:pos] + lead + html_text[pos:]


def append_faq_schema(body_markdown: str, faq_ld_json: str) -> str:
    """본문 하단에 FAQ LD+JSON 스키마를 추가.

    JSON 유효성 검증 후 재직렬화하고 `<`를 \\u003c로 바꿔(여전히 유효한 JSON),
    답변에 든 `</script>`·`<!--`가 script 블록을 끝내고 본문에 HTML을 주입하지 못하게 한다.
    """
    import json

    try:
        parsed = json.loads(faq_ld_json)
        safe_json = json.dumps(parsed, ensure_ascii=False).replace("<", "\\u003c")
    except (json.JSONDecodeError, TypeError) as e:
        logger.error(f"FAQ 스키마 JSON 파싱 실패 — 스키마 삽입 건너뜀: {e}")
        return body_markdown

    schema_block = (
        '\n\n<script type="application/ld+json">\n'
        f'{safe_json}\n'
        '</script>'
    )
    return body_markdown + schema_block


_CTA_TEXT = "IT·AI 실무 글을 네이버 블로그에도 올립니다. 이웃 추가하고 새 글 받아 보세요."
_CTA_BOX_STYLE = (
    "margin:48px 0 8px;padding:20px 24px;border:1px solid #e9ecef;"
    "border-radius:8px;background:#f8f9fa;text-align:center"
)
_CTA_TEXT_STYLE = "margin:0 0 12px;font-size:16px;color:#1a1a2e"
_CTA_BUTTON_STYLE = (
    "display:inline-block;padding:10px 20px;border-radius:6px;background:#03c75a;"
    "color:#fff;font-weight:700;text-decoration:none"
)


def append_naver_cta(html_text: str, url: str) -> str:
    """글 맨 끝에 네이버 블로그 이웃 추가 블록. url이 비면 그대로(설정 없음)."""
    if not url:
        return html_text
    return (
        f'{html_text}\n<div class="naver-cta" style="{_CTA_BOX_STYLE}">'
        f'<p style="{_CTA_TEXT_STYLE}">{_CTA_TEXT}</p>'
        f'<a href="{escape(url)}" target="_blank" rel="noopener" style="{_CTA_BUTTON_STYLE}">'
        f"네이버 블로그 이웃 추가</a></div>"
    )


# 티스토리 모바일(/m/) 기본 CSS는 Pretendard(약 2MB)를 font-display 없이 불러
# 본문 텍스트가 LCP인 글의 모바일 LCP를 늦춘다. 본문 첫머리 <style>로 시스템 글꼴을 쓰게 한다.
# #31 비공개 글에서 티스토리가 이 블록을 바이트 그대로 남기고, 모바일 LCP가 줄어든 것을 확인했다.
# 선택자는 모바일 템플릿용이라 데스크톱에는 효과가 없다.
#
# 제목과 본문 사이 광고 2개(ins.adsbygoogle margin:50px, .revenue_unit_wrap)는 늦게 높이를 잡아
# 본문을 민다(717 모바일 CLS 0.59). 300px 예약으로 0.03이 된다(#43, 250·280px는 실패 회차가
# 있었다). 시스템 글꼴이 있어야 LCP가 제목으로 바뀌어도 느려지지 않는다 — 그래서 같은 블록에 둔다.
# 데스크톱 스킨에도 같은 광고가 있어(div.article-view 아래) 모바일 템플릿의 article.mobile-article
# 직속 자식으로만 범위를 좁힌다(#45). 데스크톱에서 Hero가 밀리면 LCP가 늦어진다(#34).
# /m/에는 광고 칸이 셋이다: 본문 위 인벤토리 ins, 본문 위·아래 revenue_unit_wrap.
# 본문 위 두 칸만 잡는다 — ins는 style 문자열 대신(AdSense가 style을 다시 쓰면 풀린다)
# 티스토리가 넣는 data-ad-type으로, revenue_unit_wrap은 본문(.blogview_content) 뒤의 것을 뺀다.
# 티스토리는 요청마다 배치를 바꾼다: A(위에 ins·wrap) / B(위에 wrap만, ins는 본문 뒤).
# 본문 안 광고는 없다.
#
# 예약 높이: 채워진 반응형 광고는 높이가 화면 폭과 같다(폭 360·390·412에서 ins 360·390·412,
# wrap은 padding 20+20이 붙어 400·430·452 — content-box라 min-height만 맞추면 된다). 300px은
# 60~112px 모자라 채워질 때 본문을 밀었다(#45 보완, backups/lcp719_s45/MIDAD_FINDINGS.md).
# 430px(큰 폰) 위는 광고 모양을 재지 않아 그 이상은 예약하지 않는다.
#
# 칸 고정(#4): 광고가 비면 티스토리 /m/ index.css가 칸을 접는다 — wrap은
# `.revenue_unit_wrap:has(ins[data-ad-status=unfilled]){display:none}`, ins는
# `ins.adsbygoogle[data-ad-status=unfilled]{display:none!important}`. 봇(PSI)은 광고가 늘 비어
# 본문이 수백 px 끌려 올라왔다(CLS 약 0.40). 본문 위 wrap은 display를 되살려 빈 칸으로 둔다.
# 인벤토리 ins는 되살리지 않는다: 비면 티스토리 JS가 바로 뒤 NaverAd에 네이버 대체 광고를 그리므로
# ins까지 남기면 두 칸이 된다. 대신 그 NaverAd가 ins 자리를 물려받는다: 예약 + margin 50·50에서
# 뒤 wrap의 margin-top 20과 겹치는 몫을 뺀 80px. 본문 뒤 NaverAd(배치 B)는 CLS와 무관해 뺀다.
# 헤드리스 412폭 미채움 CLS: 배치 A 0.99 → 0, 배치 B 0.40 → 0. 채움은 0 그대로다.
# 광고는 잘리지 않는다: wrap은 min-height라 예약보다 큰 광고면 커진다.
MOBILE_AD_WRAP_ABOVE = (
    ".mobile-article>.revenue_unit_wrap:not(.blogview_content~.revenue_unit_wrap)"
)
MOBILE_AD_SLOTS = (
    f'.mobile-article>ins.adsbygoogle[data-ad-type="inventory"],{MOBILE_AD_WRAP_ABOVE}'
)
MOBILE_AD_NAVER_FALLBACK = (
    '.mobile-article>ins.adsbygoogle[data-ad-type="inventory"][data-ad-status="unfilled"]'
    '~[data-react-app="NaverAd"]:not(.blogview_content~[data-react-app="NaverAd"])'
)
MOBILE_AD_RESERVE = "min(100vw,430px)"
MOBILE_SYSTEM_FONT_STYLE = (
    "<style>.tit_blogview,.blogview_content p,.blogview_content li,"
    ".blogview_content h2,.blogview_content h3,.blogview_content h4,"
    ".blogview_content td,.blogview_content th,.blogview_content blockquote"
    '{font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo",'
    '"Malgun Gothic",sans-serif!important}'
    f"{MOBILE_AD_SLOTS}{{min-height:{MOBILE_AD_RESERVE}}}"
    f"{MOBILE_AD_WRAP_ABOVE}{{display:block!important}}"
    f"{MOBILE_AD_NAVER_FALLBACK}{{min-height:calc({MOBILE_AD_RESERVE} + 80px)}}</style>"
)
_LEADING_HEAD = re.compile(r"\s*<head\b[^>]*>.*?</head>", re.IGNORECASE | re.DOTALL)


def prepend_mobile_font_style(html_text: str) -> str:
    """본문 맨 앞에 모바일 시스템 글꼴 <style>을 한 번만 넣는다(티스토리 전용).

    앞에 <head>(최적화 단계의 preload 힌트)가 있으면 그 뒤, 첫 본문 블록 앞에 둔다.
    티스토리는 <head>의 preconnect·preload·viewport도 본문에 남기므로, 저장된 본문은
    <head>(preload 힌트) 뒤 이 <style>로 시작한다.
    """
    if not html_text or MOBILE_SYSTEM_FONT_STYLE in html_text:
        return html_text
    head = _LEADING_HEAD.match(html_text)
    pos = head.end() if head else 0
    return html_text[:pos] + MOBILE_SYSTEM_FONT_STYLE + html_text[pos:]


# 실사용자 성능 측정(RUM, #44): web-vitals의 LCP·CLS·INP·TTFB를 GA4 이벤트로 보낸다.
# CrUX에 이 블로그의 필드 데이터가 없어(#9) 직접 잰다. 설계는 backups/rum_s44/DESIGN_RUM.md.
#
# 모바일 웹(/m/)은 사용자 스킨을 쓰지 않아 gtag가 없다(#54에서 GA 플러그인을 껐다 — 플러그인의
# cookie_flags 'max-age=0'이 _ga 쿠키를 지워 수집이 0이었다). 그래서 이 블록이 window.gtag가
# 없을 때만 gtag.js를 불러 config한다. 데스크톱은 스킨 head의 gtag가 본문보다 먼저 정의되므로
# 이 블록은 gtag를 다시 불러오지도 config하지도 않는다 — 중복 로드·page_view 이중 집계가 없다.
# web-vitals는 load 뒤에 불러 LCP·FCP와 경쟁하지 않고, 버전·SRI를 고정해 CDN 파일이 바뀌면 로드가
# 거부된다(RUM만 멈추고 페이지는 그대로). window.__rum은 한 페이지에 두 번 실행되지 않게 하고,
# window.__rumOff가 참이면(스킨 head에서 켜는 끄개) 아무것도 하지 않는다.
# 티스토리는 본문 <script>를 바이트 그대로 남긴다(#44 비공개 글 718에서 확인). 스크립트 안에는
# '<', '>', '&'를 쓰지 않는다 — 에디터·HTML 처리기가 엔티티로 바꿀 수 있는 문자다.
# 이벤트 매개변수 이름은 gtag 설정 필드와 겹치면 안 된다: page_path는 gtag가 가로채 dp로 보내고
# ep.page_path를 싣지 않아 GA4 맞춤 차원이 비었다(#9 실측). 그래서 경로는 rum_path로 보낸다.
RUM_MARKER = 'data-rum="wv5"'
GA_MEASUREMENT_ID = "G-4Y6XE181NC"
WEB_VITALS_URL = "https://cdn.jsdelivr.net/npm/web-vitals@5.1.0/dist/web-vitals.iife.js"
WEB_VITALS_SRI = "sha384-XzvJjaKAqaeJA5Awe0vEUYwNycn43heCG+3YEtonBl3fCbYs2vTV3Wk+d5NGANcr"
RUM_SNIPPET = (
    f"<script {RUM_MARKER}>(function(w,d){{"
    "if(w.__rumOff||w.__rum)return;w.__rum=1;"
    f"var ID='{GA_MEASUREMENT_ID}';"
    "if(typeof w.gtag!=='function'){"
    "w.dataLayer=w.dataLayer||[];w.gtag=function(){w.dataLayer.push(arguments);};"
    "w.gtag('js',new Date());w.gtag('config',ID);"
    "var g=d.createElement('script');g.async=true;"
    "g.src='https://www.googletagmanager.com/gtag/js?id='+ID;d.head.appendChild(g);}"
    "function send(m){w.gtag('event',m.name,{metric_value:m.value,metric_delta:m.delta,"
    "metric_id:m.id,metric_rating:m.rating,rum_path:location.pathname,"
    "rum_device:/^\\/m\\//.test(location.pathname)?'mobile_web':'pc_skin',"
    "non_interaction:true});}"
    "function go(){var s=d.createElement('script');"
    f"s.src='{WEB_VITALS_URL}';s.integrity='{WEB_VITALS_SRI}';"
    "s.crossOrigin='anonymous';s.async=true;"
    "s.onload=function(){var v=w.webVitals;"
    "v.onLCP(send);v.onCLS(send);v.onINP(send);v.onTTFB(send);};"
    "d.head.appendChild(s);}"
    "if(d.readyState==='complete')setTimeout(go,0);"
    "else w.addEventListener('load',function(){setTimeout(go,0);});"
    "})(window,document);</script>"
)


def append_rum_snippet(html_text: str) -> str:
    """본문 맨 끝에 RUM(+모바일 gtag) 블록을 한 번만 붙인다(티스토리 전용, 멱등)."""
    if not html_text or RUM_MARKER in html_text:
        return html_text
    return f"{html_text}\n{RUM_SNIPPET}"
