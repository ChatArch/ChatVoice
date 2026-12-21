const {test} = require('node:test');
const {harness, json, deferred, assert} = require('./nonbrowser_harness.cjs');

const id = 'saved-meeting';
const read = h => h.run('({id:activeMeetingId, elapsed:elapsedSeconds, text:transcriptText(), generation:meetingAudioGeneration, capture:meetingCaptureState})');
async function scenario(mode='account', interrupted=false, retain=false) {
  const h = harness();
  h.row = {id, title:'我的标题', duration_seconds:37, audio_generation:2,
    created_at:'2026-11-01T00:00:00Z',updated_at:'2026-11-01T00:05:00Z',
    transcript_segments:[{text:'相同的话。',speaker:'说话人 1',time:'00:03'}],tags:['周会'],
    todo_markdown:'- [ ] 上次待办',summary_title:'手写',summary_content:'手写纪要',summary_customized:true,
    meeting_mode:retain?'recording':'recognition', mode_locked:true,capture_state:interrupted?'started':'finished',
    audio_assets:retain?[{id:'prior-audio'}]:[]};
  h.respond = async (url, options={}) => {
    if (url==='/api/meetings' || url==='/api/conversations' || url==='/api/heartbeat') return json({});
    if (url.endsWith('/capture/resume')) {
      const request = JSON.parse(options.body);
      assert.equal(request.expected_updated_at,h.row.updated_at);
      assert.equal(request.expected_generation,h.row.audio_generation);
      assert.equal(request.recover,interrupted);
      assert.equal(request.meeting_mode,h.row.meeting_mode);
      h.row={...h.row,capture_state:'started',audio_generation:h.row.audio_generation+1};
      return json({meeting:h.row,duplicate:false});
    }
    if (url.endsWith('/capture/start')) return json({meeting:h.row,duplicate:true});
    if (url.endsWith('/capture/finish')) {
      h.row.capture_state='finished';
      return json({meeting:h.row});
    }
    if (url.endsWith('/audio')) {
      assert.equal(options.body.get('generation'),String(h.row.audio_generation));
      const asset={id:'audio-'+h.row.audio_generation};
      h.row.audio_assets.push(asset);
      return json({audio:asset},201);
    }
    assert.equal(url,'/api/meetings/'+id);
    if (options.method==='PUT') {
      const body=JSON.parse(options.body);
      assert.equal(body.expected_generation,h.row.audio_generation);
      assert.equal(body.expected_updated_at,h.row.updated_at);
      h.row={...h.row,...body};
    }
    return json(h.row);
  };
  await h.run("activateStorageMode('"+mode+"',{id:'user'},'csrf')");
  if (mode==='guest') h.stores.get('meetings').set(id,structuredClone(h.row));
  assert.ok(await h.run("openMeeting('"+id+"')"));
  return h;
}

for (const mode of ['guest','account']) {
  test(mode+' keeps the same record, duration and repeated words on each continuation',async()=>{
    const h=await scenario(mode);
    for (const generation of [3,4]) {
      await h.element('record-toggle').click();
      const ws=h.sockets.at(-1);
      await ws.open();
      assert.equal(h.run('recordingPassSeconds'),0);
      assert.equal(read(h).generation,generation);
      assert.equal(read(h).id,id);
      const start=read(h).elapsed;
      h.run('elapsedSeconds+=8');
      ws.message({demo_event:'asr.stream.result',result:{corrected_text:'相同的话。'}});
      await h.element('record-toggle').click();
      assert.ok(await h.run("openMeeting('saved-meeting')"));
      assert.equal(h.run('recorderState'),'paused');
      await h.element('record-toggle').click();
      assert.equal(h.sockets.at(-1),ws);
      await h.element('finish-recording').click();
      ws.message({demo_event:'asr.stream.done',final:true});
      await h.settle(()=>!h.run('meetingCaptureFinalizing'));
      assert.equal(h.run('meetingFinishFailed || meetingConflict'),false);
      assert.equal(h.element('record-toggle').getAttribute('aria-label'),'继续录音');
      assert.ok(await h.run("openMeeting('saved-meeting')"));
      assert.equal(read(h).elapsed,start+8);
      assert.equal(read(h).text.split('\n').length,generation-1);
      assert.equal(h.run('summaryContent()'),'手写纪要');
      assert.equal(h.run('todoContent()'),'- [ ] 上次待办');
      assert.equal(h.element('meeting-title').value,'我的标题');
      assert.ok(h.tracks.every(track=>track.stopped));
    }
  });

  test(mode+' interrupted history stays read-only until takeover, editing does not open a mic',async()=>{
    const h=await scenario(mode,true);
    assert.ok(h.element('meeting-title').readOnly && h.element('reset-recording').disabled);
    h.context.confirm=()=>false;
    await h.element('record-toggle').click();
    assert.equal(read(h).generation,2);
    assert.equal(h.sockets.length,0);
    h.context.confirm=()=>true;
    await h.element('recover-editing').click();
    assert.equal(read(h).capture,'finished');
    assert.equal(h.element('meeting-title').readOnly,false);
    assert.equal(h.sockets.length+h.tracks.length,0);
    h.element('meeting-title').value='恢复编辑';
    assert.equal(await h.run('saveActiveMeeting()'),true);
    assert.ok(await h.run("openMeeting('saved-meeting')"));
    assert.equal(h.element('meeting-title').value,'恢复编辑');
  });

  test(mode+' refuses stale takeover without opening a microphone',async()=>{
    const h=await scenario(mode);
    if (mode==='guest') h.stores.get('meetings').get(id).audio_generation++;
    else {
      const previous=h.respond;
      h.respond=(url,opts)=>url.endsWith('/capture/resume')?json({detail:'已更新'},409):previous(url,opts);
    }
    await h.element('record-toggle').click();
    assert.equal(h.sockets.length,0);
    assert.equal(h.element('meeting-conflict').hidden,false);
    assert.equal(read(h).text,'相同的话。');
    await h.element('reload-meeting').click();
    assert.equal(h.element('meeting-conflict').hidden,true);
  });
}

test('double click and retry after a lost resume response reuse one capture',async()=>{
  const h=await scenario('account',false,true);
  const previous=h.respond, hold=deferred(), claims=[];
  h.respond=async(url,opts)=>{
    if(!url.endsWith('/capture/resume')) return previous(url,opts);
    claims.push(opts.body);
    if(claims.length===1) {
      await previous(url,opts);
      await hold.promise;
      throw new Error('lost');
    }
    return json({meeting:h.row,duplicate:true});
  };
  const first=h.element('record-toggle').click();
  await h.settle(()=>claims.length===1);
  await h.element('record-toggle').click();
  assert.equal(claims.length,1);
  hold.resolve();await first;
  assert.equal(h.sockets.length,0);
  await h.element('record-toggle').click();
  assert.equal(claims[0],claims[1]);
  assert.equal(h.sockets.length,1);
  await h.sockets[0].open();
  assert.equal(read(h).generation,3);
  await h.element('finish-recording').click();
  h.sockets[0].message({demo_event:'asr.stream.done',final:true});
  await h.settle(()=>!h.run('meetingCaptureFinalizing'));
  assert.equal(h.run('meetingFinishFailed || !!retainedAudioError'),false);
  assert.match(h.element('meeting-audio-assets').innerHTML,/prior-audio.*audio-3/);
  assert.equal(h.requests.filter(item=>item.url.endsWith('/audio')).length,1);
});

test('a failed second microphone grant retries without creating a third segment',async()=>{
  const h=await scenario('account',false,true);
  const get=h.context.navigator.mediaDevices.getUserMedia;
  h.context.navigator.mediaDevices.getUserMedia=async()=>{throw new Error('mic');};
  await h.element('record-toggle').click();
  await h.sockets[0].open();
  assert.equal(h.run('recorderState'),'error');
  h.context.navigator.mediaDevices.getUserMedia=get;
  await h.element('record-toggle').click();
  await h.sockets[1].open();
  const calls=h.requests.filter(r=>r.url.includes('/capture/'));
  assert.equal(calls.length,2);
  assert.equal(JSON.parse(calls[0].body).capture_token,JSON.parse(calls[1].body).capture_token);
  assert.equal(read(h).generation,3);
  assert.equal(h.run('recorderState'),'recording');
});
