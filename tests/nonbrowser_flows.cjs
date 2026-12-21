const { harness, json, audio, sse, deferred, assert } = require('./nonbrowser_harness.cjs');

function meeting(mutation) {
  const app = harness(mutation);
  app.respond = async url => { if (url === '/api/heartbeat') return json({ ok: true }); throw new Error(`Unexpected request ${url}`); };
  app.run("storageMode = 'guest'; resetSession({ persist: false }); appendTranscript('合成会议讨论行动计划。'); syncSummaryContent('原纪要'); hasGeneratedSummary = true; summaryIsDemo = false;");
  return app;
}

const cases = {
  ...require('./copilot_frontend_flows.cjs'),
  async access(mode = 'success') {
    const app = harness();
    let restored = false;
    const moves = [];
    app.context.location.assign = url => moves.push(url);
    app.respond = async (url, options) => {
      if (url === '/api/meetings') return json({meetings: []});
      if (url === '/api/conversations') return json({conversations: []});
      if (url === '/api/auth/logout') { assert.equal(options.headers['X-CSRF-Token'], 'csrf'); return json({authenticated: false}); }
      if (url === '/api/auth/session') return json(restored && mode !== 'failure' ? {authenticated: true, user: {id: 'offline', display_name: 'Offline'}, csrf_token: 'csrf'} : {authenticated: false});
      if (url === '/api/tokens') return json({tokens: []});
      throw new Error(`Unexpected request ${url}`);
    };
    await app.run('bootstrapAccess()');
    assert.ok(app.element('entry-dialog').open);
    await app.element('show-login').click();
    assert.deepEqual(moves, ['/login?next=%2F']);
    restored = true; // The shared page completed login; host restores its session.
    await app.run('bootstrapAccess()');
    if (mode === 'failure') { assert.equal(app.run('storageMode'), null); assert.ok(app.element('entry-dialog').open); return; }
    assert.equal(app.run('storageMode'), 'account');
    assert.equal(app.run('csrfToken'), 'csrf');
    await app.element('account-action').click();
    assert.equal(app.run('storageMode'), 'guest');
    assert.equal(app.run('authUser'), null);
    assert.equal(app.run('csrfToken'), '');
    assert.equal(app.element('api-token-output').textContent, '');
    app.run("storageMode = 'account'");
    app.respond = async () => json({}, 401);
    await assert.rejects(app.run('getStoredMeeting("expired")'), /登录已过期/);
  },
  async asrFinish() {
    const app = meeting();
    app.respond = async url => url === '/api/heartbeat' ? json({ok: true}) : json({content: '结束摘要', title: '结束标题'});
    await app.element('record-toggle').click();
    const socket = app.sockets[0];
    await socket.open();
    for (const [text, revision, final] of [['第一句。', 1, false], ['第一句。第二句。', 2, true]]) socket.message({demo_event: 'asr.stream.result', result: {corrected_text: text, stream: {revision_scope: 'window', replace: true, revision, final}}});
    assert.match(app.run('transcriptText()'), /第一句。\s*第二句。/);
    assert.equal(app.run('transcriptText().split("第一句").length'), 2);
    await app.element('record-toggle').click();
    socket.message({demo_event: 'asr.stream.done', final: false});
    assert.equal(app.run('pauseCommitPending'), false);
    assert.equal(app.run('asrWindowCommitPending'), false);
    await app.element('record-toggle').click();
    await app.element('finish-recording').click();
    socket.message({demo_event: 'asr.stream.done', final: true});
    await app.settle(() => !app.run('summaryRunning'));
    await app.run('saveActiveMeeting()');
    assert.equal(app.run('recorderState'), 'ended');
    assert.ok(socket.closed);
    assert.equal(app.run('finishFallbackTimer'), null);
    assert.equal(app.run('summaryContent()'), '结束摘要');
    assert.match(app.stores.get('meetings').get(app.run('activeMeetingId')).transcript_segments.map(item => item.text).join(''), /第二句/);
  },
  async title(mode = 'success') {
    const app = meeting();
    const pending = deferred();
    app.respond = () => pending.promise;
    app.run('ensureActiveMeeting()');
    const work = app.run("generateMeetingTitle(transcriptText(), {force: true, explicit: true})");
    if (mode === 'late') await app.run('createNewMeeting()');
    if (mode === 'manual') { app.element('meeting-title').value = '手工标题'; await app.element('meeting-title').dispatch('input'); }
    pending.resolve(json(mode === 'empty' ? {} : { title: '自动标题' }, mode === 'failure' ? 502 : 200));
    await work;
    assert.equal(app.element('refresh-title').disabled, false);
    if (mode === 'success') assert.equal(app.element('meeting-title').value, '自动标题');
    else if (mode === 'manual') assert.equal(app.element('meeting-title').value, '手工标题');
    else assert.notEqual(app.element('meeting-title').value, '自动标题');
  },
  async clone(mode = 'success') {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; localVoiceCloneStatus = {configured: true, ok: true}; selectTtsVoice('clone')");
    app.element('tts-text').value = '合成文字';
    if (mode === 'guest') app.run("storageMode = 'guest'; authUser = null");
    if (mode !== 'noReference') {
      app.element('clone-reference-file').files = [new Blob(['reference'], { type: 'audio/wav' })];
      await app.element('clone-reference-file').dispatch('change');
    }
    app.element('clone-consent').checked = mode !== 'noConsent';
    await app.element('clone-consent').dispatch('change');
    app.element('clone-prompt').value = mode === 'noPrompt' ? '' : '参考音';
    const pending = deferred();
    app.respond = async (url, options) => {
      if (url === '/api/voice-clone/status') return json({configured: true, ok: true});
      assert.equal(url, '/api/voice-clone/speech');
      if (mode === 'stale') return pending.promise;
      if (mode === 'staleAudio') return {...audio(), blob: () => pending.promise};
      if (mode === 'failed') return json({detail:'offline failed'}, 503);
      return audio('clone', mode === 'invalidAudio' ? 'text/html' : 'audio/wav');
    };
    const work = app.element('synthesize-voice').click();
    if (mode.startsWith('stale')) {
      await app.settle(() => app.requests.length === 1);
      const previousReference = app.run('cloneReferenceUrl');
      app.run('setCloneReference(null)');
      assert.ok(app.revoked.includes(previousReference));
      pending.resolve(mode === 'staleAudio' ? new Blob(['late'],{type:'audio/wav'}) : audio('late','audio/wav'));
    }
    await work;
    assert.equal(app.run('cloneGenerating'), false);
    if (['guest', 'noReference', 'noConsent', 'noPrompt'].includes(mode)) assert.equal(app.requests.length, 0);
    else if (mode !== 'success') assert.equal(app.run('ttsAudioUrl'), null, 'stale/failed clone must not publish audio');
    else {
      assert.equal(app.element('result-player').hidden, false);
      assert.equal(app.requests[0].headers['X-CSRF-Token'], 'csrf');
      assert.equal(app.requests[0].body.get('text'), '合成文字');
      await app.element('download-voice').click();
      assert.ok(app.downloads.at(-1).download.endsWith('.wav'));
      const old = app.run('cloneReferenceUrl');
      await app.element('record-clone-reference').click();
      assert.equal(app.run('cloneRecorder.state'), 'recording');
      await app.element('record-clone-reference').click();
      assert.equal(app.run('cloneReferenceName'), 'recorded-reference.webm');
      assert.ok(app.tracks.every(track => track.stopped));
      assert.ok(app.revoked.includes(old));
      assert.equal(app.stores.size, 0);
    }
    await app.run('refreshVoiceCloneStatus()');
    assert.equal(app.run('voiceSource'), 'clone');
    assert.equal(app.element('clone-panel').hidden, false);
  },
  async realtime(mode = 'success') {
    const app = harness();
    app.run("storageMode = 'guest'");
    if (mode === 'micFailure') app.context.navigator.mediaDevices.getUserMedia = async () => { throw new Error('offline device failure'); };
    await app.element('conversation-main').click();
    await app.settle(() => app.sockets.length || app.run('realtimeState') === 'error');
    if (mode === 'micFailure') {
      assert.equal(app.run('realtimeState'), 'error');
      assert.ok(app.graphs.every(graph => graph.closed));
      return;
    }
    const socket = app.sockets[0];
    await socket.open();
    if (mode === 'connectFailure') {
      socket.onerror();
      socket.close();
      assert.equal(app.run('realtimeState'), 'error');
      assert.ok(app.tracks.every(track => track.stopped));
      assert.ok(app.graphs.every(graph => graph.closed), 'connection failure closes both audio contexts');
      return;
    }
    socket.message({ demo_event: 'proxy.connected' });
    assert.equal(socket.sent[0].type, 'session.update');
    socket.message({ demo_event: 'upstream.event', event: { type: 'session.updated' } });
    assert.equal(app.run('realtimeState'), 'listening');
    app.run('realtimeInputProcessor.onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array([.1,.2,.3,.4])}})');
    assert.equal(socket.sent.at(-1).type, 'input_audio_buffer.append');
    await app.element('conversation-mute').click();
    assert.equal(app.run('realtimeState'), 'muted');
    const sent = socket.sent.length;
    app.run('realtimeInputProcessor.onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array([.1,.2])}})');
    assert.equal(socket.sent.length, sent);
    await app.element('conversation-mute').click();
    assert.equal(app.run('realtimeState'), 'listening');
    app.run("sendRealtimeTextPrompt('合成问题')");
    assert.equal(socket.sent.at(-1).type, 'response.create');
    for (const [phase, text] of [['delta', '合成'], ['delta', '合成回复'], ['final', '合成回复']]) socket.message({ demo_event: 'transcript.delta', role: 'assistant', phase, text, source_type: 'response.audio_transcript.done' });
    assert.equal(app.run('realtimeMessages.length'), 2);
    assert.match(app.element('conversation-messages').innerHTML, /合成回复/);
    socket.message({ demo_event: 'audio.delta', audio: 'AAABAA==' });
    assert.equal(app.run('realtimeOutputSources.size'), 1);
    socket.message({ demo_event: 'upstream.event', event: { type: 'response.done' } });
    await app.element('conversation-end').click();
    assert.equal(app.run('realtimeState'), 'ended');
    assert.equal(app.run('realtimeOutputSources.size'), 0);
    assert.ok(socket.closed);
    assert.ok(app.tracks.every(track => track.stopped));
    assert.ok(app.graphs.every(graph => graph.closed));
    await app.run('saveActiveConversation()');
    const id = app.run('activeConversationId');
    assert.equal(app.stores.get('conversations').get(id).messages[1].text, '合成回复');
    await app.element('conversation-export').click();
    assert.ok(app.downloads.at(-1).download.endsWith('.md'));
    await app.run('createNewConversation()');
    await app.run(`openConversation(${JSON.stringify(id)})`);
    assert.equal(app.run('realtimeMessages[1].text'), '合成回复');
    await app.run(`deleteConversationRecord(${JSON.stringify(id)})`);
    assert.ok(!app.stores.get('conversations').has(id));
  },
  async meeting() {
    const app = meeting();
    app.element('meeting-title').value = '合成项目';
    await app.element('meeting-title').dispatch('input');
    app.run("setMeetingTags(['thought', 'thought', '项目']);");
    await app.run('saveActiveMeeting()');
    const id = app.run('activeMeetingId');
    assert.equal(app.stores.get('meetings').get(id).title, '合成项目');
    assert.deepEqual(app.stores.get('meetings').get(id).tags, ['thought', '项目']);
    await app.run('createNewMeeting()');
    await app.run(`openMeeting(${JSON.stringify(id)})`);
    assert.equal(app.element('meeting-title').value, '合成项目');
    assert.match(app.run('transcriptText()'), /合成会议/);
    app.element('meeting-search').value = '不存在';
    await app.element('meeting-search').dispatch('input');
    assert.ok(!app.element('meeting-groups').innerHTML.includes('合成项目'));
    app.element('meeting-search').value = '合成项目';
    await app.element('meeting-search').dispatch('input');
    assert.match(app.element('meeting-groups').innerHTML, /合成项目/);
    await app.element('copy-transcript').click();
    assert.match(app.clipboard, /合成会议/);
    await app.element('clear-meeting-tags').click();
    await app.run('saveActiveMeeting()');
    assert.deepEqual(app.stores.get('meetings').get(id).tags, []);
    await app.run(`deleteMeetingRecord(${JSON.stringify(id)})`);
    assert.ok(!app.stores.get('meetings').has(id));
    assert.equal(harness().stores.size, 0);
  },
  async recording(state = 'recording', action = 'reset') {
    const app = meeting();
    await app.element('record-toggle').click();
    const socket = app.sockets[0];
    if (state !== 'connecting') await socket.open();
    const late = socket.onmessage;
    if (state !== 'connecting') {
      assert.equal(app.run('recorderState'), 'recording');
      app.run('audioProcessor.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array([.1, -.1, .2, .3]) } })');
      assert.equal(socket.sent.at(-1).type, 'asr.stream.append');
      socket.message({ demo_event: 'asr.stream.result', result: { corrected_text: '新增转写。' } });
      assert.match(app.run('transcriptText()'), /新增转写/);
      await app.element('record-toggle').click();
      assert.equal(app.run('recorderState'), 'paused');
      assert.equal(socket.sent.at(-1).type, 'asr.stream.commit');
      if (state !== 'paused') {
        await app.element('record-toggle').click();
        assert.equal(app.run('recorderState'), 'recording');
      }
      if (state === 'finishing') {
        await app.element('finish-recording').click();
        assert.equal(socket.sent.at(-1).type, 'asr.stream.finish');
      }
    }
    const id = app.run('activeMeetingId');
    if (state === 'finishing') {
      if (action === 'new') assert.equal(await app.run('createNewMeeting()'), false);
      else if (action === 'delete') await app.run(`deleteMeetingRecord(${JSON.stringify(id)})`);
      else await app.element('reset-recording').click();
      assert.equal(app.run('activeMeetingId'), id);
      assert.equal(app.run('recorderState'), 'finishing');
      assert.equal(socket.closed, undefined, 'destructive action must wait for final transcript');
      socket.message({demo_event: 'asr.stream.done', final: true});
      await app.settle(() => app.run('meetingCaptureState') === 'finished');
    }
    if (action === 'new') {
      await app.element('quick-new-meeting').click();
      if (state === 'recording' || state === 'paused') {
        assert.equal(socket.sent.at(-1).type,'asr.stream.finish');
        socket.message({demo_event:'asr.stream.done',final:true});
      }
      await app.settle(() => app.run('activeMeetingId') !== id);
    }
    else if (action === 'delete') await app.run(`deleteMeetingRecord(${JSON.stringify(id)})`);
    else await app.element('reset-recording').click();
    assert.ok(socket.closed);
    assert.ok(app.tracks.every(track => track.stopped));
    assert.ok(app.graphs.every(graph => graph.closed && graph.nodes.every(node => !node.connected || node.disconnected)));
    assert.equal(app.run('timerId'), null);
    assert.equal(app.run('finishFallbackTimer'), null);
    assert.equal(app.run('animationFrameId'), null);
    const text = app.run('transcriptText()');
    late({ data: JSON.stringify({ demo_event: 'asr.stream.result', result: { corrected_text: '过期结果' } }) });
    assert.equal(app.run('transcriptText()'), text);
  },
  async recorderRetry(mode = 'guest', failure = 'mic') {
    const app = meeting();
    const starts = [];
    if (mode.startsWith('account')) {
      app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; updateAudioRetentionUi()");
      if (mode === 'accountRetain') app.run("setAudioRetentionMode('retain', {persist: false, announce: false})");
      app.respond = async (url, options = {}) => {
        if (options.method === 'PUT' && url.startsWith('/api/meetings/')) return json({id: url.split('/').at(-1), ...JSON.parse(options.body), audio_assets: []});
        if (options.method === 'POST' && url.endsWith('/capture/start')) {
          const body = JSON.parse(options.body);
          if (starts.length) assert.equal(body.capture_token, starts[0].capture_token, 'retry must reuse the locked capture identity');
          starts.push(body);
          if (failure === 'captureAck' && starts.length === 1) throw new Error('start acknowledgement lost');
          return json({meeting: {capture_state: 'started', mode_locked: true, capture_token: body.capture_token}, duplicate: starts.length > 1});
        }
        if (options.method === 'POST' && url.endsWith('/capture/finish')) return json({meeting: {capture_state: 'finished'}});
        if (options.method === 'POST' && /\/audio$/.test(url)) return json({audio: {id: 'saved_after_permission'}}, 201);
        throw new Error(`Unexpected request ${url}`);
      };
    }
    const originalMicrophone = app.context.navigator.mediaDevices.getUserMedia;
    const originalSocket = app.context.WebSocket;
    const microphoneWait = deferred();
    if (failure === 'constructor') app.context.WebSocket = class { constructor() { throw new Error('socket unavailable'); } };
    if (failure === 'mic') app.context.navigator.mediaDevices.getUserMedia = async () => { const error = new Error('permission denied'); error.name = 'NotAllowedError'; throw error; };
    if (failure === 'lateMic') app.context.navigator.mediaDevices.getUserMedia = () => microphoneWait.promise;
    const meetingId = app.run('activeMeetingId');
    const existingText = app.run('transcriptText()');
    await app.element('record-toggle').click();
    const token = app.run('meetingCaptureToken');
    const firstSocket = app.sockets[0];
    if (failure === 'constructor') app.context.WebSocket = originalSocket;
    if (failure === 'socketError') firstSocket.onerror?.();
    else if (failure === 'socketClose') firstSocket.close();
    else if (firstSocket) {
      const opening = firstSocket.open();
      if (failure === 'lateMic') await app.settle(() => app.run('recorderState') === 'connecting' && firstSocket.sent.length > 0);
      else await opening;
      if (failure === 'timeout' || failure === 'lateMic') {
        const timeout = app.run('asrStartTimeoutTimer');
        assert.ok(timeout, 'start handshake needs a deadline');
        app.timers.get(timeout)();
      }
    }
    assert.equal(app.run('recorderState'), 'error');
    assert.equal(app.run('meetingCaptureState'), failure === 'captureAck' ? 'blank' : 'started');
    assert.equal(app.run('meetingCaptureToken'), token);
    assert.equal(app.run('activeMeetingId'), meetingId);
    assert.equal(app.run('transcriptText()'), existingText);
    assert.equal(app.element('record-toggle').disabled, false);
    assert.match(app.element('status-message').textContent, /重试|允许|检查/);
    if (firstSocket) assert.ok(firstSocket.closed, 'failed socket must close');
    assert.equal(app.run('timerId'), null);
    assert.ok(app.tracks.every(track => track.stopped));
    assert.ok(app.graphs.every(graph => graph.closed));
    app.context.navigator.mediaDevices.getUserMedia = originalMicrophone;
    await app.element('record-toggle').click();
    assert.equal(app.sockets.length, ['constructor', 'captureAck'].includes(failure) ? 1 : 2);
    const secondSocket = app.sockets.at(-1);
    await secondSocket.open();
    secondSocket.message({demo_event: 'asr.stream.started'});
    assert.equal(app.run('recorderState'), 'recording');
    if (failure === 'lateMic') {
      const staleTrack = {stopped: false, stop() { this.stopped = true; }};
      microphoneWait.resolve({getTracks: () => [staleTrack]});
      await app.settle(() => staleTrack.stopped);
      assert.equal(app.run('recorderState'), 'recording');
      assert.ok(app.tracks.some(track => !track.stopped), 'late permission must not stop the new graph');
    }
    if (firstSocket) firstSocket.onmessage?.({data: JSON.stringify({demo_event: 'asr.stream.result', result: {corrected_text: 'stale'}})});
    secondSocket.message({demo_event: 'asr.stream.result', result: {corrected_text: '本次转写。'}});
    assert.match(app.run('transcriptText()'), /本次转写/);
    assert.doesNotMatch(app.run('transcriptText()'), /stale/);
    await app.element('finish-recording').click();
    secondSocket.message({demo_event: 'asr.stream.done', final: true});
    await app.settle(() => app.run('meetingCaptureState') === 'finished');
    assert.equal(app.run('meetingCaptureToken'), token);
    if (mode.startsWith('account')) assert.equal(starts.length, 2);
    if (mode === 'accountRetain') {
      assert.equal(app.recorders.length, 1);
      assert.match(app.element('meeting-audio-assets').innerHTML, /saved_after_permission/);
    }
    await app.settle(() => !app.run('meetingCaptureFinalizing'));
    assert.equal(app.element('record-toggle').getAttribute('aria-label'), '继续录音');
    await app.element('quick-new-meeting').click();
    assert.equal(app.sockets.length, ['constructor', 'captureAck'].includes(failure) ? 1 : 2, 'explicit new must not open the mic');
    assert.notEqual(app.run('activeMeetingId'), meetingId);
    assert.equal(app.run('meetingCaptureState'), 'blank');
  },
  async recorderRecoveryContent() {
    const app = meeting();
    await app.element('record-toggle').click();
    const firstSocket = app.sockets[0];
    const lateMessage = firstSocket.onmessage;
    const lateTimeout = app.timers.get(app.run('asrStartTimeoutTimer'));
    await firstSocket.open();
    firstSocket.message({demo_event: 'asr.stream.started'});
    firstSocket.message({demo_event: 'asr.stream.result', result: {corrected_text: '故障前文字。'}});
    app.run('elapsedSeconds = 17');
    const beforeFailure = app.run('transcriptText()');
    app.run('clearTimeout(meetingSaveTimer); meetingSaveTimer = null');
    firstSocket.onerror?.();
    assert.equal(app.run('recorderState'), 'error');
    assert.equal(app.run('transcriptText()'), beforeFailure);
    const recoverySave = app.run('meetingSaveTimer');
    assert.ok(recoverySave, 'failure must persist the last visible transcript without a retry');
    app.timers.get(recoverySave)();
    await app.settle(() => app.stores.get('meetings').get(app.run('activeMeetingId'))?.transcript_segments.some(segment => segment.text.includes('故障前文字')));
    await app.element('record-toggle').click();
    const retrySocket = app.sockets[1];
    await retrySocket.open();
    retrySocket.message({demo_event: 'asr.stream.started'});
    lateMessage({data: JSON.stringify({demo_event: 'asr.stream.result', result: {corrected_text: '过期文字'}})});
    lateTimeout();
    assert.equal(app.run('recorderState'), 'recording');
    assert.equal(app.run('elapsedSeconds'), 17);
    assert.equal(app.run('transcriptText()'), beforeFailure);
    assert.ok(app.tracks[0].stopped && !app.tracks[1].stopped);
    await app.element('finish-recording').click();
    retrySocket.message({demo_event: 'asr.stream.done', final: true});
    await app.settle(() => app.run('meetingCaptureState') === 'finished');
  },
  async recorderHandshakePause() {
    const app = meeting();
    await app.element('record-toggle').click();
    const socket = app.sockets[0];
    await socket.open();
    await app.element('record-toggle').click();
    assert.equal(app.run('recorderState'), 'paused');
    socket.message({demo_event: 'asr.stream.started'});
    assert.equal(app.run('asrStartTimeoutTimer'), null, 'acknowledged stream must not time out while paused');
    await app.element('record-toggle').click();
    assert.equal(app.run('recorderState'), 'recording');
    await app.element('finish-recording').click();
    socket.message({demo_event: 'asr.stream.done', final: true});
    await app.settle(() => app.run('meetingCaptureState') === 'finished');
  },
  async startCreationRace() {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; updateAudioRetentionUi()");
    const initialSave = deferred();
    app.respond = async (url, options = {}) => {
      if (options.method === 'PUT' && url.startsWith('/api/meetings/')) {
        const body = JSON.parse(options.body);
        if (app.requests.filter(item => item.method === 'PUT').length === 1) return initialSave.promise;
        return json({id: url.split('/').at(-1), ...body});
      }
      if (options.method === 'POST' && url.endsWith('/capture/start')) return json({meeting:{mode_locked:true,capture_state:'started'}});
      throw new Error(`Unexpected request ${url}`);
    };
    const starting = app.element('record-toggle').click();
    await app.settle(() => app.requests.some(item => item.method === 'PUT'));
    const owner = app.run('activeMeetingId');
    assert.equal(app.element('quick-new-meeting').disabled, true, 'pending start must lock new-meeting action');
    assert.equal(await app.run('createNewMeeting()'), false, 'new meeting cannot take ownership of pending capture start');
    assert.equal(app.run('activeMeetingId'), owner);
    initialSave.resolve(json({id:owner,meeting_mode:'recognition',mode_locked:false,capture_state:'blank'}));
    await starting;
    assert.equal(app.run('activeMeetingId'), owner);
    assert.ok(app.requests.some(item => item.method === 'POST' && item.url === `/api/meetings/${owner}/capture/start`));
    assert.equal(app.run('meetingModeLocked'), true);
  },
  async enableRecordingOnce() {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id:'offline'}; csrfToken = 'csrf'; showingDemo = false; ensureActiveMeeting(); updateAudioRetentionUi()");
    app.respond = async (url, options = {}) => {
      if (options.method === 'PUT') return json({id:url.split('/').at(-1),...JSON.parse(options.body)});
      if (options.method === 'POST' && url.endsWith('/capture/start')) return json({meeting:{meeting_mode:'recording',mode_locked:true,capture_state:'started'}});
      throw new Error(`Unexpected request ${url}`);
    };
    assert.equal(app.element('audio-retention-mode').disabled,false);
    await app.element('audio-retention-mode').click();
    assert.equal(app.run('audioRetentionMode'),'retain');
    assert.equal(app.element('audio-retention-mode').getAttribute('aria-pressed'),'true');
    assert.equal(app.element('audio-retention-mode').disabled,false,'a blank meeting keeps the switch usable');
    assert.equal(app.run('meetingModeLocked'),false);
    await app.element('audio-retention-mode').click();
    assert.equal(app.run('audioRetentionMode'),'discard','the switch turns off again before recording');
    assert.equal(app.element('audio-retention-mode').getAttribute('aria-pressed'),'false');
    await app.element('audio-retention-mode').click();
    assert.equal(app.run('audioRetentionMode'),'retain');
    await app.run('saveActiveMeeting()');
    const payload=JSON.parse(app.requests.filter(item => item.method === 'PUT').at(-1).body);
    assert.equal(payload.meeting_mode,'recording');assert.equal(payload.mode_locked,false);
    await app.element('record-toggle').click();
    assert.ok(app.requests.some(item => item.method === 'POST' && item.url.endsWith('/capture/start')),'the chosen mode is used by the first capture');
    await app.settle(() => app.run('meetingModeLocked') === true);
    assert.equal(app.element('audio-retention-mode').disabled,true,'recording locks the switch');
    app.run("setAudioRetentionMode('discard', {persist:false,announce:false})");
    assert.equal(app.run('audioRetentionMode'),'retain','a started meeting cannot change mode');
  },
  async finishNewMeetingRace() {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; setAudioRetentionMode('retain', {persist:false,announce:false})");
    const saved = [];
    app.respond = async (url, options = {}) => {
      if (options.method === 'PUT') return json({id:url.split('/').at(-1),...JSON.parse(options.body),audio_assets:saved});
      if (options.method === 'POST' && url.endsWith('/capture/start')) return json({meeting:{mode_locked:true,capture_state:'started'}});
      if (options.method === 'POST' && /\/audio$/.test(url)) {
        const file=options.body.get('file'); const text=await file.text();assert.match(text,/tail-data/);
        const asset={id:'tail-asset',source:'recording',stream_url:url+'/tail-asset',download_url:url+'/tail-asset/download'};
        saved.push(asset);return json({audio:asset},201);
      }
      if (options.method === 'POST' && url.endsWith('/capture/finish')) return json({meeting:{mode_locked:true,capture_state:'finished'}});
      if (url === '/api/meeting-title') return json({title:'finish title'});
      if (url === '/api/meeting-notes/polish') return json({content:'finish summary'});
      throw new Error(`Unexpected request ${url}`);
    };
    await app.element('record-toggle').click();const socket=app.sockets[0];await socket.open();
    const id=app.run('activeMeetingId');const recorder=app.recorders.at(-1);
    await app.element('finish-recording').click();
    assert.equal(app.run('recorderState'),'finishing');
    assert.equal(await app.run('createNewMeeting()'),false,'must not discard final audio tail while ASR is finishing');
    assert.equal(app.run('activeMeetingId'),id);
    assert.equal(recorder.stopCalls,1,'same capture must finalize exactly once');
    socket.message({demo_event:'asr.stream.done',final:true});
    await app.settle(() => app.run('meetingCaptureState') === 'finished');
    assert.ok(app.requests.some(item => item.url === `/api/meetings/${id}/capture/finish`));
    assert.match(app.element('meeting-audio-assets').innerHTML,/tail-asset/);
  },
  async startOpenMeetingRace() {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; updateAudioRetentionUi()");
    const pendingLock = deferred();
    app.respond = async (url, options = {}) => {
      if (options.method === 'PUT') return json({id:url.split('/').at(-1),...JSON.parse(options.body)});
      if (options.method === 'POST' && url.endsWith('/capture/start')) return pendingLock.promise;
      if (options.method === 'GET' && url.endsWith('/history')) return json({id:'history',title:'旧会议',meeting_mode:'recognition',mode_locked:true,capture_state:'finished',transcript_segments:[],audio_assets:[]});
      throw new Error(`Unexpected request ${url}`);
    };
    const starting = app.element('record-toggle').click();
    await app.settle(() => app.requests.some(item => item.method === 'POST' && item.url.endsWith('/capture/start')));
    const owner=app.run('activeMeetingId');
    assert.equal(await app.run("openMeeting('history')"),false,'historical navigation must not steal pending capture');
    assert.equal(app.run('activeMeetingId'),owner);
    assert.equal(app.requests.some(item => item.url.endsWith('/history')),false);
    pendingLock.resolve(json({meeting:{mode_locked:true,capture_state:'started'}}));
    await starting;
    assert.equal(app.run('activeMeetingId'),owner);
    assert.equal(app.run('meetingModeLocked'),true);
    assert.ok(app.sockets.length===1);
  },
  async retention(mode = 'default') {
    const app = meeting();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; setAudioRetentionMode('discard', {persist: false, announce: false});");
    const saved = [];
    const upload = deferred();
    let uploadPayload;
    app.respond = async (url, options = {}) => {
      if (url === '/api/heartbeat') return json({ok: true});
      if (options.method === 'PUT' && url.startsWith('/api/meetings/')) {
        const body = JSON.parse(options.body);
        return json({id: url.split('/').at(-1), ...body, audio_assets: saved});
      }
      if (options.method === 'POST' && url.endsWith('/capture/start')) {
        const body = JSON.parse(options.body);
        return json({meeting:{meeting_mode:body.meeting_mode,mode_locked:true,capture_state:'started'},duplicate:false});
      }
      if (options.method === 'POST' && url.endsWith('/capture/finish')) return json({meeting:{mode_locked:true,capture_state:'finished'},duplicate:false});
      if (options.method === 'POST' && /\/api\/meetings\/[^/]+\/audio$/.test(url)) {
        assert.equal(options.headers['X-CSRF-Token'], 'csrf');
        assert.equal(options.body.get('generation'), '0');
        assert.ok(options.body.get('capture_token'));
        const file = options.body.get('file');
        const text = await file.text();
        assert.match(text, /requested-1/);
        assert.match(text, /requested-2/);
        assert.match(text, /tail-data/);
        const asset = {id: 'audio_saved_01', source: 'recording', media_type: file.type, size_bytes: file.size,
          stream_url: `${url}/audio_saved_01`, download_url: `${url}/audio_saved_01/download`, created_at: '2026-10-06T00:00:00Z'};
        saved.push(asset);
        uploadPayload = {audio: asset, duplicate: false};
        return upload.promise;
      }
      if (url === '/api/meeting-title') return json({title: '保留录音'});
      if (url === '/api/meeting-notes/polish') return json({content: '保留录音摘要', title: '摘要'});
      throw new Error(`Unexpected request ${url}`);
    };

    if (mode === 'guest') {
      app.run("storageMode = 'guest'; authUser = null; updateAudioRetentionUi();");
      assert.equal(app.element('audio-retention-mode').disabled, true);
      await app.element('audio-retention-mode').click();
      assert.equal(app.run('audioRetentionMode'), 'discard');
      assert.match(app.element('audio-retention-hint').textContent, /登录/);
      return;
    }

    if (mode === 'saved') {
      await app.element('audio-retention-mode').click();
      assert.equal(app.run('audioRetentionMode'), 'retain');
    }
    await app.element('record-toggle').click();
    assert.ok(app.requests.some(request => request.method === 'POST' && request.url.endsWith('/capture/start')),
      'production start handler must persist the lock before opening capture');
    const socket = app.sockets[0];
    await socket.open();
    if (mode === 'default') {
      assert.equal(app.recorders.length, 0, 'default no-save path must not create a MediaRecorder buffer');
      app.run("interruptActiveRecording({reason: 'test-default'})");
      assert.equal(app.requests.filter(request => /\/audio$/.test(request.url)).length, 0);
      return;
    }

    const recorder = app.recorders.at(-1);
    assert.equal(recorder.state, 'recording');
    app.run("setAudioRetentionMode('discard', {persist:false,announce:false})");
    assert.equal(app.run('audioRetentionMode'),'retain','locked recording route cannot switch to recognition');
    await app.element('record-toggle').click();
    assert.equal(recorder.state, 'paused');
    assert.equal(recorder.pauseCalls, 1);
    assert.equal(recorder.requestDataCalls, 1);
    assert.equal(app.element('audio-retention-mode').disabled, true);
    await app.element('record-toggle').click();
    assert.equal(recorder.state, 'recording');
    assert.equal(recorder.resumeCalls, 1);
    await app.element('finish-recording').click();
    assert.equal(recorder.stopCalls, 1);
    assert.equal(recorder.requestDataCalls, 2);
    socket.message({demo_event: 'asr.stream.done', final: true});
    await app.settle(() => app.requests.filter(request => request.method === 'POST' && /\/audio$/.test(request.url)).length === 1);
    assert.equal(app.element('record-toggle').disabled, true, 'cannot begin another pass while the recording is still saving');
    await app.element('record-toggle').click();
    assert.equal(app.sockets.length, 1);
    upload.resolve(json(uploadPayload, 201));
    await app.settle(() => app.element('meeting-audio-assets').innerHTML.includes('audio_saved_01'));
    app.run('finishRecording()');
    assert.equal(recorder.stopCalls, 1);
    assert.equal(app.requests.filter(request => request.method === 'POST' && /\/audio$/.test(request.url)).length, 1);
    assert.match(app.element('meeting-audio-assets').innerHTML, /下载/);
  },
  async retentionInterrupt(action = 'reset') {
    const app = meeting();
    let uploads = 0;
    const captureTokens = [];
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; setAudioRetentionMode('retain', {persist: false, announce: false});");
    app.respond = async (url, options = {}) => {
      if (url === '/api/heartbeat') return json({ok: true});
      if (options.method === 'PUT' && url.startsWith('/api/meetings/')) {
        const body = JSON.parse(options.body); return json({id: url.split('/').at(-1), ...body, audio_assets: []});
      }
      if (options.method === 'POST' && url.endsWith('/capture/start')) {
        captureTokens.push(JSON.parse(options.body).capture_token);
        return json({meeting:{mode_locked:true,capture_state:'started'},duplicate:captureTokens.length > 1});
      }
      if (options.method === 'POST' && url.endsWith('/capture/finish')) return json({meeting:{capture_state:'finished'}});
      if (options.method === 'DELETE') return json({deleted: true});
      if (options.method === 'POST' && /\/audio$/.test(url)) {
        if (!['new','error'].includes(action)) throw new Error('discarded recording must not upload');
        uploads += 1;
        if (uploads > 1) return json({detail: '此会议已有录音，请新建会议后再录音'}, 409);
        return json({audio: {id: 'saved_1'}}, 201);
      }
      throw new Error(`Unexpected request ${url}`);
    };
    await app.element('record-toggle').click();
    const socket = app.sockets[0];
    await socket.open();
    const recorder = app.recorders.at(-1);
    const lateData = recorder.ondataavailable;
    const lateStop = recorder.onstop;
    if (action === 'new') {
      await app.element('quick-new-meeting').click();
      assert.equal(socket.sent.at(-1).type,'asr.stream.finish');
      socket.message({demo_event:'asr.stream.done',final:true});
      await app.settle(() => app.run('meetingCaptureState') === 'blank');
    }
    else if (action === 'delete') await app.run(`deleteMeetingRecord(${JSON.stringify(app.run('activeMeetingId'))})`);
    else if (action === 'error') socket.message({demo_event: 'asr.stream.error', message: 'offline failure'});
    else await app.element('reset-recording').click();
    assert.equal(recorder.stopCalls, 1);
    assert.equal(app.run('retainedRecorder'), null);
    assert.equal(app.run('retainedRecorderChunks.length'), 0);
    lateData?.({data: new Blob(['late-tail'], {type: 'audio/webm'})});
    lateStop?.();
    await new Promise(resolve => setImmediate(resolve));
    if (action !== 'error') {
      assert.equal(uploads, action === 'new' ? 1 : 0);
      return;
    }
    await app.settle(() => !app.run('retainedAudioSaving'));
    assert.equal(uploads, 1, 'ASR failure after real capture must save the retained audio');
    assert.equal(app.run('retainedRecorderChunks.length'), 0, 'late data must not enter the next capture');
    assert.match(app.element('meeting-audio-assets').innerHTML, /saved_1/);
    await app.settle(()=>!app.run('meetingCaptureFinalizing'));
    assert.equal(app.run('meetingCaptureState'),'finished');
    assert.equal(app.element('record-toggle').getAttribute('aria-label'),'继续录音');
    await app.element('quick-new-meeting').click();
    assert.equal(app.sockets.length, 1, 'explicit new never starts capture');
    assert.equal(captureTokens.length, 1);
    assert.equal(uploads, 1);
    assert.equal(app.run('meetingCaptureState'), 'blank');
    await app.element('record-toggle').click();
    assert.equal(app.sockets.length, 2, 'a new meeting may start its own capture');
    assert.notEqual(captureTokens[1], captureTokens[0]);
  },
  async retentionSaveBoundary() {
    const app = meeting();
    const pendingUpload = deferred();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; setAudioRetentionMode('retain', {persist: false, announce: false})");
    app.respond = async (url, options = {}) => {
      if (options.method === 'PUT' && url.startsWith('/api/meetings/')) return json({id: url.split('/').at(-1), ...JSON.parse(options.body), audio_assets: []});
      if (options.method === 'POST' && url.endsWith('/capture/start')) return json({meeting: {capture_state: 'started', mode_locked: true}});
      if (options.method === 'POST' && /\/audio$/.test(url)) return pendingUpload.promise;
      if (options.method === 'DELETE') throw new Error('pending recording must not be deleted');
      throw new Error(`Unexpected request ${url}`);
    };
    await app.element('record-toggle').click();
    const socket = app.sockets[0];
    await socket.open();
    const meetingId = app.run('activeMeetingId');
    const originalText = app.run('transcriptText()');
    socket.message({demo_event: 'asr.stream.error', message: 'connection lost'});
    await app.settle(() => app.requests.some(request => request.method === 'POST' && /\/audio$/.test(request.url)));
    assert.equal(app.run('retainedAudioSaving'), true);
    assert.equal(await app.run('createNewMeeting()'), false);
    assert.equal(await app.run(`openMeeting(${JSON.stringify(meetingId)})`), false);
    await app.run(`deleteMeetingRecord(${JSON.stringify(meetingId)})`);
    await app.element('reset-recording').click();
    assert.equal(app.run('activeMeetingId'), meetingId);
    assert.equal(app.run('transcriptText()'), originalText);
    assert.equal(app.requests.filter(request => request.method === 'DELETE').length, 0);
    assert.equal(app.run('retainedUploadController.signal.aborted'), false);
    pendingUpload.resolve(json({audio: {id: 'saved_before_navigation'}}, 201));
    await app.settle(() => !app.run('retainedAudioSaving'));
    assert.match(app.element('meeting-audio-assets').innerHTML, /saved_before_navigation/);
    await app.element('record-toggle').click();
    assert.equal(app.sockets.length, 1, 'saving the first retained asset cannot unlock a second upload');
  },
  async retentionAsyncDeviceFailure() {
 const app=meeting();let uploads=0;
 app.run("storageMode='guest';resetSession({persist:false});storageMode='account';authUser={id:'offline'};csrfToken='csrf';setAudioRetentionMode('retain',{persist:false,announce:false});");
 app.respond=async(url,options={})=>{
  if(url==='/api/heartbeat')return json({ok:true});
  if(options.method==='PUT')return json({id:url.split('/').at(-1),...JSON.parse(options.body),audio_assets:[]});
  if(url.endsWith('/capture/start'))return json({meeting:{capture_state:'started',mode_locked:true}});
  if(url.endsWith('/capture/finish'))return json({meeting:{capture_state:'finished'}});
  if(options.method==='POST'&&/\/audio$/.test(url)){uploads++;return json({audio:{id:'fixture-audio',stream_url:'/fixture',download_url:'/fixture',size_bytes:10,source:'recording'}});}
  if(url==='/api/meeting-title')return json({title:'owned test'});
  if(url==='/api/meeting-notes/polish')return json({content:'owned test'});
  throw new Error('Unexpected fixture path '+url);
 };
 await app.element('record-toggle').click();await app.sockets[0].open();app.sockets[0].message({demo_event:'asr.stream.started'});
 app.run("elapsedSeconds=7;retainedRecorder.ondataavailable({data:new Blob(['owned retained bytes'],{type:'audio/webm'})});retainedRecorder.onerror();");
 app.sockets[0].onerror();await app.settle(()=>!app.run('retainedAudioSaving') && !app.run('meetingCaptureFinalizing'));
 assert.equal(app.element('record-toggle').getAttribute('aria-label'),'继续录音');
 assert.equal(app.sockets.length,1,'post-start recorder error then ASR error must not open a second capture socket');
 assert.ok(uploads<=1,'same capture must never upload twice');
 assert.match(app.element('status-message').textContent,/继续录音/,'post-start failure must explain continuation');

 assert.equal(app.run('elapsedSeconds'),7,'device and ASR failures must preserve elapsed time');

  },
  async retentionDeviceStartRetry() {
    const app = meeting();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; setAudioRetentionMode('retain', {persist: false, announce: false})");
    const originalStart = app.context.MediaRecorder.prototype.start;
    let startAttempts = 0;
    app.context.MediaRecorder.prototype.start = function (...args) {
      if (++startAttempts === 1) {
        const error = new Error('device startup rejected');
        error.name = 'NotSupportedError';
        throw error;
      }
      return originalStart.apply(this, args);
    };
    const captureTokens = [];
    let uploads = 0;
    app.respond = async (url, options = {}) => {
      if (options.method === 'PUT' && url.startsWith('/api/meetings/')) return json({id: url.split('/').at(-1), ...JSON.parse(options.body), audio_assets: []});
      if (options.method === 'POST' && url.endsWith('/capture/start')) {
        captureTokens.push(JSON.parse(options.body).capture_token);
        if (captureTokens.length > 1) assert.equal(captureTokens[1], captureTokens[0]);
        return json({meeting: {capture_state: 'started', mode_locked: true}, duplicate: captureTokens.length > 1});
      }
      if (options.method === 'POST' && url.endsWith('/capture/finish')) return json({meeting: {capture_state: 'finished'}});
      if (options.method === 'POST' && /\/audio$/.test(url)) {
        uploads += 1;
        assert.equal(options.body.get('capture_token'), captureTokens[0]);
        return json({audio: {id: 'saved_after_device_retry'}}, 201);
      }
      if (url === '/api/meeting-title') return json({title: 'Offline title'});
      if (url === '/api/meeting-notes/polish') return json({content: 'Offline summary'});
      throw new Error(`Unexpected request ${url}`);
    };
    const meetingId = app.run('activeMeetingId');
    await app.element('record-toggle').click();
    const captureToken = app.run('meetingCaptureToken');
    const firstSocket = app.sockets[0];
    await firstSocket.open();
    assert.equal(app.run('recorderState'), 'error');
    assert.equal(uploads, 0);
    assert.ok(app.tracks.every(track => track.stopped));
    assert.ok(app.graphs.every(graph => graph.closed));
    await app.element('record-toggle').click();
    assert.equal(app.sockets.length, 2, 'pre-audio device start failure must permit same-meeting retry');
    assert.equal(app.run('activeMeetingId'), meetingId);
    assert.equal(app.run('meetingCaptureToken'), captureToken);
    assert.equal(app.run('meetingCaptureState'), 'started');
    assert.equal(app.run('retainedRecorder'), null);
    assert.equal(app.run('retainedCaptureContext'), null);
    assert.equal(app.run('retainedRecorderChunks.length'), 0);
    assert.equal(app.run('retainedAudioSaving'), false);
    assert.equal(app.recorders[0].state, 'inactive');
    assert.equal(app.recorders[0].ondataavailable, null);
    assert.ok(firstSocket.closed);
    assert.equal(app.tracks.length,2,'retry requests its own track on the user gesture');
    assert.ok(app.tracks[0].stopped && !app.tracks[1].stopped);
    assert.ok(app.graphs[0].closed && !app.graphs[1].closed);
    assert.equal(app.run('timerId'), null);
    const retrySocket = app.sockets[1];
    await retrySocket.open();
    retrySocket.message({demo_event: 'asr.stream.started'});
    assert.equal(app.run('recorderState'), 'recording');
    assert.equal(app.recorders[1].state, 'recording');
    await app.element('finish-recording').click();
    retrySocket.message({demo_event: 'asr.stream.done', final: true});
    await app.settle(() => app.run('meetingCaptureState') === 'finished');
    assert.equal(uploads, 1);
    assert.match(app.element('meeting-audio-assets').innerHTML, /saved_after_device_retry/);
  },
  async meetingCreation() {
    const app = meeting();
    const saving = deferred();
    app.run("storageMode='account';authUser={id:'offline'};csrfToken='csrf';activeMeetingId='previous';activeMeetingCreatedAt='2026-10-06T00:00:00Z';");
    app.respond = async (url, options={}) => {
      if (options.method==='PUT' && url==='/api/meetings/previous') return saving.promise;
      if (options.method==='PUT') return json({id:url.split('/').at(-1),...JSON.parse(options.body),audio_assets:[]});
      if (url==='/api/heartbeat') return json({ok:true});
      throw new Error('unexpected creation request '+url);
    };
    const creating = app.element('quick-new-meeting').click();
    await app.settle(()=>app.requests.some(r=>r.url==='/api/meetings/previous'));
    assert.equal(app.element('record-toggle').disabled,true);
    await app.element('record-toggle').click();
    assert.equal(app.sockets.length,0,'a recording must not start while new meeting is pending');
    saving.resolve(json({id:'previous',title:'previous',updated_at:'2026-10-06T00:00:00Z'}));
    await creating;
    assert.equal(app.run('meetingCreationRunning'),false);
    assert.notEqual(app.run('activeMeetingId'),'previous');
    assert.equal(app.element('record-toggle').disabled,false);
  },
  async retentionClear() {
    const app = meeting();
    app.run("storageMode='account'; authUser={id:'offline'}; csrfToken='csrf'; activeMeetingId='stored-audio'; showingDemo=false; setAudioRetentionMode('retain',{persist:false,announce:false}); meetingModeLocked=true; meetingCaptureState='finished'; renderMeetingAudioAssets([{id:'audio_old_01'}]); updateRecorderUi('ended');");
    app.respond = async (url, options = {}) => {
      if (options.method === 'DELETE' && url === '/api/meetings/stored-audio/audio') {
        assert.equal(options.headers['X-CSRF-Token'],'csrf'); return json({deleted:1,audio_generation:8});
      }
      if (options.method === 'PUT') return json({id:'stored-audio',...JSON.parse(options.body),audio_generation:8,audio_assets:[]});
      if (url === '/api/heartbeat') return json({ok:true});
      throw new Error('Unexpected clear request '+url);
    };
    await app.element('reset-recording').click();
    await app.settle(() => app.requests.some(r => r.method === 'DELETE' && r.url.endsWith('/audio')) && !app.run('meetingAudioClearRunning'));
    assert.equal(app.run('meetingAudioAssets.length'),0);
    assert.equal(app.run('meetingAudioGeneration'),8);
    assert.equal(app.run('meetingModeLocked'),true);
    assert.equal(app.element('record-toggle').getAttribute('aria-label'), '继续录音');
    assert.equal(app.sockets.length,0,'clear must not open the microphone');
    assert.equal(app.run('activeMeetingId'),'stored-audio');
  },
  async revision(mode = 'success', preset = '0', mutation) {
    const app = meeting(mutation);
    const complete = 'event: delta\ndata: ' + JSON.stringify({ text: '[[[CANVAS]]]新纪要[[[REPLY]]]已修改' }) + '\n\n';
    const events = mode === 'error' ? [complete, 'event: error\ndata: {"message":"offline failure"}\n\n', 'event: done\ndata: {}\n\n'] : mode === 'truncated' ? [complete] : [complete, 'event: done\ndata: {}\n\n'];
    app.respond = async () => sse(events);
    const buttons = app.document.querySelectorAll('[data-summary-prompt]');
    assert.equal(buttons.length, 4);
    await buttons[Number(preset)].click();
    await app.settle(() => !app.run('summaryRevisionRunning'));
    assert.equal(JSON.parse(app.requests[0].body).instruction, buttons[Number(preset)].dataset.summaryPrompt);
    assert.equal(app.element('summary-canvas').readOnly, false);
    assert.equal(app.element('summary-chat-send').disabled, false);
    if (mode === 'success') {
      assert.equal(app.run('summaryContent()'), '新纪要');
      assert.equal(app.run('summaryCustomized'), true);
      await app.element('undo-summary-revision').click();
      assert.equal(app.run('summaryContent()'), '原纪要');
      app.element('summary-canvas').value = '手工修改';
      await app.element('summary-canvas').dispatch('input');
      await app.element('copy-summary-canvas').click();
      await app.run('saveActiveMeeting()');
      assert.equal(app.clipboard, '手工修改');
      assert.equal(app.stores.get('meetings').get(app.run('activeMeetingId')).summary_content, '手工修改');
    } else {
      assert.equal(app.run('summaryContent()'), '原纪要', 'failed/truncated SSE must preserve original');
      assert.equal(app.run('summaryUndoStack.length'), 0);
    }
  },
  async lateRevision() {
    const app = meeting();
    const pending = deferred();
    app.respond = () => pending.promise;
    const work = app.run("reviseSummaryWithChat('精简')");
    app.run('resetSession({ persist: false })');
    const resetCanvas = app.element('summary-canvas').value;
    pending.resolve(sse(['event: delta\ndata: {"text":"[[[CANVAS]]]旧请求[[[REPLY]]]完成"}\n\n', 'event: done\ndata: {}\n\n']));
    await work;
    assert.equal(app.element('summary-canvas').value, resetCanvas, 'late stream must not repaint reset canvas');
  },
  async summary(mode = 'success') {
    const app = meeting();
    const pending = deferred();
    app.respond = () => pending.promise;
    const work = app.run('generateSummary({ explicit: true })');
    if (mode === 'late') app.run('resetSession({ persist: false })');
    pending.resolve(json(mode === 'empty' ? {content: ' '} : mode === 'failure' ? { detail: { message: 'offline failure' } } : { content: '新摘要' }, mode === 'failure' ? 502 : 200));
    await work;
    assert.equal(app.run('summaryContent()'), mode === 'late' ? '' : ['failure', 'empty'].includes(mode) ? '原纪要' : '新摘要');
    assert.equal(app.run('summaryRunning'), false);
    assert.equal(app.element('generate-summary').disabled, false);
  },
  async tts(mode = 'success', format = 'mp3', mutation) {
    const app = harness(mutation);
    const catalog = {default_channel:'tts-test',channels:[
      {id:'tts-test',capability:'tts',kind:'api',provider:'Test',selectable:true,configured:true,voices:[{id:'one',label:'One'},{id:'two',label:'Two'}],default_voice:'one'},
      {id:'voice-clone-qwen3',capability:'voiceclone',kind:'local',provider:'Local',selectable:true,configured:true,voices:[{id:'clone',label:'克隆声音'}],default_voice:'clone'}
    ]};
    app.run('renderTtsVoices('+JSON.stringify({audio_channels:catalog})+')');
    assert.equal(app.run('selectedTtsVoice'), 'one');
    app.element('tts-voice-select').value = 'two';
    await app.element('tts-voice-select').dispatch('change');
    const button = app.document.querySelectorAll('.format-button').find(item => item.dataset.format === format);
    await button.click();
    app.element('tts-text').value = mode === 'empty' ? '  ' : mode === 'long' ? '合成'.repeat(2000) : '合成';
    await app.element('tts-text').dispatch('input');
    app.respond = async () => {
      if (mode === 'timeout') throw new Error('offline timeout');
      if (mode === 'error') return json({ detail: 'offline failure' }, 502);
      return audio(mode === 'emptyAudio' ? '' : 'synthetic');
    };
    await app.element('synthesize-voice').click();
    assert.equal(app.run('ttsGenerating'), false);
    assert.equal(app.element('synthesize-voice').disabled, false);
    if (['error', 'timeout', 'emptyAudio'].includes(mode)) assert.equal(app.run('ttsAudioUrl'), null);
    else if (mode === 'empty') assert.equal(app.requests.length, 0);
    else {
      assert.deepEqual(JSON.parse(app.requests[0].body), { text: app.element('tts-text').value, voice: 'two', format, channel:'tts-test' });
      assert.equal(app.element('result-player').hidden, false);
      await app.element('download-voice').click();
      assert.ok(app.downloads.at(-1).download.endsWith(`.${format}`));
      assert.equal(app.downloads.at(-1).href, app.run('ttsAudioUrl'));
    }
    catalog.channels[0].voices=[{id:'new',label:'New'}];catalog.channels[0].default_voice='new';
    app.run("selectTtsVoice('clone')");
    app.run('renderTtsVoices('+JSON.stringify({audio_channels:catalog})+')');
    assert.equal(app.run('voiceSource'), 'clone');
    assert.equal(app.element('clone-panel').hidden, false);
    app.run("selectAudioChannel('tts-test');selectTtsVoice('new'); systemTtsKeyConfigured = false; updateVoiceSubmitState()");
    assert.ok(app.element('synthesize-voice').disabled);
    assert.match(app.element('synthesize-voice').title, /配置|不可用/);
  },
  async token() {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'");
    app.respond = async (url, options) => options.method === 'POST' ? json({ token: 'cv_once', token_info: { id: 'token' } }) : json({ tokens: [] });
    await app.element('open-token-create').click();
    await app.element('create-api-token').click();
    assert.equal(app.element('api-token-output').textContent, 'cv_once');
    assert.equal(app.clipboard, 'cv_once');
    assert.equal(app.requests[0].headers['X-CSRF-Token'], 'csrf');
    await app.element('settings-dialog').dispatch('close');
    assert.equal(app.element('api-token-output').textContent, '');
    assert.ok(app.element('api-token-result').hidden);
    await app.element('open-token-create').click();
    assert.equal(app.element('api-token-output').textContent, '');
  },
  async navigation() {
    const app = meeting();
    for (const product of ['studio', 'conversation', 'meeting']) {
      await app.document.querySelectorAll('.product-tab').find(item => item.dataset.product === product).click();
      assert.equal(app.run('activeProductView'), product);
      assert.equal(app.document.querySelectorAll('[data-product-view]').find(item => item.dataset.productView === product).hidden, false);
    }
    app.run("updateRecorderUi('recording')");
    assert.equal(app.run("switchProductView('studio')"), false);
    assert.equal(app.run('activeProductView'), 'meeting');
    app.run("updateRecorderUi('idle')");
    for (const tab of app.document.querySelectorAll('.content-tab')) {
      await tab.click();
      assert.equal(app.run('activeTab'), tab.dataset.tab);
      assert.ok(tab.classList.contains('active'));
    }
    await app.element('toggle-settings-menu').dispatch('pointerdown');
    assert.equal(app.element('settings-menu').hidden, false);
    app.run('openSettingsDialog()');
    assert.equal(app.element('settings-dialog').open, true);
    const links = app.document.querySelectorAll('a').filter(item => item.target === '_blank');
    assert.ok(links.length >= 2);
    for (const link of links) {
      assert.ok(link.href && !link.href.startsWith('javascript:'));
      assert.match(link.rel, /noopener|noreferrer/);
    }
  },
  async copilot(mode = 'success') {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf';");
    app.respond = async (url, options = {}) => {
      if (url === '/api/copilot/status') return json({enabled: mode !== 'disabled', auto_prepare: false});
      if (url === '/api/asr/channels') return json({default: 'stub-local', channels: [{id: 'stub-local'}], stream_policy: {}});
      if (url === '/api/copilot/materials' && (!options.method || options.method === 'GET')) return json({materials: []});
      if (url === '/api/copilot/answer/stream') return sse([
        'event: meta\ndata: {"request_id":"manual-1"}\n\n',
        'event: delta\ndata: {"text":"快速回答"}\n\n',
        'event: done\ndata: {"completion_marker":"copilot.answer.done"}\n\n',
      ]);
      throw new Error(`Unexpected request ${url}`);
    };
    assert.equal(await app.run('showCopilotPage()'), false);
    assert.equal(app.run('activeProductView'), 'meeting');
    assert.equal(app.requests.length, 0);
    // Parked beta controller coverage is an internal harness state, not a
    // public product-view entry or a served /copilot page.
    app.run("activeProductView = 'copilot'");
    await app.run('refreshCopilotStatus()');
    await app.run('loadCopilotMaterials()');
    assert.equal(app.element('copilot-disabled').hidden, mode !== 'disabled');
    if (mode === 'disabled') return;
    assert.equal(app.element('copilot-submit').disabled, true);
    app.run("copilotTranscriptState.applyResult({corrected_text:'客户问是否支持 SSO？', stream:{revision:1, replace:true, final:false}});");
    await app.element('copilot-submit').click();
    await app.settle(() => !app.run('copilotAnswerRunning'));
    assert.match(app.element('copilot-answer').textContent, /快速回答/);
    assert.equal(JSON.parse(app.requests.find(item => item.url === '/api/copilot/answer/stream').body).transcript_revision, 1);
    assert.equal(app.run('copilotLastCompletionMarker'), 'copilot.answer.done');
  },
  async copilotAudio(mode = 'mic') {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id: 'offline'}; csrfToken = 'csrf'; activeProductView = 'copilot';");
    app.respond = async url => url === '/api/asr/channels' ? json({default: 'stub-local', channels: [{id: 'stub-local'}], stream_policy: {}}) : json({enabled: true});
    if (mode === 'systemUnsupported') app.context.navigator.mediaDevices.getDisplayMedia = async () => ({ getAudioTracks: () => [], getTracks: () => [] });
    await app.run(`startCopilotAudio(${JSON.stringify(mode === 'systemUnsupported' ? 'mic-tab' : 'mic')})`);
    if (mode === 'systemUnsupported') {
      assert.equal(app.run('copilotAudioState'), 'error');
      assert.equal(app.sockets.length, 0);
      assert.ok(app.tracks.every(track => track.stopped));
      return;
    }
    assert.equal(app.run('copilotAudioState'), 'connecting');
    const socket = app.sockets[0];
    await socket.open();
    socket.message({demo_event: 'asr.stream.started'});
    assert.equal(app.run('copilotAudioState'), 'recording');
    app.run('copilotAudioProcessor.onaudioprocess({inputBuffer:{getChannelData:()=>new Float32Array([.2,-.1])}})');
    assert.equal(socket.sent.at(-1).type, 'asr.stream.append');
    socket.message({demo_event:'asr.stream.result', result:{corrected_text:'新的问题', stream:{revision:2, replace:true}}});
    assert.match(app.element('copilot-transcript').textContent, /新的问题/);
    await app.run('stopCopilotAudio()');
    assert.ok(socket.closed);
    assert.ok(app.tracks.every(track => track.stopped));
    assert.ok(app.graphs.every(graph => graph.closed));
  },
  async copilotDraft() {
    const app = harness();
    app.run("storageMode = 'account'; authUser = {id:'offline'}; csrfToken = 'csrf'; activeProductView = 'copilot'; copilotAutoPrepare = true;");
    const pending = deferred();
    app.respond = async url => url === '/api/copilot/prepare' ? pending.promise : json({enabled: true});
    app.run("copilotTranscriptState.applyResult({corrected_text:'第一个问题？', stream:{revision:1, replace:true}}); scheduleCopilotPrepare();");
    const prepareWork = app.timers.get(app.run('copilotPrepareTimer'))();
    await app.settle(() => app.requests.some(item => item.url === '/api/copilot/prepare'));
    app.run("copilotTranscriptState.applyResult({corrected_text:'第一个问题先不问，继续说明。', stream:{revision:2, replace:true}}); invalidateCopilotDraft('continued');");
    pending.resolve(sse(['event: delta\ndata: {"text":"旧草稿"}\n\n', 'event: done\ndata: {"completion_marker":"copilot.answer.done"}\n\n']));
    await prepareWork;
    await app.settle(() => !app.run('copilotPrepareRunning'));
    assert.doesNotMatch(app.element('copilot-prepared-answer').textContent, /旧草稿/);
    assert.match(app.element('copilot-prepare-state').textContent, /已失效/);
  },
};

async function main() {
  const [name, ...args] = process.argv.slice(2);
  if (name === 'mutations') {
    await assert.rejects(cases.revision('error', '0', ["if (eventName === 'error') throw new Error(eventPayload.message || '纪要修改失败');", '']), /preserve original/);
    await assert.rejects(cases.tts('success', 'wav', ["generatedAudioExtension = selectedTtsFormat;", "generatedAudioExtension = 'mp3';"]));
  } else {
    assert.ok(cases[name], `unknown case ${name}`);
    await cases[name](...args);
  }
  console.log(`PASS ${[name, ...args].join(' ')}`);
}
let completed = false;
process.once('beforeExit', () => {
  if (!completed) {
    console.error('Controller case did not complete');
    process.exitCode = 1;
  }
});
main().then(() => { completed = true; }).catch(error => {
  completed = true;
  console.error(error);
  process.exitCode = 1;
});
