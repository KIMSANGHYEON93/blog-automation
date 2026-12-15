"""발행 HTML의 반응형 + 성능 최적화 모듈.

BeautifulSoup을 활용한 순수 함수 — 외부 상태 없음.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag


def optimize_html(html: str) -> str:
    """발행 HTML의 반응형 + 성능 최적화.

    적용 항목:
    - <img>: decoding="async", 두 번째부터 loading="lazy"
    - <img>: 본문 맨 앞 이미지만 fetchpriority="high"(#13)
    - <img>: width/height 미지정 시 max-width:100% 스타일
    - <iframe>: loading="lazy"
    - 외부 오리진: rel="dns-prefetch" 힌트(preconnect·preload는 만들지 않는다, #13)
    - viewport 메타 태그 미포함 시 주입
    """
    soup = BeautifulSoup(html, "html.parser")

    # 1. <img> 최적화 — 첫 번째 이미지는 첫 화면일 수 있어 lazy를 붙이지 않는다
    all_imgs = soup.find_all("img")
    lead_img = _leading_image(soup)
    for idx, img in enumerate(all_imgs):
        if idx == 0:
            if img.get("loading") == "lazy":
                del img["loading"]
            if img is lead_img:
                img["fetchpriority"] = "high"
        elif not img.get("loading"):
            img["loading"] = "lazy"
        if not img.get("decoding"):
            img["decoding"] = "async"
        if not img.get("width") and not img.get("height"):
            existing_style = str(img.get("style", ""))
            if "max-width" not in existing_style:
                new_style = "max-width:100%;height:auto"
                if existing_style:
                    new_style = existing_style.rstrip(";") + ";" + new_style
                img["style"] = new_style

    # 2. <iframe> 최적화
    for iframe in soup.find_all("iframe"):
        if not iframe.get("loading"):
            iframe["loading"] = "lazy"

    # 3. 외부 오리진 dns-prefetch 힌트
    _add_dns_prefetch_hints(soup)

    # 4. viewport 메타 태그 주입
    _ensure_viewport(soup)

    # 5. <figure> 반응형
    for figure in soup.find_all("figure"):
        existing_style = str(figure.get("style", ""))
        if "max-width" not in existing_style:
            new_style = "max-width:100%;margin-left:auto;margin-right:auto"
            if existing_style:
                new_style = existing_style.rstrip(";") + ";" + new_style
            figure["style"] = new_style

    return str(soup)


# 본문 이미지·다이어그램이 쓰는 오리진. 첫 화면 밖에 있는 경우가 대부분이라
# preconnect(연결까지 미리 엶) 대신 dns-prefetch만 건다 — 첫 페인트 구간의
# 연결·대역폭을 제목·CSS와 다투지 않게 한다(#13, backups/lcp13/REPORT_13.md).
_DNS_PREFETCH_DOMAINS = [
    "https://kroki.io",
    "https://images.unsplash.com",
]

# 본문 맨 앞 판정에서 건너뛰는 태그: 화면에 그려지지 않거나(style 등) 제목(h1)이다
_SKIP_LEADING_TAGS = frozenset({"head", "meta", "link", "style", "script", "h1"})


def _leading_image(soup: BeautifulSoup) -> Tag | None:
    """본문 첫 블록(앞쪽 h1·style 등 제외)에 든 첫 이미지. 없으면 None.

    모바일(/m/) LCP는 제목 텍스트라서 그 아래 이미지에 높은 우선순위를 주면
    첫 페인트와 대역폭을 다툰다. 맨 앞 이미지(히어로)만 LCP 후보로 본다.
    """
    return _first_block_image(soup.body or soup)


def _first_block_image(container: Tag | BeautifulSoup) -> Tag | None:
    """container의 첫 의미 있는 자식이 이미지이거나, 그 자식 안에서 다시 그럴 때만 이미지.

    래퍼(div·section·figure·p 등)는 안으로 내려가 같은 규칙을 적용한다(#19) —
    `<div><p>요약</p><p><img></p></div>`처럼 깊은 곳의 이미지는 맨 앞이 아니다.
    맨 앞 텍스트·HTML 주석은 이미지가 아니므로 None.
    """
    for node in container.children:
        if not isinstance(node, Tag):
            if str(node).strip():
                return None  # 맨 앞이 텍스트나 주석
            continue
        if node.name in _SKIP_LEADING_TAGS:
            continue
        if node.name == "img":
            return node
        return _first_block_image(node)
    return None


def _get_or_create_head(soup: BeautifulSoup) -> Tag:
    head = soup.find("head")
    if isinstance(head, Tag):
        return head
    new_head = soup.new_tag("head")
    if soup.html:
        soup.html.insert(0, new_head)
    else:
        soup.insert(0, new_head)
    return new_head


def _add_dns_prefetch_hints(soup: BeautifulSoup) -> None:
    """외부 오리진에 rel="dns-prefetch" 추가. preconnect는 새로 만들지 않는다."""
    domains: list[str] = []
    for link in soup.find_all("link", href=True):
        parsed = urlparse(str(link["href"]))
        if parsed.scheme in ("http", "https") and parsed.netloc:
            domain = f"{parsed.scheme}://{parsed.netloc}"
            if domain not in domains:
                domains.append(domain)
    for domain in _DNS_PREFETCH_DOMAINS:
        if domain not in domains:
            domains.append(domain)

    # 이미 dns-prefetch·preconnect가 걸린 오리진은 건너뛴다
    hinted: set[str] = set()
    for link in soup.find_all("link", rel=["dns-prefetch", "preconnect"]):
        if link.get("href"):
            hinted.add(str(link["href"]).rstrip("/"))

    missing = [d for d in domains if d not in hinted]
    if not missing:
        return
    head = _get_or_create_head(soup)
    for domain in reversed(missing):
        head.insert(0, soup.new_tag("link", rel="dns-prefetch", href=domain))


def _ensure_viewport(soup: BeautifulSoup) -> None:
    """viewport 메타 태그가 없으면 주입."""
    viewport = soup.find("meta", attrs={"name": "viewport"})
    if viewport:
        return

    head = _get_or_create_head(soup)
    meta = soup.new_tag(
        "meta",
        attrs={
            "name": "viewport",
            "content": "width=device-width, initial-scale=1",
        },
    )
    head.insert(0, meta)


def validate_responsive(html: str) -> list[str]:
    """반응형 관련 문제점 목록 반환 (빈 리스트 = 정상).

    검증 항목:
    - viewport 메타 태그 존재 여부
    - <img> 태그에 loading="lazy" 존재 여부
    - 고정 width px 사용 여부 (인라인 스타일)
    """
    issues: list[str] = []
    soup = BeautifulSoup(html, "html.parser")

    # 1. viewport 메타 태그 검증
    if not soup.find("meta", attrs={"name": "viewport"}):
        issues.append("viewport 메타 태그가 없습니다")

    # 2. img lazy loading 검증 (첫 번째 이미지는 LCP candidate이므로 제외)
    all_imgs = soup.find_all("img")
    for idx, img in enumerate(all_imgs):
        if idx == 0:
            continue  # LCP candidate — lazy loading 불필요
        if img.get("loading") != "lazy":
            issues.append(f"img 태그에 loading='lazy'가 없습니다: {img.get('src', '?')}")

    # 3. 고정 width px 인라인 스타일 검증
    fixed_width_pattern = re.compile(r"width\s*:\s*\d+px")
    for tag in soup.find_all(style=True):
        if fixed_width_pattern.search(str(tag["style"])):
            issues.append(f"고정 width px 스타일 감지: {tag.name}")

    return issues
