const {test} = require('node:test');
const {harness, json, assert, deferred} = require('./nonbrowser_harness.cjs');

async function start(mode = 'guest') {
  const h = harness();
  h.respond = async (url, options = {}) => {
    if (options.method === 'PUT') return json({id:url.split('/').at(-1),...JSON.parse(options.body)});
    if (url.endsWith('/capture/start')) return json({meeting:{capture_state:'started'}});
    if (url.endsWith('/capture/finish')) return json({meeting:{capture_state:'finished'}});
    if (url.endsWith('/polish')) return json({content:'纪要'});
    if (url === '/api/meetings') return json({meetings:[]});
    if (url === '/api/conversations') return json({conversations:[]});
    return json({});
  };
  await h.run("activateStorageMode('" + mode + "',{id:'test'},'csrf')");
  await h.run('createNewMeeting()');
  await h.element('record-toggle').click();
  await h.sockets[0].open();
  h.sockets[0].message({demo_event:'asr.stream.started',channel:'doubao-web',context_seconds:6});
  h.sockets[0].message({demo_event:'asr.stream.result',result:{corrected_text:'保留已显示的文字',stream:{revision_scope:'window',replace:true,final:false}}});
  return h;
}

for(const cause of ['close','error','timeout','done']) test('pause then end, switch immediately and preserve the last words on '+cause, async()=>{
  const h=await start();
  const id=h.run('activeMeetingId'), socket=h.sockets[0], late=socket.onmessage;
  await h.element('record-toggle').click();
  await h.element('finish-recording').click();
  assert.ok(h.tracks.every(t=>t.stopped));
  assert.equal(h.run("switchProductView('studio')"),true);
  if(cause==='close') socket.close();
  if(cause==='error') socket.message({demo_event:'asr.stream.error',message:'failed'});
  if(cause==='timeout') h.timers.get(h.run('finishFallbackTimer'))();
  if(cause==='done') socket.message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>!h.run('meetingCaptureFinalizing'));
  assert.equal(h.run('recorderState'),'ended');
  assert.equal(h.run('finishFallbackTimer'),null);
  assert.equal(h.element('asr-channel').disabled,false);
  late({data:JSON.stringify({demo_event:'asr.stream.result',result:{corrected_text:'晚到的消息'}})});
  assert.equal(h.run('transcriptText()'),'保留已显示的文字');
  assert.equal(h.stores.get('meetings').get(id).capture_state,'finished');
  if (cause!=='done') assert.match(h.element('status-message').textContent,/未确认|超时/);
});

test('lost finish acknowledgement retries the same token without restarting capture',async()=>{
  const h=await start('account'), original=h.respond;
  let count=0;
  h.respond=async(url,options)=>{
    if(url.endsWith('/capture/finish') && ++count===1) return json({detail:'暂时离线'},503);
    return original(url,options);
  };
  await h.element('finish-recording').click();
  h.sockets[0].message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>h.run('meetingFinishFailed'));
  assert.equal(h.element('retry-meeting-finish').hidden,false);
  await h.element('retry-meeting-finish').click();
  await h.settle(()=>h.run('meetingCaptureState')==='finished');
  const calls=h.requests.filter(r=>r.url.endsWith('/capture/finish'));
  assert.equal(calls.length,2);
  assert.equal(calls[0].body,calls[1].body);
  assert.equal(h.tracks.length,1);
});

test('new meeting clicked while finishing runs after final text is stored',async()=>{
  const h=await start(), id=h.run('activeMeetingId');
  await h.element('finish-recording').click();
  await h.element('quick-new-meeting').click();
  assert.equal(h.run('activeMeetingId'),id);
  h.sockets[0].message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>h.run('activeMeetingId')!==id);
  assert.equal(h.stores.get('meetings').get(id).capture_state,'finished');
  assert.equal(h.run('meetingCaptureState'),'blank');
});

test('pending deletion prevents duplicate delete and new saves',async()=>{
  const h=await start('account'), wait=deferred(), original=h.respond;
  h.respond=async(url,options)=>{
    if(options.method==='DELETE') return wait.promise;
    return original(url,options);
  };
  const deleting=h.run('deleteMeetingRecord(activeMeetingId)');
  await h.settle(()=>h.requests.some(r=>r.method==='DELETE'));
  await h.run('deleteMeetingRecord(activeMeetingId)');
  await h.run('saveActiveMeeting()');
  assert.equal(h.requests.at(-1).method,'DELETE');
  assert.equal(h.requests.filter(r=>r.method==='DELETE').length,1);
  wait.resolve(json({deleted:true}));
  await deleting;
  assert.equal(h.run('activeMeetingId'),null);
  assert.equal(h.run('meetingIndex.length'),0);
});

test('heartbeat extends the idle timer while waiting for a cold recognizer',async()=>{
  const h=await start();
  await h.element('finish-recording').click();
  const old=h.run('finishFallbackTimer');
  h.sockets[0].message({demo_event:'asr.stream.heartbeat',elapsed_ms:8000});
  assert.equal(h.timers.has(old),false);
  assert.ok(h.timers.has(h.run('finishFallbackTimer')));
  h.sockets[0].message({demo_event:'asr.stream.done',final:true});
  assert.equal(h.run('finishFallbackTimer'),null);
});

test('an upload failure leaves an exportable local copy of the recording',async()=>{
  const h=await start('account');
  h.sockets[0].message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>!h.run('meetingCaptureFinalizing'));
  await h.run('createNewMeeting()');
  await h.element('audio-retention-mode').click();
  await h.element('record-toggle').click();
  const socket=h.sockets.at(-1);
  await socket.open();
  await h.element('finish-recording').click();
  socket.message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>!h.run('retainedAudioSaving') && !h.run('meetingCaptureFinalizing'));
  assert.equal(h.element('recover-recording').hidden,false);
  assert.match(h.element('recover-recording').href,/^blob:/);
  h.context.confirm=()=>false;
  assert.equal(await h.run('createNewMeeting()'),false);
  h.context.confirm=()=>true;
  await h.run('createNewMeeting()');
  assert.equal(h.element('recover-recording').hidden,true);
});

test('a failed retry save does not erase the original capture token',async()=>{
  const h=await start('account');
  const token=h.run('meetingCaptureToken');
  h.sockets[0].close();
  const original=h.respond;
  h.respond=async (url,options)=>options.method==='PUT'?json({},503):original(url,options);
  await h.element('record-toggle').click();
  assert.equal(h.run('meetingCaptureToken'),token);
  h.respond=original;
  await h.element('record-toggle').click();
  assert.equal(h.sockets.length,2);
  assert.equal(h.run('meetingCaptureToken'),token);
});

test('a deleted guest meeting stays deleted after a stale tab autosaves and moves on',async()=>{
  const h=await start();
  h.sockets[0].message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>!h.run('meetingCaptureFinalizing'));
  const id=h.run('activeMeetingId');
  h.stores.get('meetings').delete(id);
  assert.equal(await h.run('saveActiveMeeting()'),false);
  assert.equal(h.run('meetingIndex.length'),0);
  assert.equal(h.run('transcriptText()'),'保留已显示的文字');
  assert.equal(await h.run('createNewMeeting()'),true);
  assert.equal(h.stores.get('meetings').has(id),false);
});
