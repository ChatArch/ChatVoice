const { test } = require('node:test');
const { harness, json, assert } = require('./nonbrowser_harness.cjs');

const LIBRARY = {
  available: true, release: '20261120-v1', default_voice: 'zh_male_m191_uranus_bigtts',
  engines: [{ id: 'volc', name: '豆包 Seed TTS 2.0', summary: '火山语音合成，可以直接用来合成。' }, { id: 'edge', name: 'Microsoft Edge', summary: '微软 Edge 在线语音的试听，暂未接入合成。' }],
  texts: [{ id: 'poem', title: '古诗 · 山居秋暝' }, { id: 'speech', title: '演讲 · 把第一步走出去' }, { id: 'story', title: '故事 · 给星星留一盏灯' }],
  voices: [
    { id: 'volc-05', engine: 'volc', label: '云舟 2.0 · 男声', synth_voice: 'zh_male_m191_uranus_bigtts', default: true,
      clips: ['poem', 'speech', 'story'].map(text => ({ text_id: text, url: `/api/voice-library/audio/audio/volc-05--${text}.mp3`, download_url: `/api/voice-library/audio/audio/volc-05--${text}.mp3?download=1`, duration_seconds: 14.6 })) },
    { id: 'edge-xiaoxiao', engine: 'edge', label: '晓晓 · 女声', synth_voice: null, default: false,
      clips: ['poem', 'speech', 'story'].map(text => ({ text_id: text, url: `/api/voice-library/audio/audio/edge-xiaoxiao--${text}.mp3`, download_url: `/api/voice-library/audio/audio/edge-xiaoxiao--${text}.mp3?download=1`, duration_seconds: 12 })) },
  ],
};

function libraryApp() {
  const app = harness();
  app.respond = async url => {
    if (url === '/api/voice-library') return json(LIBRARY);
    return json({});
  };
  return app;
}

const card = (app, id) => app.element('library-grid').innerHTML.split('</article>').find(item => item.includes(`data-library-voice="${id}"`)) || '';

test('Opening the library loads it once and renders every voice with three clips', async () => {
  const app = libraryApp();
  assert.equal(app.run("switchProductView('library')"), true);
  await app.settle(() => app.element('library-grid').innerHTML.includes('library-card'));
  assert.equal(app.run('activeProductView'), 'library');
  assert.equal(app.requests.filter(item => item.url === '/api/voice-library').length, 1);
  const yunzhou = card(app, 'volc-05');
  assert.equal((yunzhou.match(/data-clip-url=/g) || []).length, 3);
  assert.equal((yunzhou.match(/download>下载</g) || []).length, 3);
  assert.match(yunzhou, /\?download=1/);
  assert.match(yunzhou, /用这个音色合成/);
  assert.match(yunzhou, /默认/);
  assert.match(card(app, 'edge-xiaoxiao'), /仅试听/);
  assert.doesNotMatch(card(app, 'edge-xiaoxiao'), /用这个音色合成/);
  app.run("switchProductView('meeting')");
  app.run("switchProductView('library')");
  await app.settle(() => app.run('activeProductView') === 'library');
  assert.equal(app.requests.filter(item => item.url === '/api/voice-library').length, 1, 'library is cached after the first load');
});

test('Engine filter narrows the cards and shows one sentence for the engine', async () => {
  const app = libraryApp();
  await app.run('loadVoiceLibrary()');
  app.run("libraryEngineFilter = 'edge'; renderVoiceLibrary()");
  assert.equal(card(app, 'volc-05'), '');
  assert.notEqual(card(app, 'edge-xiaoxiao'), '');
  assert.match(app.element('library-engine-note').textContent, /^Microsoft Edge：/);
  assert.ok(app.element('library-filters').innerHTML.includes('data-library-engine="edge" aria-pressed="true"'));
});

test('Play toggles one shared player; ending resets the button', async () => {
  const app = libraryApp();
  await app.run('loadVoiceLibrary()');
  const url = LIBRARY.voices[0].clips[0].url;
  const button = app.context.document.createElement('button');
  button.dataset.clipUrl = url;
  await app.run('toggleLibraryClip')(button);
  assert.equal(app.element('library-player').src, url);
  assert.equal(app.element('library-player').paused, false);
  assert.equal(app.run('libraryPlayingUrl'), url);
  await app.run('toggleLibraryClip')(button);
  assert.equal(app.element('library-player').paused, true);
  assert.equal(app.run('libraryPlayingUrl'), '');
});

test('"用这个音色合成" switches to synthesis with that voice selected', async () => {
  const app = libraryApp();
  app.run("renderTtsVoices({ tts: { voices: [{ id: 'zh_male_m191_uranus_bigtts', label: '云舟 2.0 · 男声' }, { id: 'zh_female_vv_uranus_bigtts', label: 'VV 女声' }], default_voice: 'zh_female_vv_uranus_bigtts' } })");
  assert.equal(app.run('selectedVoiceId()'), 'zh_female_vv_uranus_bigtts');
  app.run("switchProductView('library')");
  await app.settle(() => app.element('library-grid').innerHTML.includes('library-card'));
  app.run("useLibraryVoice('zh_male_m191_uranus_bigtts', '云舟 2.0 · 男声')");
  assert.equal(app.run('activeProductView'), 'studio');
  assert.equal(app.run('selectedVoiceId()'), 'zh_male_m191_uranus_bigtts');
  assert.match(app.element('toast').textContent, /云舟 2\.0/);
  app.run("switchProductView('library')");
  app.run("useLibraryVoice('zh-CN-XiaoxiaoNeural', '晓晓')");
  assert.equal(app.run('selectedVoiceId()'), 'zh_male_m191_uranus_bigtts', 'a listen-only voice never replaces the selection');
});

test('A missing or unreadable library says so instead of showing an empty grid', async () => {
  const app = harness();
  app.respond = async () => json({ available: false });
  await app.run('loadVoiceLibrary()');
  assert.match(app.element('library-grid').innerHTML, /还没有导入/);
  const broken = harness();
  broken.respond = async () => { throw new Error('offline'); };
  await broken.run('loadVoiceLibrary()');
  assert.match(broken.element('library-grid').innerHTML, /读不到/);
});
