// Build LLM Request — 검증 호출에만 thinkingLevel low(#18), 생성 호출은 그대로
// 실행: node --test "n8n/code_nodes/tests/*.test.js"
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const llm = require('../build_llm_request.js');

const N8N = path.join(__dirname, '..', '..');

test('검증 호출은 Gemini thinkingLevel low로 보낸다', () => {
  const body = llm.PROVIDERS.gemini.body('sys', 'user', llm.optionsFor('verification'));
  assert.deepEqual(body.generationConfig, {
    maxOutputTokens: 4096, temperature: 0, thinkingConfig: { thinkingLevel: 'low' },
  });
});

test('생성 호출은 thinking 설정 없이 그대로(기본 수준)', () => {
  const body = llm.PROVIDERS.gemini.body('sys', 'user', llm.optionsFor('content_gen'));
  assert.deepEqual(body.generationConfig, { maxOutputTokens: 32768, temperature: 0.7 });
  assert.equal('thinkingConfig' in body.generationConfig, false);
});

test('Claude 요청에는 Gemini 전용 thinkingConfig가 섞이지 않는다', () => {
  const body = llm.PROVIDERS.claude.body('sys', 'user', llm.optionsFor('verification'));
  assert.equal(JSON.stringify(body).includes('thinking'), false);
});

for (const file of ['workflow_complete.json', 'workflow_naver.json']) {
  test(`${file}: Verify·Content Gen 노드가 같은 build_llm_request.js를 쓴다`, () => {
    const wf = JSON.parse(fs.readFileSync(path.join(N8N, file), 'utf8'));
    const src = fs.readFileSync(path.join(__dirname, '..', 'build_llm_request.js'), 'utf8').trim();
    for (const name of ['Build LLM Request (Verify)', 'Build LLM Request (Content Gen)']) {
      const node = wf.nodes.find((n) => n.name === name);
      assert.ok(node, `${name} 없음`);
      assert.equal(node.parameters.jsCode.trim(), src, `${name} jsCode가 원본과 다름`);
    }
  });
}
