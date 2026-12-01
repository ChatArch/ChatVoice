const { test } = require('node:test');
const { harness, json, assert, deferred } = require('./nonbrowser_harness.cjs');

test('Settings defaults to auto, preserves an explicit choice, and probes only on click', async () => {
  const app = harness();
  const channels = {
    default: 'auto', channels: {
      auto: { label: '自动（优先 Agent Plan）' },
      'volcengine-plan': { label: '火山 Agent Plan' },
      'funasr-gpu': { label: 'FunASR GPU' },
    }, stream_policy: {},
  };
  const health = { selected: 'auto', actual: 'funasr-gpu', fallback_reason: 'entitlement',
    plan: { state: 'unavailable', configured: true, functional: false, speech_verified: false } };
  app.respond = async (url, options) => {
    if (url === '/api/asr/channels') return json(channels);
    if (url === '/api/asr/health/probe') {
      assert.equal(options.method, 'POST');
      return json({ ...health, probe: { functional: false, speech_verified: false } });
    }
    if (url.startsWith('/api/asr/health')) return json(health);
    if (url === '/api/status?models=0') return json({ asr_health: { status: 'ready', recent: {} } });
    if (url === '/api/heartbeat') return json({ ok: true, asr: { status: 'ready', recent: {} } });
    return json({});
  };
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-channel').value, 'auto');
  assert.match(app.element('asr-route-status').textContent, /本地 GPU/);
  assert.match(app.element('asr-route-status').textContent, /套餐不可用/);
  assert.equal(app.requests.filter(item => item.url === '/api/asr/health/probe').length, 0);

  app.element('asr-channel').value = 'volcengine-plan';
  await app.element('asr-channel').dispatch('change');
  assert.equal(app.localValues.get('speakr.asr.channel.v1'), 'volcengine-plan');
  await app.run('refreshStatus()');
  assert.equal(app.element('asr-channel').value, 'volcengine-plan');
  await app.element('probe-asr-plan').click();
  assert.equal(app.requests.filter(item => item.url === '/api/asr/health/probe').length, 1);
});

test('Opening Settings refreshes cached route health without an active probe', async () => {
  const app = harness();
  app.element('asr-channel').value = 'auto';
  let state = 'stale';
  app.respond = async url => {
    if (url === '/api/channels' || url === '/api/heartbeat' || url === '/api/tokens') return json({});
    assert.ok(url.startsWith('/api/asr/health?'));
    return json({ selected: 'auto', actual: 'volcengine-plan', plan: { configured: true, state } });
  };
  await app.run('refreshAsrRouteStatus()');
  assert.match(app.element('asr-route-status').textContent, /未验证/);
  assert.doesNotMatch(app.element('asr-route-status').textContent, /可用/);
  state = 'healthy';
  await app.element('settings-menu').dispatch('click', { target: app.element('open-settings') });
  const healthReads = () => app.requests.filter(item => item.url.startsWith('/api/asr/health?')).length;
  assert.equal(healthReads(), 2, 'opening the dialog must read fresh cached health');
  assert.ok(app.requests.some(item => item.url === '/api/channels'), 'opening the dialog refreshes the channel list');
  await app.settle(() => app.element('asr-route-status').textContent.includes('可用'));
  assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
});

test('Model channel list shows kind, honest health, auto order and the route in effect', () => {
  const app = harness();
  const payload = {
    capabilities: [{ id: 'asr', label: '语音识别' }, { id: 'tts', label: '语音合成' }],
    routing: { asr: { order: ['volcengine-plan', 'api-server', 'funasr-gpu', 'funasr-cpu'], active: 'volcengine-plan' } },
    channels: [
      { id: 'volcengine-plan', capability: 'asr', kind: 'api', provider: '火山引擎', model: 'Seed ASR 流式', label: '火山语音识别', configured: true, auto: true, order: 1, active: true, health: { state: 'unverified', last_ok_at: null } },
      { id: 'api-server', capability: 'asr', kind: 'api', provider: 'HTTP 接口', model: 'HTTP ASR', label: '语音识别 API', configured: false, auto: true, order: 2, active: false, health: { state: 'unconfigured' } },
      { id: 'funasr-gpu', capability: 'asr', kind: 'local', provider: 'FunASR', model: 'SenseVoiceSmall', label: '本地 GPU', configured: true, auto: true, order: 3, active: false, health: { state: 'available', checked_at: Date.now() / 1000 } },
      { id: 'doubao-web', capability: 'asr', kind: 'api', provider: '豆包网页', model: '豆包识别', label: '豆包网页', configured: true, auto: false, order: null, active: false, experimental: true, health: { state: 'failed', reason: 'network' } },
      { id: 'tts-volcengine', capability: 'tts', kind: 'api', provider: '火山引擎', model: 'doubao-seed-tts-2.0', label: '语音合成', configured: true, auto: true, order: 1, active: true, health: { state: 'unverified' } },
    ],
  };
  app.run(`renderModelChannels(${JSON.stringify(payload)})`);
  const html = app.element('model-channels').innerHTML;
  const row = id => html.split('</li>').find(item => item.includes(`data-channel-id="${id}"`)) || '';
  assert.match(row('volcengine-plan'), /data-health="unverified"/);
  assert.match(row('volcengine-plan'), /未验证/);
  assert.doesNotMatch(row('volcengine-plan'), />可用/);
  assert.match(row('volcengine-plan'), /API/);
  assert.match(row('volcengine-plan'), /自动第 1 位/);
  assert.match(row('volcengine-plan'), /data-active="true"/);
  assert.match(row('api-server'), /未配置/);
  assert.match(row('api-server'), /data-active="false"/);
  assert.match(row('funasr-gpu'), /本地/);
  assert.match(row('funasr-gpu'), /data-health="available"/);
  assert.match(row('doubao-web'), /仅手动/);
  assert.match(row('doubao-web'), /异常/);
  assert.match(row('tts-volcengine'), /data-active="true"/);
  assert.doesNotMatch(html, /CHATVOICE_|sk-sp/);
  // The ASR row in effect follows this browser's route, e.g. a Plan fallback to the local GPU.
  app.element('asr-channel').value = 'auto';
  app.run(`renderAsrRouteStatus({ selected: 'auto', actual: 'funasr-gpu', fallback_reason: 'quota', plan: { configured: true, state: 'unavailable' } })`);
  const after = app.element('model-channels').innerHTML;
  const rowAfter = id => after.split('</li>').find(item => item.includes(`data-channel-id="${id}"`)) || '';
  assert.match(rowAfter('funasr-gpu'), /data-active="true"/);
  assert.match(rowAfter('volcengine-plan'), /data-active="false"/);
  assert.match(rowAfter('tts-volcengine'), /data-active="true"/);
});

test('An older route read cannot overwrite a newer selected channel', async () => {
  const app = harness();
  const pending = deferred();
  app.respond = async url => url.includes('selected=auto') ? pending.promise : json({ selected: 'funasr-gpu', actual: 'funasr-gpu', plan: { configured: true, state: 'healthy' } });
  app.element('asr-channel').value = 'auto';
  const old = app.run('refreshAsrRouteStatus()');
  app.element('asr-channel').value = 'funasr-gpu';
  await app.run('refreshAsrRouteStatus()');
  pending.resolve(json({ selected: 'auto', actual: 'volcengine-plan', plan: { configured: true, state: 'stale' } }));
  await old;
  assert.match(app.element('asr-route-status').textContent, /当前：本地 GPU/);
});

test('A manual Plan probe keeps the current fixed channel in route status', async () => {
  const app = harness();
  app.element('asr-channel').value = 'funasr-gpu';
  app.respond = async (url, options) => {
    if (url === '/api/asr/health/probe') {
      assert.equal(options.method, 'POST');
      return json({ selected: 'auto', actual: 'volcengine-plan', plan: { configured: true, state: 'healthy' }, probe: { functional: true } });
    }
    assert.ok(url.includes('selected=funasr-gpu'));
    return json({ selected: 'funasr-gpu', actual: 'funasr-gpu', plan: { configured: true, state: 'healthy' } });
  };
  await app.element('probe-asr-plan').click();
  assert.match(app.element('asr-route-status').textContent, /当前：本地 GPU/);
  assert.equal(app.element('asr-channel').value, 'funasr-gpu');
  assert.equal(app.requests.filter(item => item.method === 'POST').length, 1);
});

test('Cached health reading bounds body consumption and clears its timer', async () => {
  const app = harness();
  let signal;
  let bodyStarted = false;
  app.respond = async (_url, options) => {
    signal = options.signal;
    return { ok: true, json: () => {
      bodyStarted = true;
      return new Promise((_resolve, reject) => {
        if (signal?.aborted) reject(new Error('body already aborted'));
        else signal?.addEventListener('abort', () => reject(new Error('body aborted')), { once: true });
      });
    } };
  };
  const reading = app.run('refreshAsrRouteStatus()');
  await app.settle(() => bodyStarted);
  assert.ok(signal, 'the complete read needs an abort signal');
  for (const callback of [...app.timers.values()]) callback();
  await reading;
  assert.equal(signal.aborted, true);
  assert.match(app.element('asr-route-status').textContent, /读不到状态/);
  assert.equal(app.timers.size, 0);
});

test('Doubao selection explains its own experimental cloud boundary without a Plan key gate', () => {
  const app = harness();
  app.element('asr-channel').value = 'doubao-web';
  app.run(`renderAsrRouteStatus({ selected: 'doubao-web', actual: 'doubao-web', plan: { configured: false, state: 'unknown' } })`);
  const status = app.element('asr-route-status').textContent;
  assert.match(status, /当前：豆包网页/);
  assert.match(status, /豆包.*实验/);
  assert.match(status, /不需要 Key/);
  assert.doesNotMatch(status, /火山|Agent Plan/);
});

test('Provider choice is locked during capture/import and unlocks after completion', () => {
  const app = harness();
  for (const state of ['connecting', 'recording', 'paused', 'finishing']) {
    app.run(`recorderState = '${state}'; updateAudioRetentionUi()`);
    assert.equal(app.element('asr-channel').disabled, true, state);
    assert.match(app.element('asr-channel-hint').textContent, /结束后/);
  }
  app.run(`recorderState = 'ended'; updateAudioRetentionUi()`);
  assert.equal(app.element('asr-channel').disabled, false);
  app.run(`meetingImportRunning = true; updateAudioRetentionUi()`);
  assert.equal(app.element('asr-channel').disabled, true);
});

for (const interaction of ['reopen', 'change-selection']) {
  test(`Successful probe rereads current health after ${interaction} during its POST`, async () => {
    const app = harness();
    const pending = deferred();
    let state = 'stale';
    app.element('asr-channel').value = 'auto';
    app.respond = async url => {
      if (url === '/api/asr/health/probe') {
        await pending.promise;
        state = 'healthy';
        return json({ selected: 'auto', actual: 'volcengine-plan', plan: { configured: true, state }, probe: { functional: true } });
      }
      const selected = url.includes('selected=funasr-gpu') ? 'funasr-gpu' : 'auto';
      return json({ selected, actual: selected === 'auto' ? 'volcengine-plan' : selected, plan: { configured: true, state } });
    };
    const probing = app.element('probe-asr-plan').click();
    await app.settle(() => app.requests.some(item => item.url === '/api/asr/health/probe'));
    if (interaction === 'reopen') await app.element('settings-menu').dispatch('click', { target: app.element('open-settings') });
    else {
      app.element('asr-channel').value = 'funasr-gpu';
      await app.element('asr-channel').dispatch('change');
    }
    await app.settle(() => app.element('asr-route-status').textContent.includes('未验证') || app.element('asr-route-status').textContent.includes('本地 GPU'));
    pending.resolve();
    await probing;
    if (interaction === 'reopen') assert.match(app.element('asr-route-status').textContent, /最近验证可用/);
    assert.equal(app.requests.filter(item => item.url.startsWith('/api/asr/health?')).length, 2);
    if (interaction === 'change-selection') assert.match(app.element('asr-route-status').textContent, /当前：本地 GPU/);
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 1);
  });
}
