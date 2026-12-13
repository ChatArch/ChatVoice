const { test } = require('node:test');
const { harness, json, assert } = require('./nonbrowser_harness.cjs');

const clipsFor = (variant) => ['poem', 'speech', 'story'].map(text => ({
  text_id: text, url: `/api/voice-library/audio/audio/${variant}--${text}.mp3`, download_url: `/api/voice-library/audio/audio/${variant}--${text}.mp3?download=1`,
  original_url: `/api/voice-library/audio/audio/${variant}--${text}-original.wav`, original_download_url: `/api/voice-library/audio/audio/${variant}--${text}-original.wav?download=1`,
  original_ext: 'wav', duration_seconds: 14.6,
}));
const LIBRARY = {
  available: true, release: '20261120-v1', default_voice: 'zh_male_m191_uranus_bigtts',
  engines: [
    { id: 'volc', name: '豆包 Seed TTS 2.0', kind: '云 API', summary: '火山语音合成，可以直接用来合成。' },
    { id: 'edge', name: 'Microsoft Edge', kind: '在线语音基线', summary: '微软 Edge 在线语音的试听，暂未接入合成。' },
  ],
  texts: [{ id: 'poem', title: '古诗 · 山居秋暝', text: '空山新雨后，天气晚来秋。' }, { id: 'speech', title: '演讲 · 把第一步走出去', text: '今天想和大家聊一聊第一步。' }, { id: 'story', title: '故事 · 给星星留一盏灯', text: '从前有一座小镇。' }],
  voices: [
    { id: 'volc-01', engine: 'volc', label: 'VV 女声', synth_voice: 'zh_female_vv_uranus_bigtts', default: false, clips: clipsFor('volc-01') },
    { id: 'volc-05', engine: 'volc', label: '云舟 2.0 · 男声', synth_voice: 'zh_male_m191_uranus_bigtts', default: true, clips: clipsFor('volc-05') },
    { id: 'edge-xiaoxiao', engine: 'edge', label: '晓晓 · 女声', synth_voice: null, default: false, clips: clipsFor('edge-xiaoxiao') },
    { id: 'edge-yunxi', engine: 'edge', label: '云希 · 男声', synth_voice: null, default: false, clips: clipsFor('edge-yunxi') },
  ],
};

function libraryApp() {
  const app = harness();
  app.respond = async url => url === '/api/voice-library' ? json(LIBRARY) : json({});
  return app;
}
const section = (app, engine) => app.element('library-grid').innerHTML.split('</section>').find(item => item.includes(`data-library-engine="${engine}"`)) || '';

test('Library is organised by source: one section per engine with a voice dropdown', async () => {
  const app = libraryApp();
  assert.equal(app.run("switchProductView('library')"), true);
  await app.settle(() => app.element('library-grid').innerHTML.includes('library-engine'));
  const html = app.element('library-grid').innerHTML;
  assert.equal((html.match(/class="library-engine"/g) || []).length, 2, 'one section per engine, not one card per voice');
  const volc = section(app, 'volc');
  assert.match(volc, /豆包 Seed TTS 2\.0/);
  assert.match(volc, /2 种音色/);
  assert.match(volc, /<select[^>]*data-library-select="volc"/);
  assert.match(volc, /<option value="volc-05" selected>云舟 2\.0 · 男声<\/option>/, 'default voice is preselected');
  assert.equal((volc.match(/<audio /g) || []).length, 3, 'three clips of the selected voice');
  assert.match(volc, /volc-05--poem\.mp3/);
  assert.doesNotMatch(volc, /volc-01--poem\.mp3/);
  assert.match(volc, /volc-05--story-original\.wav\?download=1/);
  assert.match(volc, /data-use-voice="zh_male_m191_uranus_bigtts"/);
  const edge = section(app, 'edge');
  assert.match(edge, /<option value="edge-xiaoxiao" selected>/, 'first voice when the engine has no default');
  assert.match(edge, /仅试听/);
  assert.doesNotMatch(edge, /用这个音色合成/);
  assert.equal(app.requests.filter(item => item.url === '/api/voice-library').length, 1);
});

test('Choosing another voice in a dropdown swaps that section only', async () => {
  const app = libraryApp();
  await app.run('loadVoiceLibrary()');
  app.run("selectLibraryVoice('volc', 'volc-01')");
  const volc = section(app, 'volc');
  assert.match(volc, /<option value="volc-01" selected>/);
  assert.match(volc, /volc-01--speech\.mp3/);
  assert.doesNotMatch(volc, /volc-05--speech\.mp3/);
  assert.match(volc, /data-use-voice="zh_female_vv_uranus_bigtts"/);
  assert.match(section(app, 'edge'), /edge-xiaoxiao--poem\.mp3/, 'other sections keep their choice');
  app.run("selectLibraryVoice('edge', 'edge-yunxi')");
  assert.match(section(app, 'edge'), /edge-yunxi--poem\.mp3/);
  assert.match(section(app, 'volc'), /volc-01--poem\.mp3/);
});

test('"用这个音色合成" switches to synthesis with that voice selected', async () => {
  const app = libraryApp();
  app.run("renderTtsVoices({ tts: { configured: true, voices: [{ id: 'zh_male_m191_uranus_bigtts', label: '云舟 2.0 · 男声' }, { id: 'zh_female_vv_uranus_bigtts', label: 'VV 女声' }], default_voice: 'zh_male_m191_uranus_bigtts' } })");
  app.run("switchProductView('library')");
  await app.settle(() => app.element('library-grid').innerHTML.includes('library-engine'));
  app.run("useLibraryVoice('zh_female_vv_uranus_bigtts', 'VV 女声')");
  assert.equal(app.run('activeProductView'), 'studio');
  assert.equal(app.run('selectedVoiceId()'), 'zh_female_vv_uranus_bigtts');
  assert.match(app.element('toast').textContent, /VV 女声/);
  app.run("switchProductView('library')");
  app.run("useLibraryVoice('zh-CN-XiaoxiaoNeural', '晓晓')");
  assert.equal(app.run('selectedVoiceId()'), 'zh_female_vv_uranus_bigtts', 'a listen-only voice never replaces the selection');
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

test('All-voices view lines every voice up on the same text; the text switch changes it', async () => {
  const app = libraryApp();
  await app.run('loadVoiceLibrary()');
  app.run("setLibraryView('voices')");
  let html = app.element('library-grid').innerHTML;
  assert.equal((html.match(/class="library-wall-card"/g) || []).length, 4, 'one card per voice');
  assert.equal((html.match(/<audio /g) || []).length, 4, 'one clip each, the same text');
  assert.match(html, /edge-yunxi--poem\.mp3/);
  app.run("setLibraryText('story')");
  html = app.element('library-grid').innerHTML;
  assert.match(html, /volc-01--story\.mp3/);
  assert.doesNotMatch(html, /--poem\.mp3/);
  app.run("setLibraryView('engines')");
  assert.equal((section(app, 'volc').match(/<audio /g) || []).length, 1, 'by source with one text shows that text only');
});

test('Volume alignment toggle switches between the aligned preview and the original file', async () => {
  const app = libraryApp();
  await app.run('loadVoiceLibrary()');
  assert.match(section(app, 'volc'), /<audio[^>]*src="\/api\/voice-library\/audio\/audio\/volc-05--poem\.mp3"/);
  app.run('setLibraryNormalize(false)');
  assert.match(section(app, 'volc'), /<audio[^>]*src="\/api\/voice-library\/audio\/audio\/volc-05--poem-original\.wav"/);
});

test('Favorites collect chosen voices and are kept in this browser', async () => {
  const app = libraryApp();
  await app.run('loadVoiceLibrary()');
  app.run("setLibraryView('favorites')");
  assert.match(app.element('library-grid').innerHTML, /还没有收藏/);
  app.run("toggleLibraryFavorite('volc-01'); toggleLibraryFavorite('edge-yunxi')");
  const html = app.element('library-grid').innerHTML;
  assert.equal((html.match(/class="library-wall-card"/g) || []).length, 2);
  assert.match(html, /VV 女声/);
  assert.match(html, /云希 · 男声/);
  assert.deepEqual(JSON.parse(app.localValues.get('speakr.voice-favorites.v1')).sort(), ['edge-yunxi', 'volc-01']);
  app.run("toggleLibraryFavorite('volc-01')");
  assert.equal((app.element('library-grid').innerHTML.match(/class="library-wall-card"/g) || []).length, 1);
});

test('The three fixed texts and the download-all link are shown', async () => {
  const app = harness();
  app.respond = async url => url === '/api/voice-library' ? json({ ...LIBRARY, bundle_url: '/api/voice-library/audio/tts-listening-samples.zip?download=1', bundle_bytes: 44826843 }) : json({});
  await app.run('loadVoiceLibrary()');
  const corpus = app.element('library-corpus').innerHTML;
  assert.match(corpus, /古诗 · 山居秋暝/);
  assert.match(corpus, /空山新雨后/);
  assert.equal(app.element('library-bundle').hidden, false);
  assert.equal(app.element('library-bundle').href, '/api/voice-library/audio/tts-listening-samples.zip?download=1');
  assert.match(app.element('library-bundle').textContent, /43 MB|42\.7 MB|43\.? ?MB/);
});
