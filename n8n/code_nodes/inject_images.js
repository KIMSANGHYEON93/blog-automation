/**
 * Inject Images — Mermaid 다이어그램 → kroki.io URL + Unsplash Hero/섹션 이미지 + 썸네일
 * Mode: runOnceForEachItem
 * Parse JSON Response와 Validate Structure 사이에 배치
 * 입력: 파싱된 JSON (content 필드 포함)
 * 출력: [MERMAID]→kroki.io <img> URL 변환된 content + <!-- IMAGE: -->→Unsplash <figure>
 *       + Hero 이미지 + thumbnail_url + image_injection 메타데이터
 *
 * LLM은 [MERMAID]...[/MERMAID] 커스텀 마커로 다이어그램을 생성한다.
 * (JSON 안의 ```가 fence 탐지를 깨뜨리고 Gemini 응답 truncation을 유발하는 것을 방지)
 * SVG를 직접 삽입하지 않고 kroki.io GET URL을 사용하여 Google Sheets 50K 셀 제한을 회피한다.
 * 다이어그램당 URL ~200자 vs 인라인 SVG ~10,000자+
 *
 * <!-- IMAGE: keyword --> 마커는 LLM이 콘텐츠 맥락에 맞게 생성하며,
 * Unsplash API로 검색하여 <figure> 태그로 치환한다.
 */

const zlib = require('zlib');

const MAX_SECTION_IMAGES = 2;

// kroki 다이어그램 크기 — 실제 SVG를 받아 viewBox로 width/height를 넣는다(#28, CLS 방지)
const DIAGRAM_MAX_W = 800;
// 좁은 다이어그램은 글자가 작아 읽기 어려워 비율을 유지한 채 폭 480으로 키운다(사용자 결정 11/30)
const DIAGRAM_MIN_W = 480;
// 극단 비율 viewBox 방어 — 높이는 이 범위로 자른다
const DIAGRAM_MIN_H = 40;
const DIAGRAM_MAX_H = 4000;
const KROKI_TIMEOUT_MS = 5000;

// Hero 이미지 변형 — Unsplash(imgix) raw URL에 폭·품질·포맷을 붙여 만든다(#28, 모바일 LCP)
const HERO_DISPLAY_W = 800;
// 1080w는 webp q70이 원래 jpg(regular, q80)보다 커지는 사진이 있어(11/30 실측 7건 중 1건) regular를 그대로 쓴다
const HERO_WEBP_WIDTHS = [400, 600, 800];
const HERO_QUALITY = 70;
const HERO_SIZES = '(max-width: 768px) 100vw, 800px';

/**
 * IT 기술 키워드 → Unsplash 검색 친화 키워드 매핑
 * thumbnail/hero 검색용으로 유지
 */
const KEYWORD_BROADENING = {
  terraform: 'cloud infrastructure automation',
  ansible: 'server automation terminal',
  jenkins: 'software development pipeline',
  kubernetes: 'cloud container technology',
  docker: 'container technology server',
  'ci/cd': 'software deployment automation',
  cicd: 'software deployment automation',
  ssl: 'cybersecurity encryption lock',
  tls: 'cybersecurity encryption lock',
  siem: 'cybersecurity monitoring dashboard',
  splunk: 'data analytics dashboard',
  elk: 'data analytics search',
  prometheus: 'server monitoring dashboard',
  grafana: 'monitoring dashboard visualization',
  dns: 'network technology server',
  vpn: 'network security connection',
  saml: 'authentication security login',
  oauth: 'authentication security login',
  iam: 'identity access management security',
  mfa: 'two factor authentication security',
  'sd-wan': 'network infrastructure',
  microservice: 'software architecture diagram',
  'zero trust': 'cybersecurity network',
  iac: 'infrastructure as code automation',
};

/**
 * Unsplash API에서 이미지 검색
 * @param {string} keyword - 검색 키워드
 * @param {Set<string>} usedIds - 같은 글 내 사진 중복 방지용 ID Set
 * @returns {object|null} { id, thumb, url, photographer, photographerUrl }
 */
async function searchUnsplash(keyword, usedIds, UNSPLASH_KEY, helpers) {
  if (!UNSPLASH_KEY) return null;

  try {
    const data = await helpers.httpRequest({
      method: 'GET',
      url: 'https://api.unsplash.com/search/photos',
      qs: {
        query: keyword,
        orientation: 'landscape',
        per_page: '10',
        client_id: UNSPLASH_KEY,
      },
    });
    if (!data.results || data.results.length === 0) return null;

    // usedIds에 없는 사진 중 랜덤 선택
    const available = data.results.filter(p => !usedIds.has(p.id));
    if (available.length === 0) return null;

    const idx = Math.floor(Math.random() * Math.min(available.length, 6));
    const photo = available[idx];

    // 원본 비율 계산 (CLS 방지용 width/height)
    const origW = photo.width || 1080;
    const origH = photo.height || 720;

    return {
      id: photo.id,
      thumb: photo.urls.small,        // 400w (thumbnail/OG)
      small: photo.urls.small,         // 400w (섹션 이미지)
      url: photo.urls.regular,         // 1080w (raw가 없을 때 hero 이미지)
      raw: photo.urls.raw || '',       // imgix 원본 — hero 변형(w·q·fm)을 여기서 만든다
      width: origW,
      height: origH,
      photographer: photo.user.name || 'Unknown',
      photographerUrl: photo.user.links?.html || 'https://unsplash.com',
    };
  } catch (e) {
    return null;
  }
}

/**
 * Unsplash raw URL에 폭·품질·webp 파라미터를 붙인 변형 URL
 * @param {string} raw - photo.urls.raw (이미 ?ixid=... 쿼리가 있음)
 * @param {number} w - 픽셀 폭
 * @returns {string}
 */
function heroVariantUrl(raw, w) {
  const sep = raw.includes('?') ? '&' : '?';
  return `${raw}${sep}w=${w}&q=${HERO_QUALITY}&fm=webp&fit=max`;
}

/**
 * Unsplash 이미지를 <figure> 태그로 생성
 * @param {object} photo - searchUnsplash 반환값
 * @param {string} altText - alt 속성 텍스트
 * @param {boolean} isHero - Hero 이미지 여부 (fetchpriority="high")
 * @returns {string} <figure> HTML
 */
function unsplashFigureTag(photo, altText, isHero) {
  const safeAlt = altText.replace(/"/g, '&quot;');
  const priority = isHero ? ' fetchpriority="high"' : ' loading="lazy"';
  // CLS 방지: 표시 크기 기준 width/height 명시
  const displayW = isHero ? HERO_DISPLAY_W : 400;
  const displayH = Math.round(displayW * (photo.height / photo.width));
  let imgUrl = photo.small; // Section: 400w (small)
  let srcset = '';
  if (isHero && photo.raw) {
    // Hero: webp q70 400·600·800w + regular 1080w — 모바일은 작은 변형을 고르고,
    // 데스크톱 고해상도 화면은 예전과 같은 regular 1080w를 받는다
    imgUrl = heroVariantUrl(photo.raw, HERO_DISPLAY_W);
    const webp = HERO_WEBP_WIDTHS.map((w) => `${heroVariantUrl(photo.raw, w)} ${w}w`);
    srcset = ` srcset="${[...webp, `${photo.url} 1080w`].join(', ')}" sizes="${HERO_SIZES}"`;
  } else if (isHero) {
    // raw가 없으면 예전 방식(small 400w + regular 1080w)
    imgUrl = photo.url;
    srcset = ` srcset="${photo.small} 400w, ${photo.url} 1080w" sizes="${HERO_SIZES}"`;
  }
  return (
    `<figure style="max-width:100%;border-radius:8px;margin:24px 0;">` +
    `<img src="${imgUrl}" alt="${safeAlt}"${priority} decoding="async"` +
    ` width="${displayW}" height="${displayH}"${srcset}` +
    ` style="max-width:100%;height:auto;border-radius:8px;" />` +
    `<!-- Photo by ${photo.photographer} on Unsplash -->` +
    `</figure>`
  );
}

/**
 * 제목에서 Unsplash 검색용 키워드 후보 배열 생성 (hero/thumbnail용)
 */
function extractThumbnailKeywords(title) {
  const candidates = [];

  const titleEng = title.match(/[A-Za-z0-9][\w./-]*/g) || [];
  if (titleEng.length > 0) {
    candidates.push(titleEng.join(' '));
  }

  const lowerTitle = title.toLowerCase();
  for (const [tech, broad] of Object.entries(KEYWORD_BROADENING)) {
    if (lowerTitle.includes(tech)) {
      candidates.push(broad);
      break;
    }
  }

  candidates.push('technology software development');
  return candidates;
}

/**
 * Mermaid 코드를 kroki.io GET URL로 변환
 * deflate 압축 + base64url 인코딩 → https://kroki.io/mermaid/svg/{encoded}
 * Google Sheets 50K 제한 회피를 위해 SVG 임베딩 대신 URL 참조 사용
 * @param {string} code - Mermaid 코드 (``` 제외)
 * @returns {string|null} kroki.io URL 또는 null
 */
function mermaidToKrokiUrl(code) {
  try {
    const deflated = zlib.deflateSync(Buffer.from(code, 'utf-8'));
    const encoded = deflated.toString('base64url');
    return `https://kroki.io/mermaid/svg/${encoded}`;
  } catch (e) {
    return null;
  }
}

/**
 * SVG 문서의 루트 <svg> 태그에서 크기를 읽는다. viewBox를 먼저, 없으면 숫자 width/height를 쓴다
 * (mermaid SVG는 width="100%"에 viewBox로 실제 크기를 준다)
 * @param {string} svg - SVG 문서
 * @returns {{width:number, height:number}|null}
 */
function parseSvgSize(svg) {
  if (typeof svg !== 'string') return null;
  const tag = svg.match(/<svg\b[^>]*>/i);
  if (!tag) return null;
  const attr = (name) => {
    const m = tag[0].match(new RegExp(`\\s${name}\\s*=\\s*["']([^"']*)["']`, 'i'));
    return m ? m[1].trim() : null;
  };
  const valid = (w, h) => Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0;
  const vb = attr('viewBox');
  if (vb) {
    const parts = vb.split(/[\s,]+/).map(Number);
    if (parts.length === 4 && valid(parts[2], parts[3])) return { width: parts[2], height: parts[3] };
  }
  const px = (v) => (v && /^\d+(\.\d+)?(px)?$/i.test(v) ? parseFloat(v) : NaN);
  const w = px(attr('width'));
  const h = px(attr('height'));
  return valid(w, h) ? { width: w, height: h } : null;
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/**
 * 실제 크기를 표시 크기로 바꾼다: 폭은 480~800, 높이는 비율대로 하되 40~4000으로 자른다
 * @param {{width:number, height:number}} size
 * @returns {{width:number, height:number}}
 */
function diagramDisplaySize(size) {
  const width = Math.round(clamp(size.width, DIAGRAM_MIN_W, DIAGRAM_MAX_W));
  const height = Math.round(clamp(width * (size.height / size.width), DIAGRAM_MIN_H, DIAGRAM_MAX_H));
  return { width, height };
}

/**
 * 다이어그램 줄 수로 높이를 짐작한다 — kroki 응답을 못 받았을 때의 폴백
 * @param {string} code
 * @returns {{width:number, height:number}}
 */
function estimateDiagramSize(code) {
  const lines = code.split('\n').length;
  return { width: DIAGRAM_MAX_W, height: Math.max(300, Math.min(lines * 40, 600)) };
}

/**
 * kroki SVG를 GET해 실제 크기를 얻는다. 실패·시간 초과·해석 불가면 null (발행 흐름을 막지 않는다)
 * @param {string} url - kroki.io SVG URL (이 노드가 만든 주소)
 * @param {(opts:object)=>Promise<any>} request - helpers.httpRequest
 * @param {number} [guardMs] - request의 timeout과 별개인 자체 시간 제한(응답이 끝내 안 와도 폴백)
 * @returns {Promise<{width:number, height:number}|null>}
 */
async function fetchSvgSize(url, request, guardMs = KROKI_TIMEOUT_MS) {
  let timer;
  const guard = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('kroki 응답 시간 초과')), guardMs);
  });
  try {
    const body = await Promise.race([
      request({ method: 'GET', url, timeout: KROKI_TIMEOUT_MS, json: false }),
      guard,
    ]);
    const text = typeof body === 'string' ? body
      : Buffer.isBuffer(body) ? body.toString('utf-8')
        : body instanceof ArrayBuffer ? Buffer.from(body).toString('utf-8') : '';
    return parseSvgSize(text);
  } catch (e) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Mermaid 코드를 <img> 태그로 변환 (kroki.io GET URL 참조)
 * @param {string} code - Mermaid 코드
 * @param {string} altText - alt 속성 텍스트
 * @param {(opts:object)=>Promise<any>} [request] - 없으면 SVG를 받지 않고 추정 크기를 쓴다
 * @returns {Promise<{tag:string, sized:boolean}|null>} sized: 실제 SVG 크기를 썼는지
 */
async function mermaidToImgTag(code, altText, request) {
  const url = mermaidToKrokiUrl(code);
  if (!url) return null;
  const safeAlt = altText.replace(/"/g, '&quot;');
  // CLS 방지: 실제 SVG 비율로 width/height를 넣고, 못 받으면 줄 수로 추정한다
  const real = request ? await fetchSvgSize(url, request) : null;
  const { width, height } = real ? diagramDisplaySize(real) : estimateDiagramSize(code);
  const tag = `<img src="${url}" alt="${safeAlt}" width="${width}" height="${height}" loading="lazy" decoding="async" style="max-width:100%;height:auto;margin:16px 0;" />`;
  return { tag, sized: !!real };
}

if (typeof $input === 'undefined') {
  module.exports = {
    heroVariantUrl, unsplashFigureTag, mermaidToKrokiUrl, parseSvgSize, diagramDisplaySize,
    estimateDiagramSize, fetchSvgSize, mermaidToImgTag, injectImages,
  };
  return;
}

/**
 * 노드 본문 — Mermaid → kroki <img>, IMAGE 마커 → Unsplash, Hero + 썸네일
 * @param {object} item - 입력 item.json
 * @param {{UNSPLASH_KEY:string|undefined, helpers:object, request:Function}} deps
 */
async function injectImages(item, { UNSPLASH_KEY, helpers, request }) {
  const content = item.content || '';
  const title = item.title || '';

  // 글 내 Unsplash 이미지 중복 방지용 Set
  const usedPhotoIds = new Set();
  let unsplashApiCalls = 0;

  // === Step 1: [MERMAID]...[/MERMAID] 마커 추출 ===
  // LLM이 JSON 안에서 ```mermaid 대신 [MERMAID]...[/MERMAID] 마커를 사용하도록 지시됨
  // (JSON fence 충돌 및 Gemini 응답 truncation 방지)
  const mermaidRegex = /\[MERMAID\]([\s\S]*?)\[\/MERMAID\]/g;
  const blocks = [];
  let match;

  while ((match = mermaidRegex.exec(content)) !== null) {
    blocks.push({
      full: match[0],
      code: match[1].trim(),
      index: match.index,
    });
  }

  let updatedContent = content;
  let renderedCount = 0;
  let failedCount = 0;
  let sizedCount = 0;

  // === Step 2: 각 [MERMAID] 블록 → kroki.io URL <img> 태그 (역순 치환) ===
  for (let i = blocks.length - 1; i >= 0; i--) {
    const block = blocks[i];
    const firstLine = block.code.split('\n')[0].trim();
    const altText = `Mermaid diagram: ${firstLine}`;
    const img = await mermaidToImgTag(block.code, altText, request);

    if (img) {
      updatedContent =
        updatedContent.substring(0, block.index) +
        '\n' + img.tag + '\n' +
        updatedContent.substring(block.index + block.full.length);
      renderedCount++;
      if (img.sized) sizedCount++;
    } else {
      // URL 생성 실패 시 원본 코드블록 유지 (graceful degradation)
      failedCount++;
    }
  }

  // === Step 3: <!-- IMAGE: keyword --> 마커 → Unsplash <figure> (역순 치환) ===
  const imageMarkerRegex = /<!-- IMAGE:\s*(.+?)\s*-->/g;
  const imageMarkers = [];

  while ((match = imageMarkerRegex.exec(updatedContent)) !== null) {
    imageMarkers.push({
      full: match[0],
      keyword: match[1].trim(),
      index: match.index,
    });
  }

  let sectionImagesInjected = 0;

  for (let i = imageMarkers.length - 1; i >= 0; i--) {
    const marker = imageMarkers[i];

    if (sectionImagesInjected >= MAX_SECTION_IMAGES) {
      // 초과분은 마커만 제거
      updatedContent =
        updatedContent.substring(0, marker.index) +
        updatedContent.substring(marker.index + marker.full.length);
      continue;
    }

    unsplashApiCalls++;
    const photo = await searchUnsplash(marker.keyword, usedPhotoIds, UNSPLASH_KEY, helpers);

    if (photo) {
      usedPhotoIds.add(photo.id);
      const figureTag = unsplashFigureTag(photo, marker.keyword, false);
      updatedContent =
        updatedContent.substring(0, marker.index) +
        '\n' + figureTag + '\n' +
        updatedContent.substring(marker.index + marker.full.length);
      sectionImagesInjected++;
    } else {
      // 실패 시 마커 제거 (graceful degradation)
      updatedContent =
        updatedContent.substring(0, marker.index) +
        updatedContent.substring(marker.index + marker.full.length);
    }
  }

  // === Step 4: Hero 이미지 + thumbnail_url — Unsplash 검색 ===
  let thumbnailUrl = '';
  let hasHeroImage = false;

  if (UNSPLASH_KEY) {
    const keywords = extractThumbnailKeywords(title);
    for (const kw of keywords) {
      unsplashApiCalls++;
      const result = await searchUnsplash(kw, usedPhotoIds, UNSPLASH_KEY, helpers);
      if (result) {
        usedPhotoIds.add(result.id);

        // Hero: 첫 H2 앞에 <figure> 삽입
        const firstH2 = updatedContent.match(/^## /m);
        if (firstH2) {
          const h2Index = updatedContent.indexOf(firstH2[0]);
          const heroFigure = unsplashFigureTag(result, title, true);
          updatedContent =
            updatedContent.substring(0, h2Index) +
            heroFigure + '\n\n' +
            updatedContent.substring(h2Index);
          hasHeroImage = true;
        }

        // Thumbnail: small URL (OG 이미지)
        thumbnailUrl = result.thumb;
        break;
      }
    }
  }

  return {
    json: {
      ...item,
      content: updatedContent,
      thumbnail_url: thumbnailUrl,
      image_injection: {
        method: 'hybrid_mermaid_unsplash',
        mermaid_found: blocks.length,
        mermaid_rendered: renderedCount,
        mermaid_failed: failedCount,
        mermaid_sized: sizedCount,
        section_images_injected: sectionImagesInjected,
        has_hero_image: hasHeroImage,
        unsplash_api_calls: unsplashApiCalls,
        has_unsplash_key: !!UNSPLASH_KEY,
      },
    },
  };
}

const helpers = this.helpers;
return injectImages($input.item.json, {
  UNSPLASH_KEY: $env.UNSPLASH_ACCESS_KEY,
  helpers,
  request: (opts) => helpers.httpRequest(opts),
});
