const {test} = require('node:test');
const {harness, assert, deferred, json} = require('./nonbrowser_harness.cjs');

function conversationApp() {
  const app = harness();
  app.run("storageMode = 'guest'; switchProductView('conversation')");
  return app;
}

async function connect(app) {
  const initial = app.sockets.length;
  await app.element('conversation-main').click();
  await app.settle(() => app.sockets.length > initial);
  const socket = app.sockets.at(-1);
  await socket.open();
  socket.message({demo_event: 'proxy.connected'});
  socket.message({demo_event: 'upstream.event', event: {type: 'session.updated'}});
  assert.equal(app.run('realtimeState'), 'listening');
  return socket;
}

test('ending before microphone permission does not start a hidden conversation or persist an empty row', async () => {
  const app = conversationApp();
  const pending = deferred();
  let asked = false, stopped = false;
  app.context.navigator.mediaDevices.getUserMedia = async () => { asked = true; return pending.promise; };
  app.run("sendRealtimeTextPrompt('取消发送')");
  await app.settle(() => asked);
  await app.element('conversation-end').click();
  assert.ok(app.run("switchProductView('studio')"));
  pending.resolve({getTracks: () => [{stop(){stopped = true;}}]});
  await app.settle(() => stopped);
  assert.equal(app.run('pendingRealtimePrompt'), '');
  assert.equal(app.run('realtimeState'), 'ended');
  assert.equal(app.run('activeConversationId'), null);
  assert.equal(app.sockets.length, 0);
  assert.ok(app.graphs.every(g => g.closed));
});

test('a late microphone from the previous request is discarded without tearing down the new session', async () => {
  const app = conversationApp();
  const pending = deferred();
  const original = app.context.navigator.mediaDevices.getUserMedia;
  let stopped = false;
  app.context.navigator.mediaDevices.getUserMedia = () => {
    app.context.navigator.mediaDevices.getUserMedia = original;
    return pending.promise;
  };
  await app.element('conversation-main').click();
  await app.settle(() => app.context.navigator.mediaDevices.getUserMedia === original);
  await app.element('conversation-end').click();
  const current = await connect(app);
  pending.resolve({getTracks: () => [{stop(){stopped = true;}}]});
  await app.settle(() => stopped);
  assert.equal(app.run('realtimeSocket'), current);
  assert.equal(app.sockets.length, 1);
  assert.ok(!app.tracks[0].stopped);
  await app.element('conversation-end').click();
});

test('service errors release both audio contexts even without a websocket close; stale callbacks cannot poison a retry', async () => {
  const app = conversationApp();
  const old = await connect(app);
  const lateClose = old.onclose, lateMessage = old.onmessage, lateError = old.onerror;
  old.message({demo_event:'upstream.event', event:{type:'error',error:{message:'故障'}}});
  assert.ok(old.closed);
  assert.ok(app.tracks.every(track => track.stopped));
  assert.ok(app.graphs.every(g => g.closed));
  assert.equal(app.run('realtimeState'), 'error');
  const fresh = await connect(app);
  lateClose(); lateError();
  lateMessage({data:JSON.stringify({demo_event:'proxy.error',message:'已过期'})});
  assert.equal(app.run('realtimeState'), 'listening');
  assert.equal(app.run('realtimeSocket'), fresh);
  assert.ok(!app.tracks.at(-1).stopped);
  assert.equal(app.run('realtimeConnectTimer'), null);
  await app.element('conversation-end').click();
});

test('an unresponsive session times out, frees the microphone and allows navigation', async () => {
  const app = conversationApp();
  await app.element('conversation-main').click();
  await app.settle(() => app.sockets.length > 0);
  await app.sockets[0].open();
  app.timers.get(app.run('realtimeConnectTimer'))();
  assert.equal(app.run('realtimeState'), 'error');
  assert.ok(app.sockets[0].closed);
  assert.ok(app.tracks.every(track => track.stopped));
  assert.ok(app.run("switchProductView('meeting')"));
});

test('ending keeps the final readable draft, discards empty indicators and deleting the last record leaves the list empty', async () => {
  const app = conversationApp();
  const socket = await connect(app);
  socket.message({demo_event:'upstream.event', event:{type:'input_audio_buffer.speech_started'}});
  socket.message({demo_event:'upstream.event', event:{type:'response.created'}});
  socket.message({demo_event:'transcript.delta', phase:'delta', role:'assistant', text:'已收到的文字'});
  await app.element('conversation-end').click();
  await app.run('saveActiveConversation()');
  const id = app.run('activeConversationId');
  const rows = app.stores.get('conversations');
  assert.equal(rows.size, 1);
  assert.equal(rows.get(id).messages.length, 1);
  assert.equal(rows.get(id).messages[0].text, '已收到的文字');
  await app.run('deleteConversationRecord(activeConversationId)');
  assert.equal(rows.size, 0);
  assert.equal(app.run('activeConversationId'), null);
  assert.equal(app.run('conversationIndex.length'), 0);
  assert.equal(app.run('conversationSaveTimer'), null);
  assert.match(app.element('meeting-groups').innerHTML, /还没有对话/);
  await app.run('createNewConversation()');
  assert.equal(rows.size, 0, 'an empty composer has no history row yet');
});

test('an active conversation cannot be deleted and its final queued save cannot recreate it after deletion', async () => {
  const app = conversationApp();
  await connect(app);
  app.run("sendRealtimeTextPrompt('你好')");
  await app.run('saveActiveConversation()');
  await app.run('deleteConversationRecord(activeConversationId)');
  const rows = app.stores.get('conversations');
  assert.equal(rows.size, 1);
  assert.match(app.element('toast').textContent, /请先结束/);
  await app.element('conversation-end').click();
  app.transactionControl.holdWrites = true;
  const writing = app.run('saveActiveConversation()');
  await app.settle(() => app.transactions.some(tx => !tx.completed && tx.requestSucceeded));
  const deletion = app.run('deleteConversationRecord(activeConversationId)');
  assert.equal(await app.run('saveActiveConversation()'), false);
  await app.element('conversation-main').click();
  assert.equal(app.run('realtimeState'), 'ended');
  app.transactionControl.holdWrites = false;
  app.transactions.at(-1).commit();
  await Promise.all([writing, deletion]);
  assert.equal(rows.size, 0);
  assert.equal(app.run('activeConversationId'), null);
});

test('a failed save blocks new, open and restart without discarding the current transcript', async () => {
  const app = conversationApp();
  app.run("storageMode='account'; authUser={id:'demo'}; csrfToken='demo'");
  await connect(app);
  app.run("sendRealtimeTextPrompt('待保存')");
  await app.element('conversation-end').click();
  app.respond = async () => json({}, 500);
  const id = app.run('activeConversationId');
  await app.run('createNewConversation()');
  await app.run("openConversation('another')");
  await app.run('startRealtimeConversation()');
  assert.equal(app.sockets.length, 1);
  assert.equal(app.run('activeConversationId'), id);
  assert.equal(app.run('realtimeMessages[0].text'), '待保存');
  assert.ok(app.requests.every(req => req.method === 'PUT'));
});

for (const mode of ['guest', 'account']) {
  test(mode + ' stale saves after deletion in another window leave text exportable without recreating the record', async () => {
    const app = conversationApp();
    if (mode === 'account') {
      app.run("storageMode='account';authUser={id:'test'};csrfToken='demo'");
      app.respond = async (url, options) => options.headers['If-Match'] === '*'
        ? json({},412) : json({...JSON.parse(options.body),id:url.split('/').pop()});
    }
    app.run("ensureActiveConversation();realtimeMessages=[{role:'user',text:'临时发言',final:true}]");
    const id = app.run('activeConversationId');
    assert.ok(await app.run('saveActiveConversation()'));
    if (mode === 'guest') app.stores.get('conversations').delete(id);
    const first = app.run('saveActiveConversation()');
    const queued = app.run('saveActiveConversation()');
    assert.equal(await first, false);
    await queued;
    assert.equal(app.run('conversationIndex.length'),0);
    assert.equal(app.run('realtimeMessages[0].text'),'临时发言');
    if (mode === 'guest') assert.ok(!app.stores.get('conversations').has(id));
    else {
      assert.equal(app.requests.length,2);
      assert.equal(app.requests[0].headers['If-Match'],undefined);
      assert.equal(app.requests[1].headers['If-Match'],'*');
      assert.ok(app.requests.every(item=>item.signal));
    }
    await app.run('createNewConversation()');
    assert.equal(app.run('activeConversationId'),null);
  });
}
