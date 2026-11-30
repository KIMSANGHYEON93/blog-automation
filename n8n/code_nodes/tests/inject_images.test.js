// Inject Images 노드 — kroki 다이어그램 실제 크기(A1)·Hero 이미지 경량화(A2) 회귀 테스트(#28)
// 네트워크는 쓰지 않는다: 가짜 httpRequest만 쓴다
const test = require('node:test');
const assert = require('node:assert/strict');

const ii = require('../inject_images.js');

// mermaid가 내는 SVG 모양: width="100%"에 viewBox로 실제 크기
const MERMAID_SVG = '<?xml version="1.0"?><svg id="m" width="100%" xmlns="http://www.w3.org/2000/svg"'
  + ' style="max-width: 563px;" viewBox="0 0 563 940" role="graphics-document"><g/></svg>';
const CODE = 'flowchart TD\n  A --> B\n  B --> C';

const attr = (tag, name) => (tag.match(new RegExp(`\\s${name}="([^"]*)"`)) || [])[1];

test('SVG 크기: viewBox를 먼저 읽는다 (소수·쉼표 구분 포함)', () => {
  assert.deepEqual(ii.parseSvgSize(MERMAID_SVG), { width: 563, height: 940 });
  assert.deepEqual(ii.parseSvgSize('<svg viewBox="-8,-8,1057.5,717">'), { width: 1057.5, height: 717 });
});

test('SVG 크기: viewBox가 없으면 숫자 width/height, 둘 다 없거나 0이면 null', () => {
  assert.deepEqual(ii.parseSvgSize('<svg width="418px" height="1184">'), { width: 418, height: 1184 });
  assert.equal(ii.parseSvgSize('<svg width="100%" height="100%">'), null);
  assert.equal(ii.parseSvgSize('<svg viewBox="0 0 0 0">'), null);
  assert.equal(ii.parseSvgSize('<html>404 Not Found</html>'), null);
  assert.equal(ii.parseSvgSize(undefined), null);
});

test('표시 크기: 폭은 480~800 안에서 실제 폭, 높이는 실제 비율대로', () => {
  assert.deepEqual(ii.diagramDisplaySize({ width: 563, height: 940 }), { width: 563, height: 940 });
  assert.deepEqual(ii.diagramDisplaySize({ width: 1221, height: 929 }), { width: 800, height: 609 });
});

test('표시 크기: 480보다 좁으면 비율을 유지해 폭 480으로 키운다', () => {
  assert.deepEqual(ii.diagramDisplaySize({ width: 360, height: 606 }), { width: 480, height: 808 });
  assert.deepEqual(ii.diagramDisplaySize({ width: 418, height: 1184 }), { width: 480, height: 1360 });
  assert.deepEqual(ii.diagramDisplaySize({ width: 480, height: 300 }), { width: 480, height: 300 });
});

test('표시 크기: 극단 비율이면 높이를 40~4000으로 자른다', () => {
  assert.deepEqual(ii.diagramDisplaySize({ width: 1600, height: 10 }), { width: 800, height: 40 });
  assert.deepEqual(ii.diagramDisplaySize({ width: 100, height: 10000 }), { width: 480, height: 4000 });
  assert.deepEqual(ii.diagramDisplaySize({ width: 800, height: 4000 }), { width: 800, height: 4000 });
});

test('A1: kroki SVG를 받으면 viewBox 기반 width/height를 넣는다', async () => {
  const calls = [];
  const request = async (opts) => { calls.push(opts); return MERMAID_SVG; };
  const r = await ii.mermaidToImgTag(CODE, 'Mermaid diagram: flowchart TD', request);
  assert.equal(r.sized, true);
  assert.equal(attr(r.tag, 'width'), '563');
  assert.equal(attr(r.tag, 'height'), '940');
  assert.equal(attr(r.tag, 'src'), ii.mermaidToKrokiUrl(CODE));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'GET');
  assert.equal(calls[0].url, ii.mermaidToKrokiUrl(CODE));
  assert.ok(calls[0].timeout > 0 && calls[0].timeout <= 5000, '시간 제한이 있어야 발행 흐름을 막지 않는다');
});

test('A1: Buffer 응답도 읽는다', async () => {
  const r = await ii.mermaidToImgTag(CODE, 'alt', async () => Buffer.from(MERMAID_SVG));
  assert.equal(r.sized, true);
  assert.equal(attr(r.tag, 'height'), '940');
});

for (const [name, request] of [
  ['요청 오류·시간 초과', async () => { throw Object.assign(new Error('timeout'), { code: 'ETIMEDOUT' }); }],
  ['SVG가 아닌 응답', async () => '<html>error</html>'],
  ['빈 응답', async () => undefined],
]) {
  test(`A1: ${name}이면 줄 수 추정값으로 돌아간다`, async () => {
    const r = await ii.mermaidToImgTag(CODE, 'alt', request);
    assert.equal(r.sized, false);
    assert.equal(attr(r.tag, 'width'), '800');
    assert.equal(attr(r.tag, 'height'), '300'); // 3줄 → max(300, 120)
  });
}

test('A1: 응답이 끝내 오지 않아도 자체 시간 제한으로 null을 낸다 (request timeout을 믿지 않음)', async () => {
  const never = () => new Promise(() => {});
  const t0 = Date.now();
  assert.equal(await ii.fetchSvgSize('https://kroki.io/mermaid/svg/x', never, 30), null);
  assert.ok(Date.now() - t0 < 1000, '가드 시간 안에 끝나야 한다');
});

test('A1: 가드보다 먼저 오면 정상 크기를 쓰고 타이머를 남기지 않는다', async () => {
  const r = await ii.fetchSvgSize('https://kroki.io/mermaid/svg/x', async () => MERMAID_SVG, 60000);
  assert.deepEqual(r, { width: 563, height: 940 });
  // 60초 타이머가 남아 있으면 node --test가 끝나지 않는다 — clearTimeout 확인용
});

test('A1: request가 없으면 요청 없이 추정값', async () => {
  const r = await ii.mermaidToImgTag('a\n'.repeat(20).trim(), 'alt');
  assert.equal(r.sized, false);
  assert.equal(attr(r.tag, 'height'), '600');
});

const PHOTO = {
  id: 'p1',
  small: 'https://images.unsplash.com/photo-1?ixid=x&w=400',
  url: 'https://images.unsplash.com/photo-1?ixid=x&w=1080',
  raw: 'https://images.unsplash.com/photo-1?ixid=x&ixlib=rb-4.1.0',
  width: 6000,
  height: 4000,
  photographer: 'Someone',
};

test('A2: Hero는 webp q70 400·600·800w + regular 1080w srcset, 데스크톱 표시 크기(800×비율)는 그대로', () => {
  const tag = ii.unsplashFigureTag(PHOTO, 'Title "q"', true);
  const img = tag.match(/<img[^>]*>/)[0];
  assert.equal(attr(img, 'width'), '800');
  assert.equal(attr(img, 'height'), '533');
  assert.equal(attr(img, 'fetchpriority'), 'high');
  assert.equal(attr(img, 'sizes'), '(max-width: 768px) 100vw, 800px');
  assert.equal(attr(img, 'src'), `${PHOTO.raw}&w=800&q=70&fm=webp&fit=max`);
  const set = attr(img, 'srcset').split(', ');
  assert.deepEqual(set.map((s) => s.split(' ')[1]), ['400w', '600w', '800w', '1080w']);
  for (const s of set.slice(0, 3)) assert.match(s, /^https:\/\/images\.unsplash\.com\/photo-1\?ixid=x&ixlib=rb-4\.1\.0&w=\d+&q=70&fm=webp&fit=max \d+w$/);
  assert.equal(set[3], `${PHOTO.url} 1080w`, '데스크톱 고해상도는 예전 regular 그대로');
  assert.match(tag, /alt="Title &quot;q&quot;"/);
});

test('A2: raw가 없으면 예전 Hero(regular 1080w + small 400w)로 둔다', () => {
  const img = ii.unsplashFigureTag({ ...PHOTO, raw: '' }, 't', true);
  assert.equal(attr(img, 'src'), PHOTO.url);
  assert.match(img, /srcset="[^"]*400w, [^"]*1080w"/);
});

test('A2: 섹션 이미지는 바뀌지 않는다 (400w small, lazy, srcset 없음)', () => {
  const img = ii.unsplashFigureTag(PHOTO, 'k', false);
  assert.equal(attr(img, 'src'), PHOTO.small);
  assert.match(img, /loading="lazy"/);
  assert.doesNotMatch(img, /srcset/);
  assert.equal(attr(img, 'width'), '400');
});

test('노드 본문: 다이어그램 크기 반영, 실패해도 다른 다이어그램과 출력은 계속', async () => {
  let n = 0;
  const request = async () => { n++; if (n === 1) throw new Error('timeout'); return MERMAID_SVG; };
  const item = { title: 't', content: `## A\n[MERMAID]${CODE}[/MERMAID]\n## B\n[MERMAID]graph LR\n x-->y[/MERMAID]` };
  const out = await ii.injectImages(item, { UNSPLASH_KEY: undefined, helpers: {}, request });
  const meta = out.json.image_injection;
  assert.equal(meta.mermaid_rendered, 2);
  assert.equal(meta.mermaid_sized, 1);
  assert.equal(meta.has_hero_image, false);
  assert.doesNotMatch(out.json.content, /\[MERMAID\]/);
  assert.equal(out.json.title, 't');
});
