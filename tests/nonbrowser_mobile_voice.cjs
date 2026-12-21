const {test} = require('node:test');
const {harness, json, deferred, assert} = require('./nonbrowser_harness.cjs');

const native='qwen-audio-3.0-realtime-plus';
const catalog={default:'turn-chat',models:[{id:'turn-chat'},{id:native}],turn_asr:'api-server',http_segments:true};

function setup(payload = catalog) {
  const h=harness();
  h.run("storageMode='account'; authUser={id:'test'}; csrfToken='csrf'; switchProductView('conversation')");
  h.context.navigator.userAgent='Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari';
  h.respond=async(url, opts={})=>{
    if(url==='/api/realtime/models') return json(payload);
    if(url==='/api/realtime/turn') return json({text:'收到回复'});
    if(url.startsWith('/api/asr/segment?')) return json({channel:'api-server',text:'今天开会。'});
    if(url.startsWith('/api/conversations/') && opts.method==='PUT') return json({id:url.split('/').at(-1),...JSON.parse(opts.body)});
    throw Error(url);
  };
  return h;
}
const msg=h=>h.element('conversation-status').querySelector('span').textContent;
const state=h=>h.run('realtimeState');
const tap=(h, id='conversation-main')=>h.element(id).click();
function processSignal(h,level,count) {
  const send=h.run('realtimeInputProcessor.onaudioprocess');
  for(let i=0;i<count;i++)send({inputBuffer:{getChannelData:()=>new Float32Array(4096).fill(level)}});
}

test('slow model catalog and failure never start the hardcoded native channel',async()=>{
  const h=setup(),wait=deferred(),old=h.respond;
  h.respond=()=>wait.promise;
  const loading=h.run('loadRealtimeModels()');
  assert.equal(h.element('conversation-main').disabled,true);
  await tap(h);
  assert.equal(h.tracks.length+h.sockets.length,0);
  wait.resolve(json({},503));await loading;
  assert.match(msg(h),/渠道/);
  await tap(h);
  assert.equal(h.tracks.length+h.sockets.length,0);
  h.respond=old;
  await tap(h,'conversation-reload');
  assert.equal(h.element('conversation-model').value,'turn-chat');
  assert.equal(h.tracks.length,0);
});

test('historical native metadata cannot silently restore a denied cloud channel',async()=>{
  const h=setup({...catalog,realtime_failure:'entitlement'}),old=h.respond;
  await h.run('loadRealtimeModels()');
  h.respond=async(url,opts)=>url.endsWith('/past')&&opts.method==='GET'
    ?json({id:'past',model:native,voice:'longanlingxin',messages:[{role:'user',text:'原文'}]})
    :old(url,opts);
  await h.run("openConversation('past')");
  assert.equal(h.element('conversation-model').value,'turn-chat');
  h.element('conversation-model').value=native;
  await h.element('conversation-model').dispatch('change');
  assert.equal(h.element('conversation-switch-turn').hidden,false);
  assert.match(msg(h),/套餐/);
  await tap(h,'conversation-switch-turn');
  assert.equal(h.element('conversation-model').value,'turn-chat');
  assert.equal(h.tracks.length,0);
});

test('guest and unavailable local inputs get a deliberate action without capturing',async()=>{
  const h=setup({models:[{id:native}],turn_login_required:true,default:native,realtime_failure:'entitlement'});
  h.run("storageMode='guest'; authUser=null; csrfToken=''");
  await h.run("loadRealtimeModels()");
  assert.equal(h.element('conversation-login').hidden,false);
  assert.equal(h.tracks.length,0);
  const unavailable=setup({...catalog,turn_asr:null});
  await unavailable.run('loadRealtimeModels()');
  await tap(unavailable);
  assert.equal(unavailable.tracks.length,0);
  assert.match(msg(unavailable),/本机识别/);
  assert.equal(unavailable.element('conversation-reload').hidden,false);
});

test('iPhone voice input uses the catalog before the general status and posts PCM without WebSocket',async()=>{
  const h=setup();
  await h.run('loadRealtimeModels()');
  assert.equal(h.run('localQwenAsr'),false);
  await tap(h);
  await h.settle(()=>state(h)==='listening');
  assert.equal(h.sockets.length,0);
  assert.equal(h.graphs.length,1);
  assert.equal(h.run('realtimeConnectTimer'),null);
  processSignal(h,.1,84);
  await h.settle(()=>!h.element('conversation-heard').hidden);
  assert.equal(h.element('conversation-heard').textContent,'今天开会。');
  processSignal(h,.1,5);
  processSignal(h,0,20);
  await h.settle(()=>state(h)==='turn-ready');
  const segments=h.requests.filter(item=>item.url.startsWith('/api/asr/segment?'));
  assert.equal(segments.length,2);
  assert.ok(segments.every(r=>r.body.byteLength>0 && r.body.byteLength<=224000));
  assert.equal(h.element('conversation-heard').hidden,true);
  const textRequest=h.requests.find(r=>r.url==='/api/realtime/turn');
  assert.equal(JSON.parse(textRequest.body).messages[0].text,'今天开会。今天开会。');
  assert.ok(h.tracks.every(t=>t.stopped)&&h.graphs.every(g=>g.closed));
  assert.equal(h.run('realtimeMicSession'),null);
});

test('new tap starts the microphone in the user gesture even if history is still saving',async()=>{
  const h=setup(),hold=deferred();
  await h.run('loadRealtimeModels()');
  h.run("ensureActiveConversation(); realtimeMessages=[{role:'user',text:'原文',final:true}]");
  h.respond=()=>hold.promise;
  let synchronous=false;
  const original=h.context.navigator.mediaDevices.getUserMedia;
  h.context.navigator.mediaDevices.getUserMedia=opts=>{synchronous=true;return original(opts);};
  const starting=h.run('startRealtimeConversation()');
  assert.equal(synchronous,true);
  assert.equal(h.graphs.length,1);
  await tap(h,'conversation-end');
  hold.resolve(json({id:'saved'}));await starting;
  assert.equal(state(h),'ended');
  assert.ok(h.tracks.every(t=>t.stopped)&&h.graphs.every(g=>g.closed));
});

test('session.created alone cannot unlock the microphone or leave an endless loading state',async()=>{
  const h=setup();
  h.element('conversation-model').value=native;
  await tap(h);
  await h.settle(()=>h.sockets.length===1);
  const ws=h.sockets[0];await ws.open();
  ws.message({demo_event:'upstream.event',event:{type:'session.created'}});
  ws.message({demo_event:'proxy.connected'});
  assert.equal(ws.sent.filter(p=>p.type==='session.update').length,1);
  assert.equal(h.run('realtimeSendingAudio'),false);
  assert.match(msg(h),/模型权限/);
  h.timers.get(h.run('realtimeConnectTimer'))();
  assert.equal(state(h),'error');
  assert.match(msg(h),/模型没有确认/);
  assert.ok(ws.closed && h.graphs.every(g=>g.closed));
});

test('denied microphone and interrupted capture leave no resource behind and allow retry',async()=>{
  const h=setup();await h.run('loadRealtimeModels()');
  const original=h.context.navigator.mediaDevices.getUserMedia;
  h.context.navigator.mediaDevices.getUserMedia=async()=>{throw Object.assign(Error(),{name:'NotAllowedError'});};
  await tap(h);await h.settle(()=>state(h)==='error');
  assert.match(msg(h),/权限/);
  assert.ok(h.graphs[0].closed);
  h.context.navigator.mediaDevices.getUserMedia=original;
  await tap(h);await h.settle(()=>state(h)==='listening');
  h.tracks.at(-1).readyState='ended';
  for(const callback of [...h.timers.values()]) {
    if(state(h)==='error')break;
    callback();
  }
  assert.equal(state(h),'error');
  assert.ok(h.tracks.every(t=>t.stopped)&&h.graphs.every(g=>g.closed));
  await tap(h);await h.settle(()=>state(h)==='listening');
  await tap(h,'conversation-end');
  assert.ok(h.tracks.every(t=>t.stopped)&&h.graphs.every(g=>g.closed));
});

test('speech synthesis blocked after async response releases controls and supports user-tap replay',async()=>{
  const h=setup();await h.run('loadRealtimeModels()');
  h.context.SpeechSynthesisUtterance=class {constructor(text){this.text=text;}};
  const spoken=[];
  h.context.speechSynthesis={getVoices:()=>[{lang:'zh-CN',localService:true}],speak:item=>spoken.push(item),cancel(){}};
  h.run("sendRealtimeTextPrompt('你好')");
  await h.settle(()=>state(h)==='speaking');
  h.timers.get(h.run('voiceTurn.timer'))();
  assert.equal(state(h),'turn-ready');
  assert.equal(h.element('conversation-replay').hidden,false);
  await tap(h,'conversation-replay');
  assert.equal(spoken.length,2);
  spoken[0].onend();
  assert.equal(state(h),'speaking');
  spoken[1].onstart();spoken[1].onend();
  assert.equal(state(h),'turn-ready');
  assert.equal(h.tracks.length,0);
});
