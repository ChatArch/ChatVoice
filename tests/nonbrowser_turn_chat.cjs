const {test} = require('node:test');
const {harness, json, deferred, assert} = require('./nonbrowser_harness.cjs');

function setup() {
  const app = harness();
  app.run("storageMode='account'; authUser={id:'test'}; csrfToken='test'; localQwenAsr=true; switchProductView('conversation')");
  app.element('conversation-model').value='turn-chat';
  app.respond = async (url, opts) => {
    if (url === '/api/realtime/turn') return json({text:'回答'});
    if (opts.method === 'PUT') return json({...JSON.parse(opts.body), id:url.split('/').pop()});
    throw Error(url);
  };
  return app;
}

async function begin(app) {
  const before = app.sockets.length;
  await app.element('conversation-main').click();
  await app.settle(() => app.sockets.length > before);
  const ws=app.sockets.at(-1);
  await ws.open();
  assert.match(ws.url,/\/ws\/asr\/stream$/);
  assert.equal(ws.sent[0].channel,'auto');
  ws.message({demo_event:'asr.stream.started',channel:'api-server'});
  return ws;
}

function complete(ws) {
  ws.message({demo_event:'asr.stream.result',board_event:{text:'你'}});
  ws.message({demo_event:'asr.stream.result',board_event:{text:'你好'}});
  ws.message({demo_event:'asr.stream.done',final:true});
}

test('pause after speech sends one finish and releases the microphone before local readback', async()=>{
  const app=setup();
  app.context.SpeechSynthesisUtterance=class{constructor(text){this.text=text;}};
  let utterance;
  app.context.speechSynthesis={getVoices:()=>[{lang:'zh-CN',localService:true}],speak:item=>{utterance=item;},cancel(){}};
  const ws=await begin(app);
  // A queued callback can arrive after auto-submit has disconnected the processor.
  const input=app.run('realtimeInputProcessor.onaudioprocess');
  for (const energy of [.08,.08,...Array(16).fill(0)]) {
    input({inputBuffer:{getChannelData:()=>new Float32Array(4096).fill(energy)}});
  }
  assert.equal(ws.sent.filter(packet=>packet.type==='asr.stream.finish').length,1);
  assert.ok(app.tracks[0].stopped);
  complete(ws);
  await app.settle(()=>utterance);
  assert.ok(ws.closed);
  assert.equal(utterance.text,'回答');
  assert.equal(app.run('realtimeState'),'speaking');
  const request=app.requests.find(item=>item.url==='/api/realtime/turn');
  assert.equal(request.headers['X-CSRF-Token'],'test');
  assert.deepEqual(JSON.parse(request.body).messages,[{role:'user',text:'你好'}]);
  utterance.onend();
  assert.equal(app.run('realtimeState'),'turn-ready');
  assert.ok(app.run("switchProductView('meeting')"));
});

test('manual submit, a second question and text-only fallback use the same account record',async()=>{
  const app=setup();
  app.context.speechSynthesis={getVoices:()=>[{lang:'zh-CN',localService:false}],speak:()=>assert.fail('no cloud TTS')};
  for (let i=0; i<2; i++) {
    const ws=await begin(app);
    await app.element('conversation-main').click();
    assert.equal(ws.sent.at(-1).type,'asr.stream.finish');
    complete(ws);
    await app.settle(()=>app.run('realtimeState')==='turn-ready');
  }
  assert.equal(app.element('conversation-replay').hidden,true,'network-only voices cannot replay a private answer');
  assert.equal(app.run('realtimeMessages.length'),4);
  const req=app.requests.filter(item=>item.url==='/api/realtime/turn');
  assert.equal(JSON.parse(req[1].body).messages.length,3);
  await app.element('conversation-end').click();
  assert.equal(app.run('realtimeState'),'ended');
  assert.ok(app.tracks.every(t=>t.stopped));
});

test('End aborts an outstanding answer, late replies do not speak or reopen a socket',async()=>{
  const app=setup(), gate=deferred();
  app.respond=async()=>gate.promise;
  app.run("sendRealtimeTextPrompt('合成问题')");
  await app.settle(()=>app.requests.length>0);
  await app.element('conversation-end').click();
  assert.ok(app.requests[0].signal.aborted);
  gate.resolve(json({text:'迟到'}));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(app.run('realtimeMessages.length'),1);
  assert.equal(app.run('realtimeState'),'ended');
  assert.equal(app.tracks.length,0);
});

test('guests cannot start and an unexpected cloud route receives no audio',async()=>{
  const app=setup();
  app.run("storageMode='guest'");
  await app.element('conversation-main').click();
  assert.equal(app.tracks.length,0);
  app.run("storageMode='account'; localQwenAsr=false");
  await app.element('conversation-main').click();
  await app.settle(()=>app.sockets.length);
  const ws=app.sockets[0]; await ws.open();
  ws.message({demo_event:'asr.stream.started',channel:'api-server'});
  assert.equal(ws.sent.length,1);
  assert.equal(app.run('realtimeState'),'error');
  assert.ok(app.tracks[0].stopped);
});
