"""#44 RUM(+모바일 gtag) 블록: 붙이는 위치·멱등·네이버 제외, 그리고 스크립트 동작(node로 실행)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from src.infrastructure.browser.html_transformer import (
    GA_MEASUREMENT_ID,
    RUM_MARKER,
    RUM_SNIPPET,
    WEB_VITALS_SRI,
    WEB_VITALS_URL,
    append_rum_snippet,
)
from src.infrastructure.browser.naver.content import build_naver_html
from src.infrastructure.browser.tistory_render import render_tistory_html
from tests.unit.infrastructure.test_tistory_render import BODY, sample_post

SCRIPT_BODY = re.fullmatch(r"<script [^>]*>(.*)</script>", RUM_SNIPPET, re.S).group(1)


def test_티스토리_렌더_결과는_RUM_블록_하나로_끝난다():
    html = render_tistory_html(sample_post(), "kimsanghyeon", "")
    assert html.endswith("\n" + RUM_SNIPPET)
    assert html.count(RUM_MARKER) == 1


def test_RUM_블록은_두_번_붙지_않고_빈_본문은_그대로다():
    once = append_rum_snippet("<p>본문</p>")
    assert once == "<p>본문</p>\n" + RUM_SNIPPET
    assert append_rum_snippet(once) == once
    assert append_rum_snippet("") == ""


def test_네이버_본문에는_RUM_블록이_없다():
    html = build_naver_html(BODY)
    assert RUM_MARKER not in html and "<script" not in html


def test_web_vitals는_버전과_SRI가_고정이다():
    assert "web-vitals@5.1.0/" in WEB_VITALS_URL
    assert f"s.integrity='{WEB_VITALS_SRI}'" in SCRIPT_BODY
    assert re.fullmatch(r"sha384-[A-Za-z0-9+/]{64}", WEB_VITALS_SRI)


def test_스크립트_안에는_엔티티로_바뀔_문자가_없다():
    # 티스토리·HTML 처리기가 '<' '>' '&'를 엔티티로 바꾸면 스크립트가 깨진다
    # — #44(718)에서 그대로 남은 문자만 쓴다
    assert not set("<>&") & set(SCRIPT_BODY)
    assert RUM_SNIPPET.count("</script>") == 1


# gtag가 이벤트 매개변수에서 가로채 ep.* 로 보내지 않는 이름(gtag 설정 필드). 실측(#9, 2026-12-04):
# page_path:'/m/PPX' → dp=/m/PPX(ep.page_path 없음), rum_path → ep.rum_path.
# GA4 맞춤 차원은 ep.* 만 받는다.
GTAG_FIELDS = ("page_path", "page_location", "page_title", "page_referrer", "page_hostname",
               "user_id", "send_to", "send_page_view", "language", "screen_resolution")


def test_이벤트_매개변수에는_gtag가_가로채는_이름이_없다():
    params = re.search(r"w\.gtag\('event',m\.name,\{(.*?)\}\);", SCRIPT_BODY).group(1)
    names = re.findall(r"(?:^|,)([a-z_]+):", params)
    assert names[:4] == ["metric_value", "metric_delta", "metric_id", "metric_rating"]
    assert "rum_path" in names and not set(names) & set(GTAG_FIELDS)


# --- 스크립트 동작: node에서 가짜 window/document로 실행 -----------------------------------

NODE = shutil.which("node")
HARNESS = r"""
const src = process.argv[1]; const cfg = JSON.parse(process.argv[2]);
const appended = []; const listeners = {};
const document = { readyState: cfg.readyState, head: { appendChild: (el) => appended.push(el) },
  createElement: (tag) => ({ tag }) };
const window = { addEventListener: (ev, fn) => { listeners[ev] = fn; } };
if (cfg.skinGtag) {  // 데스크톱: 스킨 head가 본문보다 먼저 gtag를 정의하고 config한 상태
  window.dataLayer = [];
  window.gtag = function () { window.dataLayer.push(arguments); };
  window.gtag('js', new Date()); window.gtag('config', 'G-4Y6XE181NC');
}
if (cfg.rumOff) window.__rumOff = 1;
const location = { pathname: cfg.path };
const timers = []; const setTimeout = (fn) => timers.push(fn);
const run = new Function('window', 'document', 'location', 'setTimeout', src);
for (let i = 0; i < cfg.times; i++) run(window, document, location, setTimeout);
if (listeners.load) listeners.load();
timers.splice(0).forEach((fn) => fn());
const wv = appended.find((el) => el.src && el.src.includes('web-vitals'));
if (wv && wv.onload) {
  window.webVitals = {};
  for (const n of ['LCP', 'CLS', 'INP', 'TTFB']) {
    window.webVitals['on' + n] = (cb) =>
      cb({ name: n, value: 1, delta: 1, id: 'v5-x', rating: 'good' });
  }
  wv.onload();
}
const dl = (window.dataLayer || [])
  .map((a) => Array.from(a).map((x) => (x instanceof Date ? 'DATE' : x)));
console.log(JSON.stringify({ srcs: appended.map((el) => el.src),
  integrity: wv ? wv.integrity : null, crossOrigin: wv ? wv.crossOrigin : null, dl }));
"""


def _run(path: str, skin_gtag: bool, times: int = 1, rum_off: bool = False,
         ready: str = "loading") -> dict:
    cfg = {"path": path, "skinGtag": skin_gtag, "times": times, "rumOff": rum_off,
           "readyState": ready}
    out = subprocess.run([NODE, "-e", HARNESS, SCRIPT_BODY, json.dumps(cfg)],
                         capture_output=True, text=True, timeout=20, check=True)
    return json.loads(out.stdout)


def _configs(r: dict) -> list:
    return [c for c in r["dl"] if c[0] == "config"]


def _events(r: dict) -> list:
    return [c for c in r["dl"] if c[0] == "event"]


needs_node = pytest.mark.skipif(NODE is None, reason="node 없음")


@needs_node
def test_데스크톱은_스킨_gtag를_쓰고_gtag를_다시_부르거나_config하지_않는다():
    r = _run("/717", skin_gtag=True)
    assert not any("googletagmanager" in (s or "") for s in r["srcs"])
    assert len(_configs(r)) == 1  # 스킨의 config 1회뿐 → page_view 1회
    assert [e[1] for e in _events(r)] == ["LCP", "CLS", "INP", "TTFB"]
    assert all(e[2]["rum_device"] == "pc_skin" for e in _events(r))


@needs_node
def test_모바일은_gtag가_없으면_한_번만_불러_config한다():
    r = _run("/m/717", skin_gtag=False)
    gtm = [s for s in r["srcs"] if "googletagmanager" in (s or "")]
    assert gtm == [f"https://www.googletagmanager.com/gtag/js?id={GA_MEASUREMENT_ID}"]
    assert _configs(r) == [["config", GA_MEASUREMENT_ID]]  # 기본 설정(쿠키 옵션 없음)
    assert r["dl"][0] == ["js", "DATE"]
    ev = _events(r)
    assert [e[1] for e in ev] == ["LCP", "CLS", "INP", "TTFB"]
    assert ev[0][2] == {"metric_value": 1, "metric_delta": 1, "metric_id": "v5-x",
                        "metric_rating": "good", "rum_path": "/m/717",
                        "rum_device": "mobile_web", "non_interaction": True}


@needs_node
def test_web_vitals는_load_뒤에_SRI와_함께_한_번_불러온다():
    r = _run("/m/717", skin_gtag=False)
    assert [s for s in r["srcs"] if "web-vitals" in (s or "")] == [WEB_VITALS_URL]
    assert r["integrity"] == WEB_VITALS_SRI and r["crossOrigin"] == "anonymous"


@needs_node
def test_같은_페이지에서_두_번_실행돼도_한_번만_동작한다():
    r = _run("/m/717", skin_gtag=False, times=2)
    assert len(_configs(r)) == 1
    assert len([s for s in r["srcs"] if "web-vitals" in (s or "")]) == 1
    assert len(_events(r)) == 4


@needs_node
def test_rumOff가_켜져_있으면_아무것도_하지_않는다():
    r = _run("/m/717", skin_gtag=False, rum_off=True)
    assert r["srcs"] == [] and r["dl"] == []


@needs_node
def test_이미_load가_끝난_뒤_실행돼도_web_vitals를_불러온다():
    r = _run("/717", skin_gtag=True, ready="complete")
    assert [s for s in r["srcs"] if "web-vitals" in (s or "")] == [WEB_VITALS_URL]
