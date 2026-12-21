"""Offline contracts for the explicit experimental Doubao web ASR route."""
import asyncio
import base64
import json
from types import SimpleNamespace

import aiohttp
import pytest
from test_meeting_audio_storage import audio_app


def adapter():
    try:
        from chatvoice import doubao_web_asr
    except ImportError:
        pytest.fail('The explicit Doubao web ASR adapter is not implemented')
    return doubao_web_asr


def guest_html():
    data = {'loaderData': {'chat_layout': {'chat_layout': {
        'launchCore': {'web_id': '123456789'}, 'pc_version': '1.0.0', 'aid': '497858'
    }}}}
    return '<script>window._ROUTER_DATA = ' + json.dumps(data) + ';</script>'


def test_doubao_is_explicit_without_changing_auto_or_needing_a_key():
    from chatvoice.asr_routing import AsrRouter, PlanSettings
    router = AsrRouter(PlanSettings.from_mapping({}))
    assert router.resolve('doubao-web').actual == 'doubao-web'
    assert router.resolve('auto').actual == 'funasr-gpu'
    status = router.status('doubao-web')
    assert status['selected'] == status['actual'] == 'doubao-web'
    assert status['fallback_reason'] is None


def test_channels_describe_cloud_and_experimental_boundary_without_network(audio_app, monkeypatch):
    import httpx
    async def blocked(*args, **kwargs):
        pytest.fail('Public status reads must not initialize a visitor or run ASR')
    monkeypatch.setattr(aiohttp.ClientSession, 'get', blocked)
    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=audio_app.app), base_url='https://app.example.test') as client:
            response = await client.get('/api/asr/channels')
            assert response.status_code == 200
            channel = response.json()['channels']['doubao-web']
            assert channel['engine'] == 'doubao-web'
            assert channel['experimental'] is True
            assert channel['requires_api_key'] is False
            assert '豆包' in channel['label']
            health = await client.get('/api/asr/health?selected=doubao-web')
            assert health.status_code == 200
            assert health.json()['actual'] == 'doubao-web'
    asyncio.run(flow())


def test_upload_dispatch_preserves_explicit_provider_and_never_falls_back(audio_app, monkeypatch):
    module = adapter()
    calls = []
    def recognize(data, name):
        calls.append((data, name))
        return audio_app.normalize_asr_result('doubao-web', '实际返回', meta={'engine': 'doubao-web'})
    monkeypatch.setattr(audio_app, '_doubao_asr', recognize, raising=False)
    monkeypatch.setattr(audio_app, '_funasr_gpu_asr', lambda *args: pytest.fail('Explicit cloud selection must not fall back'))
    result = audio_app.transcribe_audio_bytes('doubao-web', b'fake-audio', 'a.wav', False)
    assert calls == [(b'fake-audio', 'a.wav')]
    assert result['raw_text'] == '实际返回'
    assert result['meta']['selected_channel'] == result['meta']['actual_channel'] == 'doubao-web'
    def failed(*args):
        raise module.DoubaoError('network')
    monkeypatch.setattr(audio_app, '_doubao_asr', failed)
    with pytest.raises(module.DoubaoError, match='network'):
        audio_app.transcribe_audio_bytes('doubao-web', b'fake-audio', 'a.wav')


def test_guest_parser_uses_only_server_supplied_bounded_metadata():
    module = adapter()
    result = module.parse_guest(guest_html())
    assert result['device_id'] == '123456789'
    assert result['aid'] == '497858'
    for bad in ['<html>login</html>', guest_html().replace('123456789', '../foreign'), 'x' * (module.MAX_HOME_BYTES + 1)]:
        with pytest.raises(module.DoubaoError):
            module.parse_guest(bad)


def test_protocol_roundtrip_uses_original_voicegenie_envelope():
    adapter()
    from chatvoice.doubao_web_protocol import encode_request, decode_response
    frame = encode_request('StartTask', 'public-app-id')
    assert b'VoiceGenie' in frame and b'StartTask' in frame
    assert decode_response(json.dumps({'event': 'ASREnded', 'status_code': 20000000}))['event'] == 'ASREnded'
    with pytest.raises(ValueError):
        decode_response(b'\x12\xff')


def test_anonymous_transport_disables_ambient_netrc_credentials(monkeypatch):
    module = adapter()
    calls = []
    class StopBeforeNetwork(Exception):
        pass
    def capture(**kwargs):
        calls.append(kwargs)
        raise StopBeforeNetwork()
    monkeypatch.setattr(module.aiohttp, 'ClientSession', capture)
    async def flow():
        with pytest.raises(StopBeforeNetwork):
            await module.DoubaoStream().start()
    asyncio.run(flow())
    assert calls[0]['trust_env'] is False, 'Anonymous ASR must not consult target .netrc credentials'


def test_explicit_environment_proxy_is_preserved_without_target_auth_lookup(monkeypatch):
    module = adapter()
    choose = getattr(module, '_proxy_for', None)
    assert callable(choose), 'Preserve approved proxy routing without enabling ambient target credentials'
    monkeypatch.setattr(module, 'getproxies_environment', lambda: {'https': 'http://proxy.example.test:7890', 'no': 'www.doubao.com'})
    assert choose(module.HOMEPAGE) is None
    assert choose(module.GATEWAY) == 'http://proxy.example.test:7890'


class FakeWS:
    def __init__(self):
        self.events = asyncio.Queue()
        self.sent = []
        self.closed = False
    async def send_bytes(self, data):
        self.sent.append(data)
    async def receive(self):
        value = await self.events.get()
        return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(value), '')
    async def close(self):
        self.closed = True
    def enqueue(self, event, **fields):
        self.events.put_nowait({'event': event, 'status_code': 20000000, **fields})


def test_native_stream_sends_pcm_once_and_requires_both_terminal_events(monkeypatch):
    module = adapter()
    async def flow():
        stream = module.DoubaoStream(sample_rate=16000)
        ws = FakeWS()
        stream.ws = ws
        stream.task_id = 'task-test'
        stream.session_started = True
        stream.pace_audio = False
        await stream.send_pcm(b'\1\0' * 160)
        await stream.send_pcm(b'\2\0' * 160)
        await stream.finish()
        assert sum(b'\1\0' * 160 in packet for packet in ws.sent) == 1
        assert sum(b'\2\0' * 160 in packet for packet in ws.sent) == 1
        ws.enqueue('ASRResponse', payload={'results': [{'text': '你好', 'is_interim': False}]})
        response = await stream.receive()
        assert response.text == '你好' and not response.terminal
        ws.enqueue('ASREnded')
        response = await stream.receive()
        assert not response.terminal
        assert b'FinishSession' in ws.sent[-1]
        ws.enqueue('SessionFinished')
        response = await stream.receive()
        assert response.text == '你好' and response.terminal and response.valid_terminal
        await stream.close()
        assert ws.closed
    asyncio.run(asyncio.wait_for(flow(), 3))


@pytest.mark.parametrize('payload', [
    {'event': 'SessionFinished', 'status_code': 20000000},
    {'event': 'ASRResponse', 'status_code': 400, 'payload': {'results': []}},
    {'event': 'ASRResponse', 'status_code': 20000000, 'payload': {'results': [{'text': 123, 'is_interim': False}]}},
])
def test_malformed_or_out_of_order_upstream_cannot_look_successful(payload):
    module = adapter()
    async def flow():
        stream = module.DoubaoStream(sample_rate=16000)
        ws = FakeWS()
        stream.ws = ws
        stream.task_id = 'task-test'
        stream.session_started = True
        ws.events.put_nowait(payload)
        with pytest.raises(module.DoubaoError):
            await stream.receive(timeout=0.2)
        await stream.close()
        assert ws.closed
    asyncio.run(asyncio.wait_for(flow(), 3))


def test_stream_timeout_and_wrong_sample_rate_are_explicit():
    module = adapter()
    with pytest.raises(ValueError, match='16000'):
        module.DoubaoStream(sample_rate=48000)
    async def flow():
        stream = module.DoubaoStream()
        stream.ws = FakeWS()
        with pytest.raises(module.DoubaoError, match='timeout'):
            await stream.receive(timeout=0.01)
        await stream.close()
    asyncio.run(asyncio.wait_for(flow(), 3))


def test_interim_hypotheses_replace_without_accumulating_or_becoming_finals():
    module = adapter()
    async def flow():
        stream = module.DoubaoStream()
        stream.ws = FakeWS()
        stream.session_started = True
        for text, interim, expected in [
            ('你', True, '你'), ('你好', True, '你好'), ('你好。', False, '你好。'),
            ('下', True, '你好。下'), ('下一句。', False, '你好。下一句。'),
        ]:
            stream.ws.enqueue('ASRResponse', payload={'results': [{'text': text, 'is_interim': interim}]})
            assert (await stream.receive()).text == expected
        stream.ws.enqueue('ASRResponse', payload={'results': [{'text': '未确认', 'is_interim': True}]})
        assert (await stream.receive()).text.endswith('未确认')
        await stream.finish()
        stream.ws.enqueue('ASREnded')
        with pytest.raises(module.DoubaoError, match='protocol'):
            await stream.receive()
        await stream.close()
    asyncio.run(asyncio.wait_for(flow(), 3))


def test_live_pacing_catches_up_only_handshake_time(monkeypatch):
    module = adapter()
    clock = [1.25]
    async def tick(delay):
        clock[0] += delay
    async def send(*args, **kwargs):
        pass
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(sleep=tick))
    async def flow():
        stream = module.DoubaoStream(capture_started=0.0)
        stream.session_started = True
        stream._send = send
        await stream.send_pcm(bytes(32000))
        assert clock[0] == pytest.approx(1.75)  # Catch-up capped at 2x.
        await stream.send_pcm(bytes(32000 * 3))
        assert clock[0] == pytest.approx(4.0)
        file_stream = module.DoubaoStream()
        file_stream.session_started = True
        file_stream._send = send
        await file_stream.send_pcm(bytes(32000))
        assert clock[0] == pytest.approx(5.0)
    asyncio.run(flow())


@pytest.mark.parametrize('mode', ['manual', 'auto', 'pause-finish', 'pause-resume-finish', 'disconnect'])
def test_recording_commit_windows_use_native_doubao_without_cumulative_replay(audio_app, monkeypatch, mode):
    streams = []
    class Cloud:
        def __init__(self, **kwargs):
            self.audio = []
            self.events = asyncio.Queue()
            self.closed = False
            streams.append(self)
        async def start(self):
            return SimpleNamespace(terminal=False, text='')
        async def send_pcm(self, data):
            self.audio.append(data)
        async def finish(self):
            await self.events.put(SimpleNamespace(terminal=True, valid_terminal=True, text=f'豆包窗口{len(streams)}'))
        async def receive(self, *, timeout=15):
            response = await self.events.get()
            await asyncio.sleep(0.001)  # Finish may arrive before the pause acknowledgement.
            return response
        async def close(self):
            self.closed = True
    class Client:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.sent = []
        async def receive(self):
            return await self.queue.get()
        async def send_json(self, payload):
            self.sent.append(payload)
            if mode == 'manual' and payload.get('demo_event') == 'asr.stream.done' and not payload.get('final'):
                await self.queue.put({'bytes': b'\2\0' * 80})
                await self.queue.put({'text': json.dumps({'type': 'asr.stream.finish'})})
    monkeypatch.setattr(audio_app, 'DoubaoStream', Cloud, raising=False)
    client = Client()
    async def flow():
        if mode == 'auto':
            # No partial responses, no manual pause: split on quiet first, then
            # at the hard limit for continuous speech, over the old 20 s cap.
            for data in [bytes(32000 * 3)] + [b'\0\x10' * 16000] * 18:
                await client.queue.put({'bytes': data})
        else:
            await client.queue.put({'bytes': b'\1\0' * 80})
            if mode == 'disconnect':
                await client.queue.put({'type': 'websocket.disconnect'})
            else:
                await client.queue.put({'text': json.dumps({'type': 'asr.stream.commit'})})
                if mode == 'pause-resume-finish':
                    await client.queue.put({'bytes': b'\2\0' * 80})
        if mode not in {'manual', 'disconnect'}:
            await client.queue.put({'text': json.dumps({'type': 'asr.stream.finish'})})
        return await audio_app._run_plan_stream(client, audio_app.AsrStreamSession(channel='doubao-web'), 'doubao-web')
    assert asyncio.run(asyncio.wait_for(flow(), 3)) is None
    assert audio_app._ASR_HEALTH['inflight'] == 0
    assert all(stream.closed for stream in streams)
    if mode == 'disconnect':
        assert not client.sent
        return
    if mode == 'auto':
        assert [b''.join(stream.audio) for stream in streams] == [bytes(32000 * 3)] + [b'\0\x10' * 16000 * 6] * 3
    else:
        expected = [[b'\1\0' * 80]] if mode == 'pause-finish' else [[b'\1\0' * 80], [b'\2\0' * 80]]
        assert [stream.audio for stream in streams] == expected
    assert client.sent[-1]['demo_event'] == 'asr.stream.done' and client.sent[-1]['final']
    assert not any(event['demo_event'] == 'asr.stream.error' for event in client.sent)
    outputs = [event['result'] for event in client.sent if event.get('demo_event') == 'asr.stream.result']
    assert [r['raw_text'] for r in outputs] == [f'豆包窗口{i + 1}' for i in range(len(streams))]
    assert all(r['meta']['actual_channel'] == 'doubao-web' for r in outputs)


def test_wrong_rate_rejected_before_recording_cloud_upload(audio_app):
    # Browser uses 16k; other explicitly requested rates must fail before upstream initialization.
    with pytest.raises(ValueError, match='16000'):
        audio_app.AsrStreamSession(channel='doubao-web', sample_rate=48000)
