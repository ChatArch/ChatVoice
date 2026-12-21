"""Experimental, bounded anonymous Doubao web ASR transport.

VoiceGenie wire envelope adapted from kuxiaowo/wechat-asr-bridge (MIT).
See third_party/WeChat-ASR-Bridge-NOTICE.md. This is not an official API.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import re
import time
from urllib.parse import urlsplit
from urllib.request import getproxies_environment, proxy_bypass_environment

import aiohttp

from chatvoice.doubao_web_protocol import ProtocolError, decode_response, encode_request

DOUBAO_CHANNEL = 'doubao-web'
HOMEPAGE = 'https://www.doubao.com/chat/'
GATEWAY = 'wss://frontier-audio-web-ws.doubao.com/api/v2/sami/voicegenie'
# Public web application identifier from the upstream frontend, NOT an account key.
PUBLIC_APP_ID = 'GOqQpfo1fO7slHv8'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36')
MAX_HOME_BYTES = 2 * 1024 * 1024
MAX_FRAME_BYTES = 128 * 1024
MAX_TEXT_CHARACTERS = 64 * 1024
MAX_PCM_BYTES = 25 * 1024 * 1024


class DoubaoError(RuntimeError):
    def __init__(self, reason: str):
        self.reason = reason if reason in {'network', 'timeout', 'protocol', 'redirect', 'unavailable'} else 'protocol'
        super().__init__('Doubao web ASR ' + self.reason)


@dataclass(frozen=True)
class DoubaoResponse:
    text: str = ''
    terminal: bool = False
    valid_terminal: bool = False


def parse_guest(html: str) -> dict[str, str]:
    """Extract a newly allocated public visitor; never read a browser profile."""
    if not isinstance(html, str) or len(html.encode('utf-8')) > MAX_HOME_BYTES:
        raise DoubaoError('protocol')
    marker = re.search(r'window\._ROUTER_DATA\s*=\s*', html)
    if not marker:
        raise DoubaoError('protocol')
    parsed = None
    try:
        router, _ = json.JSONDecoder().raw_decode(html[marker.end():])
        layout = router['loaderData']['chat_layout']['chat_layout']
        device = str(layout['launchCore']['web_id'])
        version, aid = str(layout['pc_version']), str(layout['aid'])
        if (not device.isascii() or not device.isdigit() or not 0 < len(device) <= 32
                or int(device) <= 0 or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', version)
                or not re.fullmatch(r'[0-9]{1,16}', aid)):
            raise ValueError('invalid visitor')
        parsed = {'device_id': device, 'pc_version': version, 'aid': aid}
    except (KeyError, TypeError, ValueError, IndexError, RecursionError):
        pass
    if parsed is None:
        raise DoubaoError('protocol')
    return {
        'api_app_key': PUBLIC_APP_ID, 'namespace': 'VoiceGenie', 'version_code': '20800',
        'language': 'zh', 'device_platform': 'web', 'pkg_type': 'release_version',
        'pc_version': parsed['pc_version'], 'doubao_pc_version': parsed['pc_version'],
        'region': 'CN', 'sys_region': 'CN', 'samantha_web': '1',
        'use-olympus-account': '1', 'doubao_device_platform': 'web',
        'aid': parsed['aid'], 'real_aid': parsed['aid'], 'device_id': parsed['device_id'],
        'web_platform': 'browser',
    }


async def _refuse_redirect(_session, _context, _params):
    raise DoubaoError('redirect')


def _proxy_for(url: str) -> str | None:
    # Keep approved environment routing, but never enable aiohttp's .netrc
    # target/proxy credential discovery for this anonymous integration.
    proxies = getproxies_environment()
    target = urlsplit(url)
    if proxy_bypass_environment(target.hostname or '', proxies):
        return None
    return proxies.get(target.scheme) or proxies.get('https')


class DoubaoStream:
    """One normal visitor and upstream session per recorder commit window.

    PCM is sent once. Live windows share a capture clock so reconnect latency
    does not accumulate, while file submissions run at normal speed. Final
    success requires both ASREnded and SessionFinished.
    """
    def __init__(self, *, sample_rate: int = 16000, capture_started: float | None = None):
        if sample_rate != 16000:
            raise ValueError('Doubao web ASR requires sample_rate=16000')
        self.session: aiohttp.ClientSession | None = None
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.task_id = ''
        self.session_started = False
        self.session_finished = False
        self.finishing = False
        self.asr_ended = False
        self._finish_sent = False
        self._finals: list[str] = []
        self._interim = ''
        self._text_characters = 0
        self._sequence = 0
        self._sent_bytes = 0
        self._send_started = capture_started
        self._live = capture_started is not None
        self.pace_audio = True

    async def _send(self, event: str, **fields) -> None:
        if self.ws is None:
            raise DoubaoError('protocol')
        failed = False
        try:
            await asyncio.wait_for(self.ws.send_bytes(encode_request(event, PUBLIC_APP_ID, task_id=self.task_id, **fields)), 15)
        except asyncio.TimeoutError:
            raise DoubaoError('timeout') from None
        except (aiohttp.ClientError, OSError, RuntimeError, ConnectionError):
            failed = True
        if failed:
            raise DoubaoError('network')

    async def _read(self, timeout: float = 15) -> dict:
        if self.ws is None:
            raise DoubaoError('protocol')
        failed = False
        message = None
        try:
            message = await asyncio.wait_for(self.ws.receive(), timeout)
        except asyncio.TimeoutError:
            raise DoubaoError('timeout') from None
        except (aiohttp.ClientError, OSError, RuntimeError, ConnectionError):
            failed = True
        if failed or message is None or message.type not in {aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY}:
            raise DoubaoError('network')
        data = message.data
        if not isinstance(data, (str, bytes)) or len(data) > MAX_FRAME_BYTES:
            raise DoubaoError('protocol')
        body = None
        try:
            body = decode_response(data)
        except (ProtocolError, UnicodeError, ValueError, TypeError, RecursionError):
            pass
        if (not isinstance(body, dict) or body.get('status_code') != 20000000
                or not isinstance(body.get('event'), str)):
            raise DoubaoError('protocol')
        if body['event'] in {'TaskFailed', 'SessionFailed'}:
            raise DoubaoError('unavailable')
        return body

    async def start(self) -> DoubaoResponse:
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_refuse_redirect)
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15), cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False, trace_configs=[trace],
        )
        failed = None
        try:
            async with self.session.get(HOMEPAGE, headers={'User-Agent': USER_AGENT, 'Accept-Language': 'zh-CN,zh;q=0.9'}, allow_redirects=False, proxy=_proxy_for(HOMEPAGE)) as response:
                if response.status != 200:
                    raise DoubaoError('unavailable')
                data = bytearray()
                async for piece in response.content.iter_chunked(64 * 1024):
                    if len(data) + len(piece) > MAX_HOME_BYTES:
                        raise DoubaoError('protocol')
                    data.extend(piece)
                try:
                    html = bytes(data).decode('utf-8')
                except UnicodeError:
                    raise DoubaoError('protocol') from None
            context = parse_guest(html)
            self.ws = await self.session.ws_connect(
                GATEWAY, params=context, headers={'User-Agent': USER_AGENT, 'Origin': 'https://www.doubao.com'},
                max_msg_size=MAX_FRAME_BYTES, proxy=_proxy_for(GATEWAY),
            )
            await self._send('StartTask')
            response = await self._read()
            task = response.get('task_id')
            if response['event'] != 'TaskStarted' or not isinstance(task, str) or not 0 < len(task) <= 256:
                raise DoubaoError('protocol')
            self.task_id = task
            await self._send('StartSession', payload={'business': 1, 'request_type': 3, 'asr': {
                'audio_info': {'channel': 1, 'format': 'pcm', 'sample_rate': 16000}}})
            response = await self._read()
            if response['event'] != 'SessionStarted':
                raise DoubaoError('protocol')
            self.session_started = True
            return DoubaoResponse()
        except asyncio.TimeoutError:
            failed = 'timeout'
        except (aiohttp.ClientError, OSError):
            failed = 'network'
        except DoubaoError:
            await self.close()
            raise
        if failed:
            await self.close()
            raise DoubaoError(failed)
        raise DoubaoError('protocol')

    async def send_pcm(self, pcm: bytes) -> None:
        if not self.session_started or self.finishing or not isinstance(pcm, bytes) or len(pcm) % 2:
            raise DoubaoError('protocol')
        if self._sent_bytes + len(pcm) > MAX_PCM_BYTES:
            raise DoubaoError('protocol')
        if self._send_started is None:
            self._send_started = time.monotonic()
        for offset in range(0, len(pcm), 3200):
            piece = pcm[offset:offset + 3200]
            before = time.monotonic()
            self._sequence += 1
            await self._send('TaskRequest', audio=piece, sequence=self._sequence)
            self._sent_bytes += len(piece)
            delay = self._send_started + self._sent_bytes / 32000 - time.monotonic()
            if self._live:
                # Catch up only buffered microphone audio after a handshake.
                # Bound short bursts at 2x and never get ahead of capture.
                delay = max(delay, before + len(piece) / 64000 - time.monotonic())
            if self.pace_audio and delay > 0:
                await asyncio.sleep(delay)

    async def finish(self) -> None:
        if not self.session_started or self.finishing:
            raise DoubaoError('protocol')
        self.finishing = True
        await self._send('EndASR')

    async def receive(self, *, timeout: float = 15) -> DoubaoResponse:
        body = await self._read(timeout)
        event = body['event']
        if event == 'ASRResponse':
            payload = body.get('payload', {})
            parsed = None
            try:
                parsed = json.loads(payload) if isinstance(payload, str) else payload
            except (ValueError, TypeError, RecursionError):
                pass
            if not isinstance(parsed, dict) or not isinstance(parsed.get('results'), list) or len(parsed['results']) > 256:
                raise DoubaoError('protocol')
            interim = []
            characters = self._text_characters
            for result in parsed['results']:
                if not isinstance(result, dict) or not isinstance(result.get('text'), str) or not isinstance(result.get('is_interim'), bool):
                    raise DoubaoError('protocol')
                text = result['text']
                characters += len(text)
                if characters > MAX_TEXT_CHARACTERS:
                    raise DoubaoError('protocol')
                if result['is_interim']:
                    interim.append(text)
                else:
                    self._finals.append(text)
                    self._text_characters += len(text)
            # Hypotheses replace each other and are never appended to finals.
            self._interim = ''.join(interim)
            return DoubaoResponse(text=''.join(self._finals) + self._interim)
        if event == 'ASREnded':
            if not self.finishing or self.asr_ended or self._interim:
                raise DoubaoError('protocol')
            self.asr_ended = True
            await self._send('FinishSession')
            self._finish_sent = True
            return DoubaoResponse()
        if event == 'SessionFinished':
            if not self.asr_ended or not self._finish_sent:
                raise DoubaoError('protocol')
            self.session_finished = True
            return DoubaoResponse(text=''.join(self._finals), terminal=True, valid_terminal=True)
        raise DoubaoError('protocol')

    async def close(self) -> None:
        if self.ws is not None:
            if self.session_started and not self.session_finished:
                with suppress(Exception):
                    await asyncio.wait_for(self._send('CancelSession'), 2)
            with suppress(Exception):
                await asyncio.wait_for(self.ws.close(), 3)
            self.ws = None
        if self.session is not None:
            with suppress(Exception):
                await asyncio.wait_for(self.session.close(), 3)
            self.session = None
