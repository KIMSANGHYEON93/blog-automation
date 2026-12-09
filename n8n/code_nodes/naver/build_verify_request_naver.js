/**
 * Build Verify Request (네이버판) — 검증 프롬프트 + 상위 글 + 본문
 * Mode: runOnceForEachItem
 * VERIFY_PROMPT는 scripts/build_naver_workflow.py가 n8n/prompts/prompt_naver_h_verification.md로 채운다.
 */

const VERIFY_PROMPT = /*INJECT:VERIFY_PROMPT*/ 'VERIFY_PROMPT' /*END:VERIFY_PROMPT*/;

// D열 콘텐츠유형 중 검증 프롬프트가 유형별 규칙을 거는 값 — 발행기 photo_policy와 같은 정확히 일치
const TYPED_CONTENT_TYPES = ['템빨'];

function contentTypeLine(contentType) {
  const type = String(contentType || '').trim();
  return TYPED_CONTENT_TYPES.includes(type) ? `\n콘텐츠유형: ${type}` : '';
}

function buildVerifyMessage({ keyword, title, content, topPosts, today, officialDocs, contentType }) {
  const tops = (topPosts || []).map((p, i) => `${i + 1}. ${p.title} — ${p.description}`).join('\n');
  // 기준일·근거가 없으면 검증 LLM이 자기 지식으로 최신 사실을 '없음·미래'로 판정한다(2026-10-14)
  // 유형 줄은 템빨 글에만 붙는다 — 다른 글의 검증 메시지는 그대로 둔다
  return `키워드: ${keyword}${contentTypeLine(contentType)}\n작성 기준일: ${today || ''}`
    + `\n\n## 네이버 검색 상위 글\n${tops || '(없음)'}`
    + `\n\n## 근거 자료 (공식 문서 발췌)\n${officialDocs || '(없음)'}`
    + `\n\n## 검증할 글\n제목: ${title}\n본문:\n${content}`;
}

if (typeof $input === 'undefined') {
  module.exports = { VERIFY_PROMPT, TYPED_CONTENT_TYPES, buildVerifyMessage };
  return;
}

const item = $input.item.json;
return {
  json: {
    ...item,
    system_prompt: VERIFY_PROMPT,
    user_message: buildVerifyMessage({
      keyword: $('Route Prompt (A/B/C)').item.json.keyword || '',
      title: item.title || '',
      content: item.content || '',
      topPosts: $('Parse SERP Data').item.json.top_posts || [],
      today: new Date().toISOString().slice(0, 10),
      officialDocs: $('Fetch Official Docs').item.json.official_docs_text || '',
      contentType: $('Route Prompt (A/B/C)').item.json.category || '',  // 시트 D열
    }),
    _llm_purpose: 'verification',
  },
};
