import importlib
import json
from pathlib import Path
import sys
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from test_tts_api import MP3, Response, values


@pytest.fixture
def app_module(monkeypatch, tmp_path):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CHATARCH_HOME', str(tmp_path / 'chatarch'))
    monkeypatch.setenv('CHATVOICE_HOME', str(tmp_path / 'voice'))
    # Service-plan tests can leave a database override that takes precedence over CHATVOICE_HOME.
    monkeypatch.setenv('MEETING_DB_PATH', str(tmp_path / 'accounts.sqlite'))
    monkeypatch.setenv('CHATVOICE_ASR_CHANNEL', 'stub-local')
    monkeypatch.setenv('CHATVOICE_ASR_PREWARM', '0')
    monkeypatch.setenv('CHATVOICE_OPENAI_API_KEY', 'unrelated-secret')
    for name, value in values('openai').items():
        monkeypatch.setenv(name, value)
    name = 'chatvoice.web.legacy_app'
    sys.modules.pop(name, None)
    module = importlib.import_module(name)
    monkeypatch.setattr(module, '_token_plan_key', lambda: pytest.fail('independent TTS borrowed legacy credential'))
    monkeypatch.setattr(module, '_fetch_models', lambda: {'count': 0, 'model_ids': []})
    yield module
    sys.modules.pop(name, None)


def test_web_dispatch_status_and_generic_headers(app_module, monkeypatch):
    module = importlib.import_module('chatvoice.tts_api')
    monkeypatch.setattr(module, '_open_request', lambda *_a, **_k: Response(MP3))
    client = TestClient(app_module.app)
    result = client.post('/api/tts', json={'text': 'synthetic'})
    assert result.status_code == 200, result.text
    assert result.content == MP3
    assert result.headers['X-TTS-Provider'] == 'openai'
    assert result.headers['X-TTS-Model'] == 'custom-model'
    assert result.headers['X-TTS-Voice'] == 'speaker-one'
    assert 'x-qwen-model' not in result.headers
    assert 'secret' not in str(result.headers)
    status = client.get('/api/status').json()
    assert status['tts']['configured']
    assert status['tts_model'] == 'custom-model'
    assert status['realtime_model'] == app_module.REALTIME_MODEL
    assert 'secret' not in json.dumps(status)
    assert client.post('/api/tts', json={'text': 'synthetic', 'voice': 'speaker-two'}).headers['X-TTS-Voice'] == 'speaker-two'


def test_web_save_is_explicit_and_checks_csrf_and_quota_before_production(app_module, monkeypatch):
    from chatvoice import audio_library

    calls = []

    def produce(req):
        calls.append(req.text)
        return {"audio": MP3, "provider": "test", "model": "custom-model", "voice": "speaker-one"}

    monkeypatch.setattr(app_module, "_tts_blocking", produce)
    monkeypatch.setattr(audio_library, "MAX_ITEMS", 1)
    client = TestClient(app_module.app)
    body = {"text": "private speech input", "save": True}
    assert client.post("/api/tts", json=body).status_code == 401
    account = {"account": "alice", "password": "offline-pass"}
    app_module.provision_managed_account(**account)
    logged = client.post("/api/auth/login", json=account)
    csrf = {"X-CSRF-Token": logged.json()["csrf_token"]}
    assert client.post("/api/tts", json=body).status_code == 403
    for invalid in (1, "true", None):
        response = client.post("/api/tts", json={**body, "save": invalid}, headers=csrf)
        assert response.status_code == 422
    assert calls == []
    for payload in ({"text": "temporary"}, {**body, "save": False}):
        result = client.post("/api/tts", json=payload)
        assert result.content == MP3 and "X-Audio-Id" not in result.headers
    library = app_module._audio_library()
    assert not library.path.exists()
    saved = client.post("/api/tts", json=body, headers=csrf)
    assert saved.content == MP3 and saved.headers["Cache-Control"] == "no-store"
    assert body["text"].encode() not in library.path.read_bytes()
    key = saved.headers["X-Audio-Id"]
    url = "/api/audio-library"
    item, = client.get(url).json()["data"]
    assert (item["id"], item["model"], item["voice"]) == (key, "custom-model", "speaker-one")
    clip = client.get(url + "/" + key)
    assert clip.content == MP3 and clip.headers["content-type"] == "audio/mpeg"
    assert client.post("/api/tts", json=body, headers=csrf).status_code == 409
    assert calls == ["temporary", body["text"], body["text"]]
    assert client.delete(url + "/" + key, headers=csrf).status_code == 200
    assert client.get(url + "/" + key).status_code == 404
    assert client.post("/api/tts", json=body, headers=csrf).status_code == 200


def test_web_save_does_not_persist_after_session_logout(app_module, monkeypatch):
    account = {"account": "alice", "password": "offline-pass"}
    user = app_module.provision_managed_account(**account)
    client = TestClient(app_module.app)
    logged = client.post("/api/auth/login", json=account)
    csrf = {"X-CSRF-Token": logged.json()["csrf_token"]}

    def logout_while_producing(_req):
        app_module._AUTH.logout(client.cookies[app_module.AUTH_COOKIE_NAME])
        return {"audio": MP3}

    monkeypatch.setattr(app_module, "_tts_blocking", logout_while_producing)
    out = client.post("/api/tts", json={"text": "transient", "save": True}, headers=csrf)
    assert out.status_code == 401
    assert app_module._audio_library().items(user["id"]) == []


def test_web_partial_503_and_upstream_502(app_module, monkeypatch):
    module = importlib.import_module('chatvoice.tts_api')
    monkeypatch.setattr(module, '_open_request', lambda *_a, **_k: Response(b'tts-secret error'))
    client = TestClient(app_module.app)
    result = client.post('/api/tts', json={'text': 'synthetic'})
    assert result.status_code == 502
    assert 'secret' not in result.text
    monkeypatch.setenv('CHATVOICE_TTS_API_KEY', '')
    monkeypatch.setitem(app_module._CHATVOICE_ENV, 'CHATVOICE_TTS_API_KEY', '')
    result = client.post('/api/tts', json={'text': 'synthetic'})
    assert result.status_code == 503
    assert not client.get('/api/status').json()['tts']['configured']


def test_profile_whitespace_cannot_silently_enable_legacy(app_module, monkeypatch):
    from chatvoice.config import ChatVoiceConfig
    config = {'CHATVOICE_TTS_API_KEY': ' '}
    for name in values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(app_module.EnvStore, 'load_active', lambda *_args: config)
    try:
        loaded = app_module._load_chatvoice_env_values()
        assert loaded['CHATVOICE_TTS_API_KEY'] == ' '
        assert not app_module.tts_api.tts_status(loaded)['configured']
    finally:
        ChatVoiceConfig.load_from_sources(override_values={name: '' for name in values()})


def test_ui_safe_native_channel_and_voice_selection():
    source = (Path(__file__).resolve().parents[1] / 'src/chatvoice/web/static/index.html').read_text()
    from test_web_static_contract import _function_body
    body = _function_body(source, 'renderAudioChannels')
    assert "createElement('option')" in body and 'textContent' in body
    assert '<label for="audio-channel">' in source
    assert '<label for="tts-voice-select">' in source
    assert "$('audio-channel').addEventListener('change'" in source
    assert "$('tts-voice-select').addEventListener('change'" in source
    assert "response.headers.get('X-TTS-Voice')" in source
    assert 'id="voice-options"' not in source


def test_catalog_refresh_preserves_channel_and_replaces_removed_voice():
    node = shutil.which('node')
    assert node, 'Node.js 22+ required for DOM contract execution'
    script = r"""
const {harness,assert}=require('./tests/nonbrowser_harness.cjs');
const app=harness();
const a={id:'tts-a',capability:'tts',kind:'api',selectable:true,provider:'A',voices:[{id:'a',label:'A'}],default_voice:'a'};
const b={id:'tts-b',capability:'tts',kind:'api',selectable:true,provider:'B',voices:[{id:'b',label:'B'}],default_voice:'b'};
const c={id:'voice-clone-qwen3',capability:'voiceclone',kind:'local',selectable:true,provider:'Local',voices:[{id:'clone',label:'克隆声音'}],default_voice:'clone'};
function refresh(){app.run('renderTtsVoices('+JSON.stringify({audio_channels:{default_channel:'tts-a',channels:[a,b,c]}})+')');}
refresh();app.run("selectAudioChannel('tts-b')");refresh();
assert.equal(app.element('audio-channel').value,'tts-b');
assert.equal(app.run('selectedVoiceId()'),'b');
b.voices=[{id:'new',label:'New'}];b.default_voice='new';refresh();
assert.equal(app.run('selectedVoiceId()'),'new');
assert.deepEqual(app.element('tts-voice-select').options.map(x=>x.value),['new']);
app.run("selectTtsVoice('clone')");refresh();
assert.equal(app.element('audio-channel').value,'voice-clone-qwen3');
assert.equal(app.element('clone-panel').hidden,false);
console.log('CATALOG_REFRESH_COMPLETE');
"""
    result = subprocess.run([node, '-e', script], cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines().count('CATALOG_REFRESH_COMPLETE') == 1
