const {test} = require('node:test');
const {harness, json, deferred, assert} = require('./nonbrowser_harness.cjs');

async function phone() {
  const h = harness();
  h.context.navigator.userAgent='Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile Safari';
  h.respond = async (url, options) => {
    if (url.startsWith('/api/asr/segment?')) {
      assert.equal(options.headers['Content-Type'],'application/octet-stream');
      assert.equal(options.redirect,'error');
      return json({text:'移动转写。',channel:'api-server'});
    }
    return json({ok:true,content:'会议摘要'});
  };
  await h.run("activateStorageMode('guest');");
  await h.run("createNewMeeting()");
  h.run("segmentPolicy={http_segments:true,segment_channel:'api-server'};localQwenAsr=true");
  h.element('asr-channel').value='auto';
  return h;
}
function feed(h,count=1,value=.06) {
  for(let i=0; i<count; i++) h.run('audioProcessor.onaudioprocess({inputBuffer:{getChannelData:()=>new Float32Array(4800).fill('+value+')}})');
}
async function start(h){
  await h.element('record-toggle').click();
  await h.settle(()=>h.run('recorderState')==='recording');
  assert.equal(h.sockets.length,0);
}
const sent=h=>h.requests.filter(x=>x.url.startsWith('/api/asr/segment?'));

test('iPhone gets a synchronous microphone request, sends PCM over HTTPS and keeps the last words in view',async()=>{
  const h=await phone();
  const starting=h.element('record-toggle').click();
  assert.equal(h.tracks.length,1);
  assert.equal(h.graphs.length,1);
  await starting;await h.settle(()=>h.run('recorderState')==='recording');
  assert.equal(h.sockets.length,0);
  assert.equal(h.run('asrStartTimeoutTimer'),null);
  feed(h,32);feed(h,1,0);
  await h.settle(()=>h.run('transcriptText()')==='移动转写。');
  assert.equal(sent(h)[0].body.byteLength,33*3200);
  assert.match(h.element('status-message').textContent,/正在录音/);
  assert.ok(h.element('live-region').classList.contains('waiting-with-history'));
  feed(h,4);
  await h.element('record-toggle').click();
  await h.element('finish-recording').click();
  await h.settle(()=>h.run("meetingCaptureState==='finished' && !meetingCaptureFinalizing"));
  assert.equal(sent(h).length,2);
  assert.equal(sent(h)[1].body.byteLength,4*3200);
  assert.equal(h.run('transcriptText()'),'移动转写。\n移动转写。');
  assert.ok(h.tracks.every(t=>t.stopped));
});

test('permission can be cancelled and a late grant never enters the new recording',async()=>{
  const h=await phone(), permission=deferred();
  const get=h.context.navigator.mediaDevices.getUserMedia;
  h.context.navigator.mediaDevices.getUserMedia=()=>permission.promise;
  const starting=h.element('record-toggle').click();
  assert.equal(h.run('recorderState'),'connecting');
  assert.match(h.element('mic-feedback').textContent,/允许/);
  await h.element('finish-recording').click();
  await starting;
  assert.equal(h.run('meetingCaptureStarting'),false);
  h.context.navigator.mediaDevices.getUserMedia=get;
  await start(h);
  let stopped=false;
  permission.resolve({getTracks:()=>[{stop(){stopped=true;}}]});
  await h.settle(()=>stopped);
  assert.equal(h.run('recorderState'),'recording');
  assert.equal(h.tracks.at(-1).stopped,undefined);
});

test('denied permission is different from a silent device and permits an immediate retry',async()=>{
  const h=await phone();
  const get=h.context.navigator.mediaDevices.getUserMedia;
  h.context.navigator.mediaDevices.getUserMedia=()=>Promise.reject({name:'NotAllowedError'});
  await h.element('record-toggle').click();
  assert.equal(h.run('recorderState'),'error');
  assert.match(h.element('mic-feedback').textContent,/权限/);
  assert.ok(h.graphs[0].closed);
  h.context.navigator.mediaDevices.getUserMedia=get;
  await start(h);
  feed(h,51,0);
  assert.match(h.element('mic-feedback').textContent,/声音|麦克风/);
});

test('no audio callbacks releases an interrupted device; no words are declared saved',async()=>{
  const h=await phone();
  const RealDate=Date;
  let now=1700000000000;
  h.context.Date=class extends RealDate {static now(){return now;}};
  let check;
  const interval=h.context.setInterval;
  h.context.setInterval=(fn,ms)=>{if(!check)check=fn;return interval(fn,ms);};
  await start(h);
  h.graphs[0].state='interrupted';
  now+=5100;check();
  assert.equal(h.run('recorderState'),'error');
  assert.match(h.element('mic-feedback').textContent,/暂停|前台/);
  assert.equal(sent(h).length,0);
  assert.ok(h.tracks[0].stopped && h.graphs[0].closed);
});

test('pending responses stay ordered; cancel never applies a late segment to a new session',async()=>{
  const h=await phone(), hold=deferred();
  const fallback=h.respond;
  h.respond=(u,o)=>u.startsWith('/api/asr/segment?')?hold.promise:fallback(u,o);
  await start(h);
  feed(h,142);
  await h.settle(()=>sent(h).length===1);
  assert.equal(sent(h)[0].body.byteLength,224000);
  h.run("interruptActiveRecording({reason:'test'})");
  assert.ok(sent(h)[0].signal.aborted);
  hold.resolve(json({text:'过期',channel:'api-server'}));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(sent(h).length,1);
  assert.equal(h.run('transcriptText()'),'');
});

test('failed HTTP uploads stop capture and do not resend through a cloud provider',async()=>{
  const h=await phone();
  h.respond=()=>Promise.reject(new Error('offline'));
  await start(h);feed(h,70);
  await h.settle(()=>h.run('recorderState')==='error');
  assert.equal(sent(h).length,1);
  assert.match(h.element('mic-feedback').textContent,/网络/);
  assert.ok(h.tracks[0].stopped);
  assert.equal(h.sockets.length,0);
});

test('an explicit provider choice and desktop recording retain the WebSocket transport',async()=>{
  const h=await phone();
  h.run("openAsrTransport('doubao-web').close()");
  h.context.navigator.userAgent='Desktop';
  h.run("openAsrTransport('auto').close()");
  assert.equal(h.sockets.length,2);
});
