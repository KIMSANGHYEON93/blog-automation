// 검증 파서 회귀 테스트 — 누락·잘못된 타입·범위 밖 점수를 통과로 처리하지 않는다
// 실행: node --test "n8n/code_nodes/tests/*.test.js"
const test = require('node:test');
const assert = require('node:assert/strict');

const tistory = require('../parse_verification.js');
const naver = require('../naver/parse_verification_naver.js');

const TISTORY_ALL_TRUE = {
  is_accurate: true, is_logical: true, is_complete: true, is_useful: true, is_in_depth: true,
  quality_score: 85, reason: 'ok',
};
const NAVER_OK_CTX = { structurePassed: true, structureIssues: [], searchOk: true };
const NAVER_ALL_TRUE = {
  ...TISTORY_ALL_TRUE,
  no_fabricated_experience: true, natural_keyword_use: true, has_unique_info: true, mobile_readable: true,
};

test('티스토리: 모든 항목이 명시적 true이고 점수가 70 이상이면 통과', () => {
  const v = tistory.judgeVerification(TISTORY_ALL_TRUE);
  assert.equal(v.passed, true);
  assert.equal(v.quality_score, 85);
});

test('티스토리: 신규 항목 누락을 true로 채우지 않는다 (is_accurate·is_logical·quality_score만 있는 응답)', () => {
  const v = tistory.judgeVerification({ is_accurate: true, is_logical: true, quality_score: 80 });
  assert.equal(v.passed, false);
  assert.equal(v.is_complete, null);
  assert.equal(v.is_useful, null);
  assert.equal(v.is_in_depth, null);
  assert.match(v.reason, /is_complete/);
  assert.match(v.reason, /누락/);
});

test('티스토리: 문자열 "true"는 boolean이 아니다', () => {
  const v = tistory.judgeVerification({ ...TISTORY_ALL_TRUE, is_useful: 'true' });
  assert.equal(v.passed, false);
  assert.equal(v.is_useful, null);
  assert.match(v.reason, /is_useful/);
});

for (const score of [150, -1, 85.5, '85', null, undefined, NaN]) {
  test(`티스토리: 비정상 점수 ${String(score)}는 검수필요`, () => {
    const v = tistory.judgeVerification({ ...TISTORY_ALL_TRUE, quality_score: score });
    assert.equal(v.passed, false);
    assert.match(v.reason, /quality_score/);
  });
}

test('티스토리: 명시적 false 항목은 미통과 사유에 남는다', () => {
  const v = tistory.judgeVerification({ ...TISTORY_ALL_TRUE, is_in_depth: false });
  assert.equal(v.passed, false);
  assert.equal(v.is_in_depth, false);
  assert.match(v.reason, /is_in_depth/);
});

test('티스토리: 70점 미만은 미통과', () => {
  const v = tistory.judgeVerification({ ...TISTORY_ALL_TRUE, quality_score: 69 });
  assert.equal(v.passed, false);
});

test('티스토리: LLM JSON 파서는 후행 쉼표를 복구한다', () => {
  const r = tistory.parseLlmJson('결과:\n{"quality_score": 80, "reason": "ok",}\n끝');
  assert.equal(r.quality_score, 80);
});

test('스키마: 네이버 기본 항목은 티스토리 필수 항목과 같다', () => {
  assert.deepEqual(naver.BASE_CHECKS, tistory.REQUIRED_CHECKS);
});

test('네이버: 범위 밖 점수(150)는 통과하지 못한다', () => {
  const v = naver.judgeNaver({ ...NAVER_ALL_TRUE, quality_score: 150 }, NAVER_OK_CTX);
  assert.equal(v.passed, false);
  assert.match(v.reason, /quality_score/);
});

test('네이버: 문자열 점수·소수 점수는 통과하지 못한다', () => {
  for (const score of ['90', 90.5]) {
    const v = naver.judgeNaver({ ...NAVER_ALL_TRUE, quality_score: score }, NAVER_OK_CTX);
    assert.equal(v.passed, false, String(score));
  }
});

test('네이버: 누락·잘못된 타입 항목은 null로 남기고 사유에 형식 오류를 적는다', () => {
  const { mobile_readable: _omit, ...missing } = NAVER_ALL_TRUE;
  const v = naver.judgeNaver({ ...missing, has_unique_info: 'yes' }, NAVER_OK_CTX);
  assert.equal(v.passed, false);
  assert.equal(v.mobile_readable, null);
  assert.equal(v.has_unique_info, null);
  assert.match(v.reason, /누락/);
  assert.match(v.reason, /mobile_readable/);
});

test('네이버: 모두 정상이면 통과', () => {
  const v = naver.judgeNaver(NAVER_ALL_TRUE, NAVER_OK_CTX);
  assert.equal(v.passed, true);
  assert.equal(v.mobile_readable, true);
});

test('티스토리: 틀렸다고 본 문장 목록을 판정 결과에 남긴다', () => {
  const v = tistory.judgeVerification({ ...TISTORY_ALL_TRUE, inaccurate_claims: ['x'] });
  assert.deepEqual(v.inaccurate_claims, ['x']);
  assert.deepEqual(tistory.judgeVerification(TISTORY_ALL_TRUE).inaccurate_claims, []);
});

test('티스토리: 검증 메시지에 작성 기준일과 공식 문서가 들어간다', () => {
  const req = require('../build_verify_request.js');
  const msg = req.buildVerifyMessage({ title: 'T', content: 'C', today: '2026-10-14', officialDocs: '공식' });
  assert.match(msg, /작성 기준일: 2026-10-14/);
  assert.match(msg, /## 근거 자료[\s\S]*공식/);
  assert.match(req.SYSTEM_PROMPT, /inaccurate_claims/);
});

for (const file of ['workflow_complete.json', 'workflow_naver.json']) {
  test(file + ': IF v2는 불리언 true만 발행대기로 보내고 나머지는 검수필요로 보낸다', () => {
    const workflow = require('../../' + file);
    const node = workflow.nodes.find(n => n.name === 'Verification Passed?');
    assert.equal(node.type, 'n8n-nodes-base.if');
    assert.equal(node.typeVersion, 2);
    const filter = node.parameters.conditions;
    assert.ok(!('boolean' in filter));
    assert.equal(filter.combinator, 'and');
    assert.equal(filter.conditions.length, 1);
    const [rule] = filter.conditions;
    assert.deepEqual(rule.operator, { type: 'boolean', operation: 'equals' });
    assert.equal(rule.rightValue, true);
    const evaluate = new Function('$json', 'return ' + rule.leftValue.slice(3, -2));
    const outputs = workflow.connections[node.name].main;
    for (const passed of [true, false, undefined, null, 'true', 'false', 1, 0]) {
      const verification = passed === undefined ? {} : { passed };
      const left = evaluate({ verification });
      assert.equal(typeof left, 'boolean');
      const branch = left === rule.rightValue ? 0 : 1;
      const status = passed === true ? '발행대기' : '검수필요';
      const target = 'Sheets Update (' + status + ')';
      assert.deepEqual(outputs[branch].map(link => link.node), [target]);
      assert.equal(workflow.nodes.find(n => n.name === target).parameters.columns.value.상태, status);
    }
    assert.equal(evaluate({}), false);
  });
}

for (const file of ['workflow_complete.json', 'workflow_naver.json']) {
  const wf = require('../../' + file);
  const params = name => wf.nodes.find(n => n.name === name).parameters;
  const review = params('Sheets Update (검수필요)').columns.value;

  test(file + ': 검수필요도 발행대기와 같은 초안 열과 식을 쓴다', () => {
    const pending = params('Sheets Update (발행대기)').columns.value;
    assert.deepEqual(review, {
      ...pending,
      상태: '검수필요',
      에러메시지: "={{ $('Parse Verification Result').item.json.verification.reason || '검증 실패' }}",
    });
  });

  test(file + ': 깨진 검증 응답도 이전 초안 대신 현재 초안과 실패 사유를 저장한다', () => {
    const data = {
      'Sheets Read (Status=대기)': { row_number: 403 },
      'Parse JSON Response': {
        title: '새 제목', meta_description: '새 설명', tags: ['새 태그'],
        faq_schema: [], internal_link_keywords: [], url_slug: 'new', category: 'IT',
      },
      'URL Validation': { content: '새 본문', references: ['https://example.org'], url_validation: { summary: 'OK' } },
      'Inject Images': { thumbnail_url: 'thumbnail' },
      'Route Prompt (A/B/C)': { prompt_type: 'B' },
      'Apply Research': { research_note: '조사' },
      'Validate Structure': { structure_validation: { passed: true } },
      'Parse SERP Data': { search_ok: true },
    };
    const $ = name => ({ item: { json: data[name] } });
    const parse = new Function('$input', '$', params('Parse Verification Result').jsCode);
    data['Parse Verification Result'] = parse({ item: { json: { text: '{broken' } } }, $).json;
    const row = { 제목: '이전 제목', 본문마크다운: '이전 본문' };
    for (const [key, expr] of Object.entries(review)) {
      row[key] = expr.startsWith('={{') ? new Function('$', 'return ' + expr.slice(3, -2))($) : expr;
    }
    assert.equal(row.row_number, 403);
    assert.equal(row.상태, '검수필요');
    assert.equal(row.제목, '새 제목');
    assert.equal(row.본문마크다운, '새 본문');
    assert.equal(row.메타설명, '새 설명');
    assert.equal(row.태그, '새 태그');
    assert.deepEqual(JSON.parse(row.참고자료), ['https://example.org']);
    assert.equal(JSON.parse(row.Haiku검증).passed, false);
    assert.ok(row.에러메시지);
    assert.equal(row.에러메시지, JSON.parse(row.Haiku검증).reason);
    if (file === 'workflow_naver.json') assert.equal(row.카테고리, 'IT');
    else assert.equal(row.썸네일URL, 'thumbnail');
  });
}
