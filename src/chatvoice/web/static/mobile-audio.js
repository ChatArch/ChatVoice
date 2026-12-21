// Start Web Audio and request permission synchronously inside the tap. Safari
// may no longer honour that gesture after a history write or a socket handshake.
(function (root) {
  'use strict';
  const noInput = '没有收到麦克风音频。请回到浏览器前台，检查通话和蓝牙设备后重试';
  const suspended = '手机暂停了音频。请回到前台，再点一次启动麦克风';
  const permission = '麦克风权限未开启。请在浏览器的网站设置中允许麦克风，再点重试';
  const notSupported = '当前页面无法打开麦克风，请用 Safari 或 Chrome 直接打开 HTTPS 网址';

  function describe(error) {
    switch (error?.name) {
      case 'NotAllowedError':
      case 'SecurityError': return permission;
      case 'NotReadableError':
      case 'AbortError': return '麦克风暂时无法使用，请结束通话或关闭占用麦克风的应用再重试';
      case 'NotFoundError': return '没有检测到麦克风，请检查输入设备';
      case 'InvalidStateError': return suspended;
      case 'NotSupportedError': return notSupported;
      default: return '无法启动麦克风，请检查系统权限和输入设备后重试';
    }
  }

  function beginMobileMic({onStage = () => {}, onFailure = () => {}} = {}) {
    const Context = root.AudioContext || root.webkitAudioContext;
    if (!Context || !navigator.mediaDevices?.getUserMedia) throw new Error(notSupported);
    let context;
    try { context = new Context(); } catch (_) { throw new Error(suspended); }
    let stream, stopped = false, watching = false;
    let deadline, watchdog, lastFrame = 0, mutedAt = 0, resumeAttempt = null, rejectStart;
    const tracks = () => stream?.getTracks() || [];
    function wake() {
      if (stopped || context.state === 'closed' || context.state === 'running') return;
      // A suspended iOS context can leave resume() pending indefinitely.
      // Never let that promise block permission, cancellation or a fresh tap.
      try {
        const attempt = Promise.resolve(context.resume());
        resumeAttempt = attempt;
        attempt.catch(() => {}).finally(() => {
          if (resumeAttempt === attempt) resumeAttempt = null;
          if (stopped) closeContext();
        });
      } catch (_) {}
    }
    function closeContext() {
      if (context.state === 'closed') return;
      try { Promise.resolve(context.close()).catch(() => {}); } catch (_) {}
    }
    function stop() {
      if (stopped) return;
      stopped = true;
      clearTimeout(deadline);
      clearInterval(watchdog);
      document.removeEventListener?.('visibilitychange', foreground);
      root.removeEventListener?.('pageshow', foreground);
      context.removeEventListener?.('statechange', stateChanged);
      for (const track of tracks()) {
        track.removeEventListener?.('ended', ended);
        track.removeEventListener?.('mute', muted);
        track.removeEventListener?.('unmute', unmuted);
        track.stop();
      }
      stream = null;
      closeContext();
      // A pending WebKit resume can complete just after close on permission denial.
      if (resumeAttempt) setTimeout(closeContext, 100);
      rejectStart?.(new Error('麦克风启动已取消'));
    }
    function fail(message) {
      if (stopped) return;
      if (watching || !rejectStart) onFailure(message);
      else rejectStart?.(new Error(message));
      stop();
    }
    function ended() { fail('麦克风连接中断，请重新启动录音'); }
    function muted() { mutedAt = Date.now(); }
    function unmuted() { mutedAt = 0; lastFrame = Date.now(); wake(); }
    function foreground() {
      if (stopped || document.hidden) return;
      if (tracks().some(t => t.readyState === 'ended')) { ended(); return; }
      lastFrame = Date.now();
      if (mutedAt) mutedAt = lastFrame;
      wake();
    }
    function stateChanged() {
      if (stopped || document.hidden) return;
      if (context.state === 'closed') { fail(suspended); return; }
      if (!resumeAttempt) wake();
    }
    function frame() { lastFrame = Date.now(); }
    function watch() {
      if (stopped || watching) return;
      watching = true;
      frame();
      watchdog = setInterval(() => {
        if (stopped || document.hidden) return;
        if (tracks().some(t => t.readyState === 'ended')) { ended(); return; }
        const now = Date.now();
        if (tracks().some(t => t.muted)) mutedAt ||= now;
        else mutedAt = 0;
        const blocked = context.state === 'suspended' || context.state === 'interrupted';
        if (blocked && !resumeAttempt) wake();
        if (now - lastFrame >= 5000 || (mutedAt && now - mutedAt >= 5000)) {
          fail(blocked ? suspended : noInput);
        }
      }, 1000);
    }

    document.addEventListener('visibilitychange', foreground);
    root.addEventListener('pageshow', foreground);
    context.addEventListener?.('statechange', stateChanged);
    wake();
    onStage('正在请求麦克风，请在系统提示中点允许', 'permission');
    const ready = new Promise((resolve, reject) => {
      rejectStart = reject;
      deadline = setTimeout(() => fail('等待麦克风授权超时，请检查浏览器的网站权限后重试'), 20000);
      let request;
      try {
        request = navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
      } catch (error) { fail(describe(error)); return; }
      Promise.resolve(request).then(input => {
        if (stopped) { input.getTracks().forEach(track => track.stop()); return; }
        stream = input;
        if (!tracks().length || tracks().some(track => track.readyState === 'ended')) { ended(); return; }
        for (const track of tracks()) {
          track.addEventListener?.('ended', ended);
          track.addEventListener?.('mute', muted);
          track.addEventListener?.('unmute', unmuted);
        }
        clearTimeout(deadline);
        if (context.state === 'suspended' || context.state === 'interrupted') {
          onStage('已获得权限，正在唤醒音频', 'activating');
          wake();
        }
        // Some engines only start rendering after the graph is connected.
        // Do not await resume() here. watch() verifies actual render callbacks.
        if (context.state === 'closed') { fail(suspended); return; }
        onStage('麦克风已开启，正在连接识别服务', 'ready');
        rejectStart = null;
        resolve(input);
      }).catch(error => fail(describe(error)));
    });
    ready.catch(() => {}); // Other startup work may fail before the caller awaits this.
    return {context, ready, watch, frame, wake, stop};
  }

  function mobileDevice() {
    return /iPhone|iPad|iPod|Android/i.test(navigator.userAgent || '') ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }

  // One bounded queue per recording. Submit each window exactly once, with
  // pause and finish behind any pending audio. Never retry through a different
  // transport after audio has left this page.
  class MobilePcmStream {
    constructor({channel, actual, limitSeconds}) {
      this.httpSegments = true;
      this.readyState = 0;
      this.bufferedAmount = 0;
      this.channel = channel;
      this.actual = actual;
      this.limit = limitSeconds;
      this.total = 0;
      this.buffer = new Int16Array(7 * 16000);
      this.length = 0;
      this.index = 0;
      this.queue = Promise.resolve();
      this.ending = false;
      Promise.resolve().then(() => {
        if (this.readyState !== 0) return;
        this.readyState = 1;
        this.onopen?.();
      });
    }
    emit(type, data = {}) {
      if (this.readyState === 1) {
        this.onmessage?.({data: JSON.stringify({demo_event: 'asr.stream.' + type, ...data})});
      }
    }
    send(message) {
      if (this.readyState !== 1 || this.ending) return;
      const event = JSON.parse(message);
      if (event.type === 'asr.stream.start') {
        this.emit('started', {channel: this.actual, selected_channel: this.channel, context_seconds: 7,
          max_connection_seconds: this.limit, transport: 'https'});
      } else if (event.type === 'asr.stream.append') {
        const binary = atob(event.audio);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        this.append(new Int16Array(bytes.buffer));
      } else if (event.type === 'asr.stream.commit') this.flush(false);
      else if (event.type === 'asr.stream.finish') this.flush(true);
    }
    append(pcm) {
      if (this.readyState !== 1 || this.ending) return;
      let offset = 0;
      while (offset < pcm.length && !this.ending && this.readyState === 1) {
        const count = Math.min(pcm.length - offset, this.buffer.length - this.length, this.limit * 16000 - this.total);
        this.buffer.set(pcm.subarray(offset, offset + count), this.length);
        this.length += count;
        this.total += count;
        offset += count;
        if (this.total >= this.limit * 16000) { this.flush(true, true); return; }
        if (this.length === this.buffer.length) this.flush(false);
        else if (this.length >= 3 * 16000) {
          let power = 0;
          for (let i = this.length - 1600; i < this.length; i++) power += this.buffer[i] ** 2;
          if (power < 1600 * 180 ** 2) this.flush(false);
        }
      }
    }
    flush(final, limitReached = false) {
      const pcm = this.buffer.slice(0, this.length);
      this.length = 0;
      this.ending = final;
      this.bufferedAmount += pcm.byteLength;
      if (this.bufferedAmount > 32 * 32000) {
        this.emit('error', {message:'上传积压，请检查手机网络后续录'});
        this.close();
        return;
      }
      const index = ++this.index;
      this.queue = this.queue.then(async () => {
        if (this.readyState !== 1) return;
        if (pcm.length) await this.submit(pcm, index);
        this.emit('done', {final, rollover: !final, window_index:index, limit_reached:limitReached});
      }).catch(error => {
        if (this.readyState !== 1) return;
        this.emit('error', {message: error.name === 'AbortError' ? '手机网络或识别服务响应超时' :
          error.name === 'SegmentError' ? error.message : '语音提交失败，请检查手机网络后重试'});
        this.close();
      }).finally(() => { this.bufferedAmount -= pcm.byteLength; });
    }
    async submit(pcm, index) {
      const controller = new AbortController();
      this.controller = controller;
      const timeout = setTimeout(() => controller.abort(), 35000);
      const start = Date.now();
      const heartbeat = setInterval(() => this.emit('heartbeat', {chunk_index:index,
        elapsed_ms: Date.now() - start, message:'正在等候本段文字…'}), 8000);
      try {
        this.emit('processing', {chunk_index:index, message:'正在识别本段…'});
        const response = await fetch('/api/asr/segment?channel=' + encodeURIComponent(this.channel), {
          method:'POST', headers:{'Content-Type':'application/octet-stream'}, body:pcm.buffer,
          signal:controller.signal, cache:'no-store', redirect:'error',
        });
        if (!response.ok) {
          const reason = response.status === 503 ? '本机识别服务暂不可用' :
            response.status === 429 ? '识别服务繁忙，请稍候再试' : '本段语音处理失败，请检查网络后重试';
          throw Object.assign(new Error(reason), {name:'SegmentError'});
        }
        const data = await response.json();
        if (typeof data.text !== 'string' || !['api-server','funasr-gpu','funasr-cpu'].includes(data.channel)) {
          throw new Error('Invalid segment reply');
        }
        if (data.channel !== this.actual) {
          this.actual = data.channel;
          this.emit('started', {channel:data.channel, selected_channel:this.channel, fallback_reason:data.fallback_reason,
            context_seconds:7, max_connection_seconds:this.limit, transport:'https'});
        }
        this.emit('result', {result:{channel:data.channel, corrected_text:data.text, stream:{
          chunk_index:index, revision:index, revision_scope:'window', replace:true, final:true, window_index:index,
        }}});
      } finally {
        clearInterval(heartbeat);
        clearTimeout(timeout);
        this.controller = null;
      }
    }
    close() {
      if (this.readyState === 3) return;
      this.readyState = 3;
      this.ending = true;
      this.controller?.abort();
      this.buffer.fill(0);
      this.onclose?.();
    }
  }

  root.beginMobileMic = beginMobileMic;
  root.MobilePcmStream = MobilePcmStream;
  root.isMobileAudioDevice = mobileDevice;
})(window);
