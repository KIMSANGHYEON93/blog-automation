// 외부 호출 없이 실제 JSON의 중복 검사와 행 매칭 식을 평가한다.
const test = require('node:test');
const assert = require('node:assert/strict');

for (const file of ['workflow_complete.json', 'workflow_naver.json']) {
  const wf = require('../../' + file);
  const params = (name) => wf.nodes.find((node) => node.name === name).parameters;
  const read = 'Sheets Read (Status=대기)';
  const check = new Function('$input', '$', params('Check Duplicate').jsCode);
  const run = (items) => check({ all: () => items }, () => ({ all: () => [] }));
  const row = (row_number, 비고 = '') => ({ json: { row_number, 키워드: '같은 제목', 비고 } });

  test(file + ': 잘못된 행 번호는 중복 검사 단계에서 전체 중단', () => {
    for (const bad of [undefined, null, '', 0, '0', 1, -1, 2.5, '403x', true]) {
      assert.throws(() => run([row(402), row(bad)]), /row_number/);
    }
  });

  test(file + ': 생성요청 필터 전의 입력 위치를 유지한다', () => {
    const items = [row(402), row(403, '생성요청'), row(409, '생성요청')];
    assert.deepEqual(run(items).map(i => i.pairedItem.item), [1, 2]);
    assert.deepEqual(run([row(402), row(403)]).map(i => i.pairedItem.item), [0, 1]);
  });

  for (const state of ['발행대기', '검수필요', '중복스킵']) {
    test(file + ': ' + state + ' 쓰기는 5초 간격으로 총 3회 시도하고 실패 시 중단한다', () => {
      const node = wf.nodes.find(n => n.name === 'Sheets Update (' + state + ')');
      assert.equal(node.retryOnFail, true);
      assert.equal(node.maxTries, 3);
      assert.equal(node.waitBetweenTries, 5000);
      assert.ok(!node.continueOnFail);
      assert.equal(node.onError ?? 'stopWorkflow', 'stopWorkflow');
    });

    test(file + ': ' + state + ' 처리 시 같은 키워드의 402행을 건드리지 않는다', () => {
      const { matchingColumns, value } = params('Sheets Update (' + state + ')').columns;
      const items = [row(402), row(403, '생성요청')];
      const [result] = run(items);
      const $ = name => {
        assert.equal(name, read);
        return { item: items[result.pairedItem.item] };
      };
      const [key] = matchingColumns;
      const evaluate = new Function('$', '$json', 'return ' + value[key].slice(3, -2));
      const target = evaluate($, result.json);
      const matched = items.find(i => i.json[key] === target);
      assert.equal(matched, items[1]);
      assert.deepEqual(matchingColumns, ['row_number']);
      assert.ok(!('키워드' in value));
      assert.equal(value[key], "={{ $('Sheets Read (Status=대기)').item.json.row_number }}");
    });
  }
}
