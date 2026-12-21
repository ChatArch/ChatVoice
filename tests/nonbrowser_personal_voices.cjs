const {test} = require('node:test');
const {harness, json, audio, deferred, assert} = require('./nonbrowser_harness.cjs');

const first = {id: 'usr-' + '1'.repeat(32), name: '我的旁白', audio_bytes: 1048576};
const second = {id: 'usr-' + '2'.repeat(32), name: '<img src=x>说话', audio_bytes: 204800};
const channels = [
  {id: 'cloud', capability: 'tts', provider: 'Cloud', selectable: true, voices: [{id: 'a', label: '预设'}]},
  {id: 'voice-clone-qwen3', capability: 'voiceclone', label: 'Qwen3', kind: 'local', selectable: true, voices: [{id: 'clone', label: '参考音'}]},
];
function list(data, max = 5) {
  return json({data, quota: {max_voices: max, used_bytes: data.reduce((n, v) => n + v.audio_bytes, 0), max_bytes: 4194304}});
}
function login(app) {
  app.run("storageMode='account';authUser={id:'one'};csrfToken='session';updateAccountUi()");
}
function logout(app) {
  app.run("authUser=null;storageMode='guest';csrfToken='';updateAccountUi()");
}
function studio() {
  const app = harness();
  app.run("localVoiceCloneStatus={configured:true,ok:true};renderAudioChannels({channels:" + JSON.stringify(channels) + "})");
  app.element('tts-text').defaultValue = '默认示例';
  app.element('tts-text').value = '手写稿';
  login(app);
  app.respond = async (url) => {
    if (url === '/api/my-voices') return list([first, second]);
    if (url === '/api/voice-library') return json({available:false});
    if (url === '/api/teoread') return json({enabled:false});
    throw Error('unexpected request ' + url);
  };
  return app;
}
async function library(app) {
  await app.element('open-my-voices').click();
  await app.settle(() => !app.run('myVoicesRequest'));
}
async function select(app, index=0) {
  await library(app);
  const row = app.element('my-voices-list').children[index];
  await row.querySelector('button').click();
}
async function upload(app, duration=4) {
  const file = new Blob(['synthetic mp3'], {type:'audio/mpeg'});
  app.element('my-voice-file').files = [file];
  await app.element('my-voice-file').dispatch('change');
  app.element('my-voice-preview').duration = duration;
  await app.element('my-voice-preview').dispatch('loadedmetadata');
  app.element('my-voice-name').value = ' 新音色 ';
  app.element('my-voice-prompt').value = ' 聞こえますか。 ';
  await app.element('my-voice-form').dispatch('input');
}
async function consent(app) {
  app.element('my-voice-consent').checked = true;
  await app.element('my-voice-form').dispatch('input');
}

test('guest keeps public library and login returns to the library without fetching private data', async () => {
  const app = studio();
  logout(app);
  await library(app);
  assert.deepEqual(app.requests.map(r => r.url), ['/api/voice-library']);
  assert.equal(app.element('my-voices-login').hidden, false);
  assert.equal(app.element('my-voice-add').hidden, true);
  let route;
  app.context.location.assign = url => { route = url; };
  await app.element('my-voices-login').click();
  assert.equal(route, '/login?next=' + encodeURIComponent('/?area=library'));
});

test('private library works without installed public samples, escapes names, previews on demand', async () => {
  const app = studio();
  await library(app);
  const rows = app.element('my-voices-list').children;
  assert.equal(rows.length, 2);
  assert.equal(rows[1].querySelector('strong').textContent, second.name);
  assert.equal(rows[1].querySelectorAll('img').length, 0);
  assert.equal(rows[0].querySelector('audio').preload, 'none');
  assert.equal(rows[0].querySelector('audio').src, '/api/my-voices/' + first.id + '/reference');
  assert.match(app.element('my-voices-quota').textContent, /2 \/ 5/);
  assert.equal(app.element('audio-channel').value, 'cloud');
  assert.equal(app.element('speech-language-row').hidden, true);
  assert.equal(app.requests.find(r => r.url === '/api/my-voices').cache, 'no-store');
});

test('file size, metadata duration, replacement and unchecked consent gate conversion and registration', async () => {
  const app = studio();
  await library(app);
  await app.element('my-voice-add').click();
  app.element('my-voice-file').files = [{size:8*1024*1024+1}];
  await app.element('my-voice-file').dispatch('change');
  assert.equal(app.element('my-voice-preview').hidden,true);
  assert.match(app.element('my-voices-status').textContent,/8 MiB/);
  await upload(app, 3000);
  await consent(app);
  assert.equal(app.element('my-voice-submit').disabled, true);
  assert.match(app.element('my-voices-status').textContent,/3–30/);
  const url = app.element('my-voice-preview').src;
  await upload(app);
  assert.ok(app.revoked.includes(url));
  assert.equal(app.element('my-voice-consent').checked, false);
  assert.equal(app.element('my-voice-submit').disabled, true);
  await app.element('my-voice-form').dispatch('submit');
  assert.equal(app.requests.filter(r => r.method === 'POST').length, 0);
  await consent(app);
  assert.equal(app.element('my-voice-submit').disabled, false);
  app.respond = async (url, req) => req.method === 'POST' ? json(first,201) : list([first],1);
  await app.element('my-voice-form').dispatch('submit');
  const req = app.requests.find(r => r.method === 'POST');
  assert.equal(req.url, '/api/my-voices');
  assert.equal(req.headers['X-CSRF-Token'], 'session');
  const {reference_audio_base64, ...payload} = JSON.parse(req.body);
  assert.deepEqual(payload, {name:'新音色', prompt_text:'聞こえますか。', consent:true});
  const wav = Buffer.from(reference_audio_base64,'base64');
  assert.equal(wav.toString('ascii',0,4),'RIFF');
  assert.equal(wav.readUInt16LE(22),1);
  assert.equal(wav.readUInt32LE(24),24000);
  assert.equal(wav.readUInt16LE(34),16);
  assert.equal(app.element('my-voice-form').hidden,true);
  assert.equal(app.element('my-voice-consent').checked,false);
  assert.equal(app.element('my-voice-add').disabled,true);
  assert.match(app.element('my-voices-status').textContent,/已达到/);
});

test('failed enrollment presents the server error and keeps the draft for corrections', async () => {
  const app = studio();
  await library(app);
  await app.element('my-voice-add').click();
  await upload(app);
  await consent(app);
  app.respond = async () => json({error:{message:'参考音有误'}},400);
  await app.element('my-voice-form').dispatch('submit');
  assert.equal(app.element('my-voices-status').textContent, '参考音有误');
  assert.equal(app.element('my-voice-form').hidden,false);
  assert.equal(app.element('my-voice-submit').disabled,false);
  assert.equal(app.element('my-voice-name').value,' 新音色 ');
});

test('using a private voice sends only the chosen ID, speech, format, language and save flag to the session route', async () => {
  const app = studio();
  await select(app,1);
  assert.equal(app.element('audio-channel').value,'my-voices');
  assert.equal(app.element('tts-voice-select').value,second.id);
  assert.equal(app.element('speech-language-row').hidden,false);
  assert.equal(app.element('studio-compare').hidden,true);
  assert.equal(app.element('system-format-row').hidden,false);
  app.context.confirm = () => false;
  await app.element('speech-example').click();
  assert.equal(app.element('tts-text').value,'手写稿');
  app.context.confirm = () => true;
  await app.element('speech-example').click();
  assert.equal(app.element('speech-language').value,'ja');
  const text = app.element('tts-text').value;
  assert.match(text,/一緒/);
  assert.equal(app.element('tts-char-count').textContent,String(text.length));
  app.element('save-output').checked = true;
  app.respond = async () => {
    const result = audio();
    result.headers.get = key => ({'X-TTS-Voice':second.id,'X-Audio-Id':'saved'}[key] || null);
    return result;
  };
  await app.element('synthesize-voice').click();
  const req = app.requests.at(-1);
  assert.equal(req.url,'/api/my-voices/speech');
  assert.equal(req.headers['X-CSRF-Token'],'session');
  assert.deepEqual(JSON.parse(req.body),{input:text,voice:second.id,response_format:'mp3',language:'ja',save:true});
  assert.equal(app.element('result-voice').textContent,second.name);
  assert.equal(app.element('result-player').hidden,false);
  app.run("selectAudioChannel('cloud')");
  assert.equal(app.element('speech-language-row').hidden,true);
  assert.deepEqual(app.element('tts-voice-select').options.map(v=>v.value),['a']);
  await app.run('synthesizeVoice()');
  assert.equal(app.requests.at(-1).url,'/api/tts');
  assert.ok(!('language' in JSON.parse(app.requests.at(-1).body)));
});

test('personal speech allows for model discovery, inference and transcoding before aborting', async () => {
  const app = studio();
  await select(app);
  const schedule = app.context.setTimeout;
  let deadline;
  app.context.setTimeout = (callback, delay) => {
    const id = schedule(callback, delay);
    deadline = {id, delay, callback};
    return id;
  };
  app.respond = (_url, {signal}) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), {once:true});
  });
  const task = app.run('synthesizeVoice()');
  const signal = app.requests.at(-1).signal;
  const {id, delay, callback} = deadline;
  assert.equal(delay, 240000);
  assert.equal(signal.aborted, false);
  callback();
  assert.equal(signal.aborted, true);
  await task;
  assert.match(app.element('result-empty').textContent, /超时/);
  assert.equal(app.timers.has(id), false);
  assert.equal(app.requests.filter(req => req.method === 'POST').length, 1);
});

test('default omits language, explicit auto stays explicit and unsupported languages never retry on a cloud channel',async () => {
  const app = studio();
  await select(app);
  app.respond = async () => json({error:{message:'所选语种未启用'}},503);
  await app.run('synthesizeVoice()');
  assert.ok(!('language' in JSON.parse(app.requests.at(-1).body)));
  app.element('speech-language').value = 'auto';
  await app.run('synthesizeVoice()');
  assert.equal(JSON.parse(app.requests.at(-1).body).language,'auto');
  assert.match(app.element('result-empty').textContent,/所选语种未启用/);
  assert.equal(app.requests.filter(r => r.url === '/api/tts').length,0);
  assert.equal(app.element('result-player').hidden,true);
});

test('one-shot Qwen sends explicit auto and Japanese, preserves custom text and updates example language', async () => {
  const app = studio();
  app.run("selectAudioChannel('voice-clone-qwen3');setCloneReference(new Blob(['test']))");
  app.element('clone-consent').checked = true;
  app.element('clone-prompt').value = '原始录音';
  app.respond = async () => audio('wav','audio/wav');
  for (const language of ['auto','ja']) {
    app.element('speech-language').value = language;
    await app.element('speech-language').dispatch('change');
    assert.equal(app.element('tts-text').value, '手写稿');
    await app.element('synthesize-voice').click();
    assert.equal(app.requests.at(-1).url,'/api/voice-clone/speech');
    assert.equal(app.requests.at(-1).body.get('language'), language);
  }
  app.element('tts-text').value = '默认示例';
  await app.element('speech-language').dispatch('change');
  assert.match(app.element('tts-text').value,/一緒/);
  assert.equal(app.element('tts-text').lang,'ja');
});

test('removing the active voice requires confirmation, invalidates its player and never defaults to another voice', async () => {
  const app = studio();
  await select(app);
  await library(app);
  const remove = app.element('my-voices-list').children[0].querySelectorAll('button')[1];
  app.context.confirm = () => false;
  await remove.click();
  assert.equal(app.requests.filter(r=>r.method==='DELETE').length,0);
  app.context.confirm = () => true;
  app.respond = async (url, req) => req.method === 'DELETE' ? json({deleted:true}) : list([second]);
  await remove.click();
  const req = app.requests.find(r=>r.method==='DELETE');
  assert.equal(req.url,'/api/my-voices/' + first.id);
  assert.equal(req.headers['X-CSRF-Token'],'session');
  assert.equal(app.element('audio-channel').value,'my-voices');
  assert.equal(app.element('tts-voice-select').value,'');
  assert.equal(app.element('synthesize-voice').disabled,true);
  await app.run('synthesizeVoice()');
  assert.equal(app.requests.filter(r=>r.method==='POST').length,0);
});

test('logout clears previews, source text and options, and invalidates in-flight requests', async () => {
  const app = studio();
  await select(app);
  await library(app);
  await app.element('my-voice-add').click();
  await upload(app);
  await consent(app);
  const preview = app.element('my-voice-preview').src;
  const source = app.element('my-voices-list').querySelector('audio');
  await source.play();
  const pending = deferred();
  app.respond = async () => pending.promise;
  const refresh = app.element('my-voices-refresh').click();
  const signal = app.requests.at(-1).signal;
  logout(app);
  assert.ok(signal.aborted);
  pending.resolve(list([first]));
  await refresh;
  assert.equal(app.element('my-voices-list').children.length,0);
  assert.equal(app.element('my-voice-prompt').value,'');
  assert.equal(app.element('tts-text').value,'');
  assert.equal(app.element('my-voice-consent').checked,false);
  assert.equal(app.element('tts-voice-select').value,'');
  assert.ok(app.revoked.includes(preview));
  assert.equal(source.paused,true);
});
