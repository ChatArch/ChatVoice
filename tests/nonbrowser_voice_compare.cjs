const { test } = require('node:test');
const { harness, json, audio, assert } = require('./nonbrowser_harness.cjs');

const VOICES = [
  { id: 'v-yunzhou', label: '云舟 2.0 · 男声' }, { id: 'v-vv', label: 'VV 女声' }, { id: 'v-gaoleng', label: '高冷御姐' },
  { id: 'v-4', label: '四' }, { id: 'v-5', label: '五' }, { id: 'v-6', label: '六' }, { id: 'v-7', label: '七' },
];
function studio() {
  const app = harness();
  app.run(`systemTtsKeyConfigured = true; renderTtsVoices({ tts: { configured: true, voices: ${JSON.stringify(VOICES)}, default_voice: 'v-yunzhou' } })`);
  return app;
}

test('Comparison lists the synthesis voices with the first three picked', () => {
  const app = studio();
  const html = app.element('compare-voices').innerHTML;
  assert.equal((html.match(/data-compare-voice=/g) || []).length, VOICES.length);
  assert.deepEqual(JSON.parse(app.run('JSON.stringify([...compareSelection])')), ['v-yunzhou', 'v-vv', 'v-gaoleng']);
});

test('One text is generated once per chosen voice, in order, and failures stay visible', async () => {
  const app = studio();
  app.element('tts-text').value = '同一段话，换不同的声音。';
  app.respond = async (url, options) => {
    assert.equal(url, '/api/tts');
    const body = JSON.parse(options.body);
    assert.equal(body.text, '同一段话，换不同的声音。');
    return body.voice === 'v-vv' ? json({ detail: 'upstream' }, 502) : audio(`audio-${body.voice}`);
  };
  await app.run('generateComparison()');
  assert.deepEqual(app.requests.map(item => JSON.parse(item.body).voice), ['v-yunzhou', 'v-vv', 'v-gaoleng']);
  const results = app.element('compare-results').innerHTML;
  assert.equal((results.match(/<audio /g) || []).length, 2);
  assert.match(results, /VV 女声[\s\S]*生成失败/);
  assert.equal((results.match(/download=/g) || []).length, 2);
  assert.match(app.element('compare-status').textContent, /2 \/ 3/);
});

test('Comparison needs two voices and a text, and caps the selection at six', async () => {
  const app = studio();
  app.element('tts-text').value = '';
  await app.run('generateComparison()');
  assert.equal(app.requests.length, 0);
  app.element('tts-text').value = '你好';
  app.run("toggleCompareVoice('v-vv', false); toggleCompareVoice('v-gaoleng', false)");
  await app.run('generateComparison()');
  assert.equal(app.requests.length, 0, 'one voice is not a comparison');
  assert.match(app.element('toast').textContent, /至少/);
  for (const id of ['v-vv', 'v-gaoleng', 'v-4', 'v-5', 'v-6', 'v-7']) app.run(`toggleCompareVoice('${id}', true)`);
  assert.equal(app.run('compareSelection.size'), 6);
  assert.match(app.element('toast').textContent, /最多/);
});
