const { test } = require('node:test');
const { harness, json, audio, deferred, assert } = require('./nonbrowser_harness.cjs');

const channels = [
  {id:'tts-a', capability:'tts', label:'火山', provider:'provider-a', model:'a', kind:'api', configured:true, selectable:true, voices:[{id:'a-1',label:'云舟'},{id:'same',label:'A同名'},{id:'a-3',label:'第三'}],default_voice:'a-1'},
  {id:'tts-b', capability:'tts', label:'第二渠道', provider:'provider-b', model:'b', kind:'api', configured:true, selectable:true, voices:[{id:'b-1',label:'B一'},{id:'same',label:'B同名'}],default_voice:'b-1'},
  {id:'tts-edge', capability:'tts', label:'Edge',provider:'Edge',model:'edge',kind:'api',configured:false,selectable:false,reason:'未接入',voices:[],default_voice:''},
  {id:'voice-clone-qwen3',capability:'voiceclone',label:'本地声音克隆',provider:'Qwen3-TTS',model:'local',kind:'local',configured:true,selectable:false,reason:'本地服务未启动',voices:[{id:'clone',label:'参考音克隆'}],default_voice:'clone'},
];
function studio() {
  const app=harness();
  app.run(`renderAudioChannels(${JSON.stringify({default_channel:'tts-a',channels})})`);
  app.element('tts-text').value='合成测试';
  return app;
}

test('channel and voice are accessible dropdowns; only the selected channel voices appear',()=>{
  const app=studio();
  assert.equal(app.element('audio-channel').tagName,'SELECT');
  assert.equal(app.element('tts-voice-select').tagName,'SELECT');
  assert.equal(app.element('audio-channel').value,'tts-a');
  assert.deepEqual(app.element('tts-voice-select').options.map(x=>x.value),['a-1','same','a-3']);
  assert.equal(app.element('tts-voice-select').value,'a-1');
  assert.equal(app.element('synthesize-voice').disabled,false);
});

test('registered change handlers link channels, defaults and comparison without leaking old voices',async()=>{
  const app=studio();
  app.element('audio-channel').value='tts-b'; await app.element('audio-channel').dispatch('change');
  assert.deepEqual(app.element('tts-voice-select').options.map(x=>x.value),['b-1','same']);
  assert.equal(app.element('tts-voice-select').value,'b-1');
  assert.doesNotMatch(app.element('compare-voices').innerHTML,/a-1|a-3/);
  app.element('tts-voice-select').value='same';await app.element('tts-voice-select').dispatch('change');
  assert.equal(app.run('selectedVoiceId()'),'same');
  assert.equal(app.run('currentAudioChannel().id'),'tts-b');
  app.run("selectTtsVoice('a-1')");
  assert.equal(app.run('selectedVoiceId()'),'same','foreign voice is rejected');
});

test('unavailable channels have a visible reason and cannot generate or retain foreign voices',async()=>{
  const app=studio();app.run("selectAudioChannel('tts-edge')");
  assert.equal(app.element('synthesize-voice').disabled,true);
  assert.equal(app.element('system-key-status').hidden,false);
  assert.match(app.element('audio-channel-status').textContent,/未接入/);
  assert.equal(app.run('selectedVoiceId()'),'');
  await app.run('synthesizeVoice()'); assert.equal(app.requests.length,0);
});

test('synthesis submits the explicit channel and voice, snapshots format and verifies returned identity',async()=>{
  const app=studio();app.run("selectAudioChannel('tts-b');selectTtsVoice('same')");
  app.respond=async(url,options)=>{
    assert.equal(url,'/api/tts');
    assert.deepEqual(JSON.parse(options.body),{text:'合成测试',voice:'same',format:'mp3',channel:'tts-b'});
    const res=audio();res.headers.get=n=>({'X-TTS-Channel':'tts-b','X-TTS-Voice':'same'}[n]||null);return res;
  };
  await app.run('synthesizeVoice()');
  assert.equal(app.element('result-voice').textContent,'B同名');
  assert.equal(app.element('result-player').hidden,false);
  assert.equal(app.run('generatedAudioVoice'),'same');
});

test('a response from another channel is rejected instead of mislabeled',async()=>{
  const app=studio();app.respond=async()=>{const res=audio();res.headers.get=n=>n==='X-TTS-Channel'?'tts-b':null;return res;};
  await app.run('synthesizeVoice()');assert.match(app.element('result-empty').textContent,/不一致/);
  assert.equal(app.run('ttsAudioUrl'),null);
});

test('channel changes invalidate pending TTS audio before it can overwrite the new selection',async()=>{
  const app=studio(), pending=deferred();app.respond=async()=>pending.promise;
  const task=app.run('synthesizeVoice()');await app.settle(()=>app.requests.length===1);
  app.run("selectAudioChannel('tts-b')");pending.resolve(audio());await task;
  assert.equal(app.run('ttsAudioUrl'),null);
  assert.equal(app.element('audio-channel').value,'tts-b');
  assert.equal(app.element('synthesize-voice').disabled,false);
});

test('clone selection is scoped to its local channel with an explicit unavailable reason',()=>{
  const app=studio();app.run("selectTtsVoice('clone')");
  assert.equal(app.element('audio-channel').value,'voice-clone-qwen3');
  assert.equal(app.element('tts-voice-select').value,'clone');
  assert.match(app.element('clone-consent-label').textContent,/本地/);
  assert.equal(app.element('studio-compare').hidden,true);
  assert.equal(app.element('synthesize-voice').disabled,true);
  assert.match(app.element('clone-help').textContent,/未启动/);
});

function readyClone(app) {
  app.run("audioChannels.find(x=>x.id==='voice-clone-qwen3').selectable=true;localVoiceCloneStatus={configured:true,ok:true};selectAudioChannel('voice-clone-qwen3');storageMode='account';authUser={id:'owner'};csrfToken='csrf'");
}

function prepareReference(app) {
  readyClone(app);
  app.run("setCloneReference(new Blob(['reference'],{type:'audio/wav'}),'reference.wav')");
  app.element('clone-consent').checked=true;
  app.element('clone-prompt').value='参考音';
}

test('one-shot clone sends consent, transcript and mono WAV without creating a job',async()=>{
  const app=studio();prepareReference(app);
  app.respond=async()=>audio('clone','audio/wav');
  await app.run('createClonedVoice()');
  assert.equal(app.requests.length,1);
  const {url,body,headers}=app.requests[0];
  assert.equal(url,'/api/voice-clone/speech');assert.equal(headers['X-CSRF-Token'],'csrf');
  assert.equal(body.get('prompt_text'),'参考音');assert.equal(body.get('consent'),'true');assert.equal(body.has('save'),false);
  const wav=Buffer.from(await body.get('reference_audio').arrayBuffer());
  assert.equal(wav.toString('ascii',0,4),'RIFF');assert.equal(wav.readUInt16LE(22),1);assert.equal(wav.readUInt32LE(24),24000);
  assert.ok(app.run('ttsAudioUrl'));
});

test('offline local cloning does not prevent synthesis using an available TTS channel',()=>{
  const app=studio();app.run("localVoiceCloneStatus={configured:true,ok:false};selectAudioChannel('voice-clone-qwen3')");
  assert.equal(app.element('synthesize-voice').disabled,true);assert.match(app.element('clone-help').textContent,/未启动/);
  app.run("selectAudioChannel('tts-a')");assert.equal(app.element('synthesize-voice').disabled,false);
});

test('library synthesis selects the channel that owns the voice',()=>{
  const app=studio();app.run("selectAudioChannel('tts-b');useLibraryVoice('a-1','云舟')");
  assert.equal(app.element('audio-channel').value,'tts-a');assert.equal(app.element('tts-voice-select').value,'a-1');
});

test('comparison requests only voices belonging to its captured channel',async()=>{
  const app=studio();app.run("selectAudioChannel('tts-b')");
  app.respond=async(url,options)=>{assert.equal(url,'/api/tts');assert.equal(JSON.parse(options.body).channel,'tts-b');return audio();};
  await app.run('generateComparison()');
  assert.deepEqual(app.requests.map(x=>JSON.parse(x.body).voice),['b-1','same']);
  assert.match(app.element('compare-status').textContent,/2 \/ 2/);
});

test('comparison request is aborted when its audio channel changes',async()=>{
  const app=studio(),pending=deferred();app.respond=async()=>pending.promise;
  const task=app.run('generateComparison()');await app.settle(()=>app.requests.length===1);
  const signal=app.requests[0].signal;
  app.run("selectAudioChannel('tts-b')");
  pending.resolve(audio());await task;
  assert.ok(signal && signal.aborted,'channel invalidation must abort the owned comparison request');
  assert.equal(app.element('compare-results').innerHTML,'');
  assert.equal(app.requests.length,1,'do not submit later voices from the cancelled comparison');
});

test('library handoff carries the exact channel for shared voice IDs',()=>{
  const app=studio();
  const markup=app.run("libraryUseMarkup({synth_voice:'same',synth_channel:'tts-b',label:'B同名'})");
  assert.match(markup,/data-use-channel="tts-b"/);
  app.run("useLibraryVoice('same','B同名','tts-b')");
  assert.equal(app.element('audio-channel').value,'tts-b');
  assert.equal(app.element('tts-voice-select').value,'same');
});

test('untrusted channel and voice labels use textContent rather than HTML',()=>{
  const app=harness(); const attack='<img src=x onerror=alert(1)>';
  app.run(`renderAudioChannels(${JSON.stringify({default_channel:'x',channels:[{...channels[0],id:'x',label:attack,provider:attack,voices:[{id:'x',label:attack}],default_voice:'x'}]})})`);
  assert.match(app.element('audio-channel').options[0].textContent,/<img/);
  assert.equal(app.element('tts-voice-select').options[0].textContent,attack);
});

test('switching channel stops an active reference recorder and releases all microphone tracks',async()=>{
  const app=studio();readyClone(app);await app.run('toggleCloneRecording()');
  assert.equal(app.recorders[0].state,'recording');
  app.run("selectAudioChannel('tts-a')");
  assert.equal(app.recorders[0].state,'inactive');assert.ok(app.tracks.every(x=>x.stopped));
  assert.equal(app.run('cloneRecorder'),null);
});

test('a microphone stream arriving after channel change is released without starting recording',async()=>{
  const app=studio(),pending=deferred();readyClone(app);let stopped=false;
  app.context.navigator.mediaDevices.getUserMedia=async()=>pending.promise;
  const task=app.run('toggleCloneRecording()');app.run("selectAudioChannel('tts-a')");
  pending.resolve({getTracks:()=>[{stop(){stopped=true;}}]});await task;
  assert.equal(stopped,true);assert.equal(app.recorders.length,0);
});

test('changing reference audio clears the previous consent',()=>{
  const app=studio();readyClone(app);app.element('clone-consent').checked=true;
  app.run("setCloneReference(new Blob(['different'],{type:'audio/wav'}),'different.wav')");
  assert.equal(app.element('clone-consent').checked,false);
});

test('a late clone response cannot replace the new channel',async()=>{
  const app=studio(),pending=deferred();prepareReference(app);
  app.respond=()=>pending.promise;
  const task=app.run('createClonedVoice()');await app.settle(()=>app.requests.length===1);
  const signal=app.run('cloneController.signal');app.run("selectAudioChannel('tts-a')");
  pending.resolve(audio('late','audio/wav'));await task;
  assert.ok(signal.aborted);assert.equal(app.run('ttsAudioUrl'),null);assert.equal(app.requests.length,1);
});

test('lost clone response leaves no job handle or polling request',async()=>{
  const app=studio();prepareReference(app);app.respond=async()=>{throw Error('offline')};
  app.element('save-output').checked=true;
  await app.run('createClonedVoice()');
  assert.equal(app.requests[0].body.get('save'),'true');assert.equal(app.requests.length,1);
  assert.equal(app.run('cloneController'),null);assert.equal(app.run('cloneGenerating'),false);
  assert.match(app.element('clone-help').textContent,/offline/);
});

test('saving is opt-in, scoped to one generation, and allows playback and deletion',async()=>{
  const app=studio();app.run("storageMode='account';authUser={id:'one'};csrfToken='csrf';updateAccountUi()");
  const id='aud-'+'a'.repeat(32);
  app.respond=async(url,options)=>url==='/api/tts'?audio():options.method==='DELETE'?json({deleted:true}):json({data:[{id,model:'voice',voice:'one',media_type:'audio/wav',bytes:200}]});
  app.element('save-output').checked=true;
  await app.run('synthesizeVoice()');
  assert.equal(JSON.parse(app.requests[0].body).save,true);assert.equal(app.requests[0].headers['X-CSRF-Token'],'csrf');
  assert.equal(app.element('save-output').checked,false);
  await app.run('loadWorks()');
  const [,player,link,remove]=app.element('works-list').children[0].children;
  assert.equal(player.src,'/api/audio-library/'+id);assert.equal(link.download,id+'.wav');
  let paused=false;player.pause=()=>{paused=true};
  await remove.click();assert.ok(paused);assert.equal(app.requests[2].method,'DELETE');assert.equal(app.requests[2].headers['X-CSRF-Token'],'csrf');
  app.run("storageMode='guest';authUser=null;updateAccountUi()");
  assert.ok(app.element('my-works').hidden);assert.equal(app.run('ttsAudioUrl'),null);
});
