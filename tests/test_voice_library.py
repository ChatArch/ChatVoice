"""Voice library (merged TTS Lab): copied release, read-only audio with Range, synthesis jump."""

import asyncio
import hashlib
import json
import shutil

import httpx
import pytest

from test_meeting_audio_storage import audio_app  # noqa: F401  (fixture)

TEXTS = [("poem", "古诗 · 山居秋暝"), ("speech", "演讲 · 把第一步走出去"), ("story", "故事 · 给星星留一盏灯")]
VARIANTS = [
    ("volc-01", "volc", "VV 女声", "zh_female_vv_uranus_bigtts"),
    ("volc-05", "volc", "云舟 2.0 · 男声", "zh_male_m191_uranus_bigtts"),
    ("kokoro-zf", "kokoro", "Kokoro 女声", "zf_001"),
    ("edge-xiaoxiao", "edge", "晓晓 · 女声", "zh-CN-XiaoxiaoNeural"),
]
ENGINES = [
    {"id": "volc", "name": "豆包 Seed TTS 2.0", "type": "云 API", "description": "复用现有火山套餐。"},
    {"id": "kokoro", "name": "Kokoro 82M 中文", "type": "CPU 自托管", "description": "真实 ONNX CPU 推理。"},
    {"id": "edge", "name": "Microsoft Edge", "type": "在线语音基线", "description": "不是离线推理。"},
]


def make_release(base, name="20261120-v1"):
    release = base / name
    (release / "audio").mkdir(parents=True)
    (release / "licenses").mkdir()
    (release / "licenses" / "kokoro.txt").write_text("license text")
    clips = []
    for variant, engine, label, voice in VARIANTS:
        for text_id, _ in TEXTS:
            preview = f"audio/{variant}--{text_id}.mp3"
            original = f"audio/{variant}--{text_id}-original.wav"
            preview_bytes = b"ID3" + f"{variant}-{text_id}-preview".encode() * 40
            original_bytes = b"RIFF" + f"{variant}-{text_id}-original".encode() * 60
            (release / preview).write_bytes(preview_bytes)
            (release / original).write_bytes(original_bytes)
            clips.append({
                "variant": variant, "label": label, "voice": voice, "text_id": text_id, "src": preview, "original": original,
                "preview_sha256": hashlib.sha256(preview_bytes).hexdigest(), "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
                "model": "doubao-seed-tts-2.0" if engine == "volc" else "other", "duration_seconds": "12.5",
                "elapsed_seconds": "2.25", "original_extension": "wav", "source_sample_rate": "24000",
            })
    manifest = {
        "corpus": [{"id": text_id, "title": title, "text": "示例文本。", "source": "原创", "focus": "停顿与情绪"} for text_id, title in TEXTS],
        "engines": ENGINES,
        "variants": [{"id": v, "engine": e, "label": l, "voice": voice} for v, e, l, voice in VARIANTS],
        "clips": clips,
        "research": [{"id": "volc", "fit": "a very long research note that must not be shown"}],
        "counts": {"engines": 3, "voices": len(VARIANTS), "clips": len(clips)},
    }
    (release / "data.json").write_text(json.dumps(manifest, ensure_ascii=False))
    (release / "tts-listening-samples.zip").write_bytes(b"zip")
    (release / "index.html").write_text("<html>old site</html>")
    return release


# --- import ------------------------------------------------------------------------

def test_import_copies_release_verifies_every_clip_and_keeps_the_source(tmp_path):
    from chatvoice.voice_library import import_release, load_library

    source = make_release(tmp_path / "src")
    before = sorted(p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file())
    root = tmp_path / "data" / "voice-library"
    report = import_release(source, root, default_variant="volc-05")

    assert sorted(p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()) == before, "copy, never move"
    assert report["clips"] == len(VARIANTS) * len(TEXTS)
    assert report["files"] == 2 * len(VARIANTS) * len(TEXTS)
    assert report["mismatches"] == []
    copied = root / source.name
    assert (copied / "data.json").is_file() and (copied / "licenses" / "kokoro.txt").is_file()
    # The Lab's download-all zip comes along (byte-identical); the old static site does not.
    assert not (copied / "index.html").exists()
    assert (copied / "tts-listening-samples.zip").read_bytes() == (source / "tts-listening-samples.zip").read_bytes()
    assert report["bundle"] == "tts-listening-samples.zip"
    library = load_library(root)
    assert library.release == source.name
    assert library.default_variant == "volc-05"


def test_import_refuses_a_corrupt_clip_and_leaves_no_partial_library(tmp_path):
    from chatvoice.voice_library import LibraryError, import_release, load_library

    source = make_release(tmp_path / "src")
    (source / "audio" / "volc-05--poem.mp3").write_bytes(b"tampered")
    root = tmp_path / "voice-library"
    with pytest.raises(LibraryError, match="volc-05--poem.mp3"):
        import_release(source, root)
    assert load_library(root) is None
    assert not (root / source.name).exists()


def test_verify_detects_a_changed_file_after_import(tmp_path):
    from chatvoice.voice_library import import_release, load_library, verify_library

    root = tmp_path / "voice-library"
    import_release(make_release(tmp_path / "src"), root)
    assert verify_library(load_library(root))["mismatches"] == []
    (root / "20261120-v1" / "audio" / "edge-xiaoxiao--story.mp3").write_bytes(b"x")
    assert verify_library(load_library(root))["mismatches"] == ["audio/edge-xiaoxiao--story.mp3"]


# --- payload ------------------------------------------------------------------------

def test_payload_marks_only_channel_voices_as_synthesizable_and_hides_research(tmp_path):
    from chatvoice.voice_library import import_release, load_library

    root = tmp_path / "voice-library"
    import_release(make_release(tmp_path / "src"), root, default_variant="volc-05")
    library = load_library(root)
    payload = library.payload(synth_voice_ids={"zh_female_vv_uranus_bigtts", "zh_male_m191_uranus_bigtts"},
                              default_voice_id="zh_male_m191_uranus_bigtts", audio_base="/api/voice-library/audio")
    assert payload["available"] is True
    assert [text["id"] for text in payload["texts"]] == ["poem", "speech", "story"]
    voices = {voice["id"]: voice for voice in payload["voices"]}
    assert voices["volc-05"]["synth_voice"] == "zh_male_m191_uranus_bigtts"
    assert voices["volc-05"]["default"] is True
    assert voices["volc-01"]["default"] is False
    assert voices["kokoro-zf"]["synth_voice"] is None
    assert voices["edge-xiaoxiao"]["synth_voice"] is None
    clip = voices["volc-05"]["clips"][0]
    assert clip["url"] == "/api/voice-library/audio/audio/volc-05--poem.mp3"
    assert clip["download_url"].endswith("?download=1")
    assert clip["original_url"] == "/api/voice-library/audio/audio/volc-05--poem-original.wav"
    assert clip["original_download_url"].endswith("-original.wav?download=1")
    assert clip["original_ext"] == "wav"
    assert clip["elapsed_seconds"] == 2.25 and clip["sample_rate"] == 24000
    assert payload["texts"][0]["source"] == "原创" and payload["texts"][0]["focus"] == "停顿与情绪"
    assert payload["bundle_url"] == "/api/voice-library/audio/tts-listening-samples.zip?download=1"
    assert payload["bundle_bytes"] == 3
    assert len(voices["volc-05"]["clips"]) == 3
    for engine in payload["engines"]:
        assert engine["summary"] and len(engine["summary"]) <= 40 and engine["summary"].count("。") <= 1
    assert "research" not in json.dumps(payload) and "long research" not in json.dumps(payload)


def test_synth_voices_come_only_from_the_channel_model(tmp_path):
    from chatvoice.voice_library import import_release, load_library

    root = tmp_path / "voice-library"
    import_release(make_release(tmp_path / "src"), root)
    library = load_library(root)
    assert [v[0] for v in library.synth_voices(provider="volcengine", model="doubao-seed-tts-2.0")] == [
        "zh_female_vv_uranus_bigtts", "zh_male_m191_uranus_bigtts"]
    assert library.synth_voices(provider="volcengine", model="another-model") == []
    assert library.synth_voices(provider="openai", model="doubao-seed-tts-2.0") == []


# --- web ----------------------------------------------------------------------------

TTS_ENV = {
    "CHATVOICE_TTS_API_TYPE": "volcengine",
    "CHATVOICE_TTS_API_BASE": "https://openspeech.example.test/api/v3",
    "CHATVOICE_TTS_API_KEY": "test-only-tts-key",
    "CHATVOICE_TTS_MODEL": "doubao-seed-tts-2.0",
    "CHATVOICE_TTS_RESOURCE_ID": "seed-tts-2.0",
    "CHATVOICE_TTS_VOICES": json.dumps([{"id": "zh_female_vv_uranus_bigtts", "label": "VV 女声"}], ensure_ascii=False),
}


@pytest.fixture()
def library_app(audio_app, monkeypatch, tmp_path):
    from chatvoice.voice_library import import_release

    for key, value in TTS_ENV.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "data" / "voice-library"
    import_release(make_release(tmp_path / "src"), root, default_variant="volc-05")
    monkeypatch.setattr(audio_app, "VOICE_LIBRARY_DIR", root)
    return audio_app


def _get(module, path, **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=module.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            return await client.get(path, **kwargs)
    return asyncio.run(run())


def _post(module, path, payload):
    async def run():
        transport = httpx.ASGITransport(app=module.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            return await client.post(path, json=payload)
    return asyncio.run(run())


def test_library_endpoint_without_a_copied_release_is_empty(audio_app, monkeypatch, tmp_path):
    monkeypatch.setattr(audio_app, "VOICE_LIBRARY_DIR", tmp_path / "missing")
    response = _get(audio_app, "/api/voice-library")
    assert response.status_code == 200
    assert response.json()["available"] is False


def test_library_endpoint_lists_voices_and_default_from_the_tts_channel(library_app):
    payload = _get(library_app, "/api/voice-library").json()
    voices = {voice["id"]: voice for voice in payload["voices"]}
    assert voices["volc-05"]["synth_voice"] == "zh_male_m191_uranus_bigtts"
    assert voices["volc-05"]["default"] is True
    assert voices["edge-xiaoxiao"]["synth_voice"] is None
    assert "test-only-tts-key" not in json.dumps(payload)


def test_audio_route_serves_ranges_and_downloads_only_listed_files(library_app):
    full = _get(library_app, "/api/voice-library/audio/audio/volc-05--poem.mp3")
    assert full.status_code == 200
    assert full.headers["content-type"].startswith("audio/mpeg")
    assert full.headers.get("accept-ranges") == "bytes"
    part = _get(library_app, "/api/voice-library/audio/audio/volc-05--poem.mp3", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206
    assert part.content == full.content[:10]
    assert part.headers["content-range"].startswith("bytes 0-9/")
    download = _get(library_app, "/api/voice-library/audio/audio/volc-05--poem.mp3?download=1")
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]
    bundle = _get(library_app, "/api/voice-library/audio/tts-listening-samples.zip?download=1")
    assert bundle.status_code == 200 and "attachment" in bundle.headers["content-disposition"]
    original = _get(library_app, "/api/voice-library/audio/audio/volc-05--poem-original.wav")
    assert original.status_code == 200 and original.headers["content-type"].startswith("audio/")
    for bad in ["data.json", "audio/../data.json", "audio/%2e%2e/data.json", "licenses/kokoro.txt", "audio/missing.mp3", "..%2F..%2Fetc%2Fpasswd"]:
        assert _get(library_app, "/api/voice-library/audio/" + bad).status_code == 404, bad


def test_library_voice_can_be_synthesized_and_becomes_the_default(library_app, monkeypatch):
    seen = {}

    def fake_synthesize(settings, text, *, voice=None, format="mp3"):
        selected = settings.voices[0][0] if voice is None else voice
        if selected not in {voice_id for voice_id, _ in settings.voices}:
            raise library_app.tts_api.TTSConfigurationError("voice not offered by this channel")
        seen["voice"] = selected
        return {"audio": b"ID3fake", "provider": "volcengine", "model": settings.model, "voice": selected}

    monkeypatch.setattr(library_app.tts_api, "synthesize", fake_synthesize)
    status = _get(library_app, "/api/status").json()["tts"]
    assert status["default_voice"] == "zh_male_m191_uranus_bigtts"
    assert {"id": "zh_male_m191_uranus_bigtts", "label": "云舟 2.0 · 男声"} in status["voices"]
    assert status["voices"][0]["id"] == "zh_male_m191_uranus_bigtts"
    assert _post(library_app, "/api/tts", {"text": "你好"}).status_code == 200
    assert seen["voice"] == "zh_male_m191_uranus_bigtts"
    assert _post(library_app, "/api/tts", {"text": "你好", "voice": "zh_female_vv_uranus_bigtts"}).status_code == 200
    # A listen-only voice from another engine is never sent to the synthesis channel.
    assert _post(library_app, "/api/tts", {"text": "你好", "voice": "zh-CN-XiaoxiaoNeural"}).status_code == 503


def test_unconnected_engines_are_listed_as_not_integrated_channels(library_app):
    channels = {item["id"]: item for item in _get(library_app, "/api/channels").json()["channels"]}
    for channel_id in ("tts-kokoro", "tts-edge"):
        item = channels[channel_id]
        assert item["capability"] == "tts"
        assert item["health"]["state"] == "unintegrated"
        assert (item["auto"], item["active"], item["configured"]) == (False, False, False)
    assert channels["tts-kokoro"]["kind"] == "local"
    assert channels["tts-edge"]["kind"] == "api"


def test_bundle_can_be_added_to_an_existing_import(tmp_path):
    from chatvoice.voice_library import add_bundle, import_release, load_library

    source = make_release(tmp_path / "src")
    zip_bytes = (source / "tts-listening-samples.zip").read_bytes()
    (source / "tts-listening-samples.zip").unlink()
    root = tmp_path / "voice-library"
    import_release(source, root)
    assert load_library(root).bundle is None
    (source / "tts-listening-samples.zip").write_bytes(zip_bytes)
    report = add_bundle(source, root)
    assert report["bundle"] == "tts-listening-samples.zip" and report["byte_identical"]
    library = load_library(root)
    assert library.bundle == "tts-listening-samples.zip"
    assert library.resolve("tts-listening-samples.zip") is not None
    assert add_bundle(source, root)["already_present"] is True
