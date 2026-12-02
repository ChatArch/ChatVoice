"""Fixed-candidate review regressions; only provider boundaries are faked."""
import httpx
import pytest
from fastapi.testclient import TestClient
from test_nonbrowser_routes import flows_app, login, run_flow  # noqa: F401
from test_tts_web import app_module  # noqa: F401
from test_voice_library import make_release


@pytest.mark.parametrize('consent', [None, 'false'])
def test_clone_creation_requires_server_side_consent(flows_app, monkeypatch, consent):
    calls = []
    monkeypatch.setattr(flows_app, '_voiceclone_request_json', lambda *args: calls.append(args) or {'job_id': 'fixture'})
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=flows_app.app), base_url='https://app.example.test') as client:
            csrf = await login(client, flows_app, 'consent@example.test')
            data = {'text': 'synthetic'}
            if consent is not None:
                data['consent'] = consent
            result = await client.post('/api/voice-clone/jobs', data=data, headers=csrf,
                                       files={'reference_audio': ('fixture.wav', b'synthetic', 'audio/wav')})
            assert result.status_code == 400, result.text
            assert calls == [], 'rejected consent must not forward reference audio'
    run_flow(scenario())


@pytest.mark.parametrize('allow_default', [True, False])
def test_library_handoff_binds_variant_provider_and_model(app_module, monkeypatch, tmp_path, allow_default):
    from chatvoice.voice_library import import_release, load_library
    root = tmp_path / 'library'
    import_release(make_release(tmp_path / 'source'), root, default_variant='volc-05')
    library = load_library(root)
    assert library is not None
    for variant in library.manifest['variants']:
        if variant['engine'] == 'volc':
            variant['voice'] = 'shared-id'
    for clip in library.manifest['clips']:
        if clip['variant'] == 'volc-01':
            clip['model'] = 'model-a'
        if clip['variant'] == 'volc-05':
            clip['model'] = 'model-b'
    monkeypatch.setattr(app_module, '_voice_library', lambda: library)
    monkeypatch.setattr(app_module, '_audio_channels', lambda: {'channels': [
        {'id': 'tts-a', 'capability': 'tts', 'selectable': True, 'provider_id': 'volcengine', 'provider': '火山引擎', 'model': 'model-a', 'voices': [{'id': 'shared-id'}]},
        {'id': 'tts-b', 'capability': 'tts', 'selectable': allow_default, 'provider_id': 'volcengine', 'provider': '火山引擎', 'model': 'model-b', 'voices': [{'id': 'shared-id'}]},
    ]})
    payload = TestClient(app_module.app).get('/api/voice-library').json()
    voices = {v['id']: v for v in payload['voices']}
    assert voices['volc-01'].get('synth_channel') == 'tts-a'
    assert voices['volc-05'].get('synth_channel') == ('tts-b' if allow_default else None)
    assert voices['kokoro-zf']['synth_voice'] is None
    assert [v['id'] for v in voices.values() if v['default']] == (['volc-05'] if allow_default else [])
    assert payload['default_voice'] == ('shared-id' if allow_default else None)
