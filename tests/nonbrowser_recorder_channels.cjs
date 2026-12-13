const { test } = require('node:test');
const { harness, json, deferred, assert } = require('./nonbrowser_harness.cjs');

const preference = 'speakr.asr.channel.v1';
const channelCatalog = {
  default: 'auto',
  channels: { auto: {}, 'volcengine-plan': {}, 'funasr-gpu': {}, 'funasr-cpu': {} },
  stream_policy: {},
};

function recorderApp(mode = 'guest') {
  const app = harness();
  app.respond = async (url, options = {}) => {
    if (url === '/api/heartbeat') return json({ ok: true });
    if (options.method === 'PUT' && url.startsWith('/api/meetings/')) {
      return json({ id: url.split('/').at(-1), ...JSON.parse(options.body), audio_assets: [] });
    }
    if (options.method === 'POST' && url.endsWith('/capture/start')) {
      return json({ meeting: { capture_state: 'started', mode_locked: true } });
    }
    if (options.method === 'POST' && url.endsWith('/capture/finish')) {
      return json({ meeting: { capture_state: 'finished' } });
    }
    throw new Error('Unexpected recorder-channel fixture request ' + url);
  };
  app.run("storageMode = '" + mode + "'; authUser = " + (mode === 'account' ? "{id:'offline'}" : 'null') +
    "; csrfToken = 'csrf'; resetSession({ persist: false }); showingDemo = false;");
  return app;
}

async function stopRecording(app) {
  await app.element('reset-recording').click();
  assert.ok(app.sockets.every(socket => socket.closed), 'owned sockets must close');
  assert.ok(app.tracks.every(track => track.stopped), 'owned microphone tracks must stop');
  assert.ok(app.graphs.every(graph => graph.closed), 'owned audio contexts must close');
}

test('One recorder-page selector remains outside Settings on both home and meeting views', async () => {
  const app = recorderApp();
  const shell = app.element('recorder-shell');
  const panel = app.element('recorder-channel-panel');
  const select = app.element('asr-channel');
  for (const id of ['asr-channel', 'asr-channel-hint', 'asr-route-status']) {
    assert.equal(app.document.querySelectorAll('#' + id).length, 1, id + ' must be unique');
  }
  assert.equal(panel.parentNode, shell);
  assert.ok(panel.contains(select));
  assert.ok(panel.contains(app.element('asr-channel-hint')));
  assert.ok(panel.contains(app.element('asr-route-status')));
  assert.equal(app.element('settings-dialog').contains(select), false);
  await app.run("activateStorageMode('guest')");
  assert.ok(shell.classList.contains('home'));
  assert.equal(panel.hidden, false);
  await app.run('createNewMeeting()');
  assert.equal(shell.classList.contains('home'), false);
  assert.equal(panel.hidden, false);
  assert.equal(app.element('asr-channel'), select);
});

test('Changing the recorder selector persists its value and status refresh keeps it', async () => {
  const app = harness();
  app.respond = async url => {
    if (url === '/api/asr/channels') return json(channelCatalog);
    if (url.startsWith('/api/asr/health?')) {
      const selected = new URL('https://fixture.test' + url).searchParams.get('selected');
      return json({ selected, actual: selected === 'auto' ? 'funasr-gpu' : selected,
        plan: { configured: true, state: 'stale' } });
    }
    if (url === '/api/status?models=0') return json({ asr_health: { status: 'ready', recent: {} } });
    if (url === '/api/heartbeat') return json({ ok: true, asr: { status: 'ready', recent: {} } });
    return json({});
  };
  await app.run('refreshStatus()');
  app.element('asr-channel').value = 'funasr-cpu';
  await app.element('asr-channel').dispatch('change');
  assert.equal(app.localValues.get(preference), 'funasr-cpu');
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-channel').value, 'funasr-cpu');
  assert.match(app.element('asr-route-status').textContent, /本地 CPU/);
});

test('The actual recording handler sends the selected recognition channel in its WebSocket start', async () => {
  const app = recorderApp();
  app.element('asr-channel').value = 'funasr-cpu';
  await app.element('record-toggle').click();
  assert.equal(app.sockets.length, 1);
  const socket = app.sockets[0];
  await socket.open();
  assert.equal(socket.sent[0].type, 'asr.stream.start');
  assert.equal(socket.sent[0].channel, 'funasr-cpu');
  assert.equal(app.run('recorderState'), 'recording');
  await stopRecording(app);
  assert.equal(app.element('asr-channel').disabled, false);
});

test('A recording snapshots its channel before asynchronous saving and socket opening', async () => {
  const app = recorderApp('account');
  const saved = deferred();
  const original = app.respond;
  let held = false;
  app.respond = async (url, options = {}) => {
    if (options.method === 'PUT' && !held) {
      held = true;
      await saved.promise;
      return json({ id: url.split('/').at(-1), ...JSON.parse(options.body), audio_assets: [] });
    }
    return original(url, options);
  };
  app.element('asr-channel').value = 'volcengine-plan';
  const starting = app.element('record-toggle').click();
  await app.settle(() => held);
  assert.equal(app.element('asr-channel').disabled, true);
  app.element('asr-channel').value = 'funasr-gpu';
  saved.resolve();
  await starting;
  assert.equal(app.sockets.length, 1);
  app.element('asr-channel').value = 'funasr-cpu';
  await app.sockets[0].open();
  assert.equal(app.sockets[0].sent[0].channel, 'volcengine-plan');
  await stopRecording(app);
});

test('Import snapshots its selected channel before saving the existing meeting', async () => {
  const app = recorderApp('account');
  app.run("activeMeetingId = 'previous'; activeMeetingCreatedAt = '2026-12-02T00:00:00Z'; showingDemo = false;");
  const saved = deferred();
  let held = false;
  let imported;
  app.respond = async (url, options = {}) => {
    if (options.method === 'PUT') {
      held = true;
      await saved.promise;
      return json({ id: 'previous', ...JSON.parse(options.body), audio_assets: [] });
    }
    if (options.method === 'POST' && url.endsWith('/import')) {
      imported = options.body;
      return json({ detail: 'synthetic provider rejection' }, 502);
    }
    if (options.method === 'DELETE' && url.startsWith('/api/meeting-imports/')) return json({ cancelled: true });
    throw new Error('Unexpected import fixture request ' + url);
  };
  app.context.importFixture = Object.assign(new Blob(['synthetic-audio'], { type: 'audio/wav' }), { name: 'fixture.wav' });
  app.element('asr-channel').value = 'funasr-gpu';
  const importing = app.run('importMeetingAudio(importFixture)');
  await app.settle(() => held);
  assert.equal(app.element('asr-channel').disabled, true);
  app.element('asr-channel').value = 'volcengine-plan';
  saved.resolve();
  await importing;
  assert.ok(imported, 'the actual import handler must submit a multipart request');
  assert.equal(imported.get('channel'), 'funasr-gpu');
  assert.equal(imported.get('file').name, 'fixture.wav');
  assert.equal(app.run('meetingImportRunning'), false);
  assert.equal(app.element('asr-channel').disabled, false);
});

test('Recognition choice locks through every capture/import phase and unlocks when idle', () => {
  const app = recorderApp();
  for (const state of ['connecting', 'recording', 'paused', 'finishing']) {
    app.run("recorderState = '" + state + "'; updateAudioRetentionUi()");
    assert.equal(app.element('asr-channel').disabled, true, state);
    assert.match(app.element('asr-channel-hint').textContent, /结束后/);
  }
  app.run("recorderState = 'idle'; updateAudioRetentionUi()");
  for (const flag of ['meetingCaptureStarting', 'meetingCaptureFinalizing', 'meetingImportRunning']) {
    app.run(flag + ' = true; updateAudioRetentionUi()');
    assert.equal(app.element('asr-channel').disabled, true, flag);
    app.run(flag + ' = false; updateAudioRetentionUi()');
    assert.equal(app.element('asr-channel').disabled, false, flag + ' cleared');
  }
});

test('Fixed-channel failure stays a failure while automatic routing still explains fallback', () => {
  const app = recorderApp();
  app.element('asr-channel').value = 'volcengine-plan';
  app.run("renderAsrRouteStatus({ selected: 'volcengine-plan', actual: 'volcengine-plan', fallback_reason: 'quota', plan: { configured: true, state: 'unavailable' } })");
  const fixed = app.element('asr-route-status').textContent;
  assert.match(fixed, /额度|不可用/);
  assert.doesNotMatch(fixed, /后备|已改用|已回退/);
  app.element('asr-channel').value = 'auto';
  app.run("renderAsrRouteStatus({ selected: 'auto', actual: 'funasr-gpu', fallback_reason: 'quota', plan: { configured: true, state: 'unavailable' } })");
  assert.match(app.element('asr-route-status').textContent, /本地 GPU/);
  assert.match(app.element('asr-route-status').textContent, /后备|已改用|回退/);
});

test('Settings jumps to and focuses the existing recorder selector without creating a meeting', async () => {
  const app = recorderApp();
  app.run("activeProductView = 'studio'; activeMeetingId = null; $('settings-dialog').showModal()");
  let scrolled = 0, focused = 0;
  app.element('asr-channel').scrollIntoView = () => { scrolled++; };
  app.element('asr-channel').focus = () => { focused++; };
  await app.element('open-recorder-channel').click();
  assert.equal(app.element('settings-dialog').open, false);
  assert.equal(app.run('activeProductView'), 'meeting');
  assert.equal(app.run('activeMeetingId'), null);
  assert.equal(scrolled, 1);
  assert.equal(focused, 1);
});
