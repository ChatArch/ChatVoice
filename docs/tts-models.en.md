# Speech Synthesis Backends

System TTS reads text through a server-configured endpoint. The web app lists voices by channel. One-shot cloning from a reference uses self-hosted Qwen3-TTS. See [Resources and dependencies](resources.md).

| Protocol | `CHATVOICE_TTS_API_TYPE` | Requirement |
| --- | --- | --- |
| OpenAI-compatible speech | `openai` | Provider supporting `/audio/speech` |
| Volcengine unidirectional streaming | `volcengine` | Resource ID and supported voices |
| Qwen WebSocket | `qwen` | Compatible endpoint, model entitlement and Plan credentials |

## OpenAI-compatible example

```dotenv
CHATVOICE_TTS_API_TYPE=openai
CHATVOICE_TTS_API_BASE=https://speech.example.com/v1
CHATVOICE_TTS_API_KEY=[REDACTED]
CHATVOICE_TTS_MODEL=your-tts-model
CHATVOICE_TTS_VOICES='[{"id":"voice-id","label":"Default voice"}]'
```

Replace every placeholder. The JSON voice catalog uses `label` for display and sends `id` to the provider. The web app merges compatible library voices for the channel and model. It chooses the library default when available or the first configured entry otherwise.

## Other protocols

Volcengine requires both `CHATVOICE_TTS_RESOURCE_ID` and `CHATVOICE_TTS_MODEL`. Set `CHATVOICE_TTS_API_BASE` to a versioned base such as `https://speech.example.com/api/v3`. The adapter appends `/tts/unidirectional`. The OpenAI-compatible adapter appends `/audio/speech` to its base.

Qwen WebSocket needs the full `ws` or `wss` endpoint, an `sk-sp` credential and model entitlement. Other protocols use their own providers’ credential policies.

Any nonempty independent TTS field enables completeness checks. Partial settings fail. With all independent fields empty, the default is the legacy Bailian Token Plan channel with `CHATVOICE_OPENAI_API_KEY`. Users can also select this channel explicitly when configured. Speech synthesis does not use independent notes or title credentials.

## Use and verify

1. Open voice studio and select a configured system voice.
2. Enter text, choose an available output format and generate.
3. Verify playback, then download the result.
4. Test voice/format changes separately; one successful example does not establish every protocol.

Provider/model/voice response headers should match the selection. Validate the real container, sample rate and playable audio, not merely its extension. Synthesis probes in `chatenv test -t chatvoice -I` consume provider quota.

[Configuration](configuration.md) · [Voice cloning](voice-cloning.md) · [Troubleshooting](troubleshooting.md)
