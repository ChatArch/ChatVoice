# Resources and Dependencies

**You can keep the web app running and start GPU inference on demand.** Reading an existing meeting takes no model. New transcription needs one recognition channel, which can run on a CPU. System voices can use an external speech API. Cloning from a reference recording currently requires the clone lab and self-hosted Qwen3-TTS.

## What can be switched off?

| Feature | Resources | Effect of an outage |
| --- | --- | --- |
| Web app, meetings and saved work | Web runtime, writable SQLite database and persistent files. Accounts also use ChatLogin | With all inference stopped, you can still read meetings, edit text and play or download retained files. Guest data stays in the current browser |
| Recording and import transcription | Local FunASR on CPU or GPU, an HTTP ASR endpoint or authorized Volcengine Agent Plan. Some decoding and large uploads need FFmpeg | No new transcription without a working channel. Existing text remains available |
| Summaries, note revisions and Todos | One shared notes endpoint with its own address, key and model | AI generation and revisions depend on this endpoint. Manual editing works without a model |
| Automatic titles | Separate title endpoint or compatible legacy configuration | You can still edit titles manually |
| System voices | Volcengine, OpenAI-compatible speech, Qwen WebSocket or Bailian Token Plan. Some conversion and validation requires FFmpeg | An unavailable channel cannot generate new audio. External TTS works with the cloning GPU off |
| One-shot voice cloning | Signed-in user, authorized 3–30 second reference WAV, verbatim transcript, clone lab on the web host and self-hosted Qwen3-TTS | Generation fails if either service stops. There is no automatic switch to paid TTS |
| Speech with registered voices | Self-hosted Qwen3-TTS or CosyVoice3 for certain presets. A configured Yunzhou system voice uses Volcengine directly | Only voices that depend on the stopped service are affected. See the [speech API](speech-api.md) |
| Realtime conversation | Bailian Token Plan WebSocket access and realtime model entitlement | You can still transcribe or synthesize through other channels |
| Meeting copilot | Internal beta, off by default. Quick answers require the independent notes endpoint | Standard meeting features work with copilot off |

The `[web]` extra excludes local FunASR, PyTorch and CUDA. SQLite holds meetings and audio references. Back up [audio files](recording-storage.md) separately. Preview clips, saved works and new synthesis have separate dependencies. A playable preview cannot confirm synthesis availability.

## Choose transcription for an always-on web app

### Transcribe on the local CPU

Set these three fields in the server’s [ChatEnv profile](configuration.md#chatenv). Also set `CUDA_VISIBLE_DEVICES=-1` for the **web process**. Keep that process variable separate from any GPU inference service.

```dotenv
CHATVOICE_LOCAL_ASR_DEVICES=cpu
CHATVOICE_ASR_CHANNEL=funasr-cpu
CHATVOICE_ASR_PREWARM=0
```

Install CPU PyTorch, FunASR and their dependencies separately. Cache the model or allow the initial download. With prewarming off, the first transcription still loads the model, consuming CPU and memory and adding startup latency.

- `CHATVOICE_LOCAL_ASR_DEVICES` limits local recognition devices available to the web process. The compatibility default is `cpu,gpu`. Other choices are `cpu`, `gpu` and `none`. Disabled local channels disappear from the list and automatic routing. Direct requests for them are rejected.
- `CHATVOICE_ASR_CHANNEL` sets the initial selection. Users can change it and save a browser preference. `CHATVOICE_ASR_PREWARM=0` affects startup prewarming only.
- `auto` tries authorized Volcengine Agent Plan, configured HTTP ASR, allowed local GPU and allowed local CPU in order, skipping unavailable channels. A fixed selection reports its own failure. Experimental Doubao web requires manual selection. The test stub produces no real transcription.

**The device limit applies only to local ASR.** Selecting an external channel can still send audio off-host in CPU mode. If audio must remain on the host, select a fixed local channel and review the other available channels and network access policy.

### Move inference to a separate service

To forward audio to another service, set `CHATVOICE_ASR_API_URL` to its full transcription endpoint. It accepts a multipart `file` and returns JSON with a `text` field. Set `CHATVOICE_ASR_API_KEY` if the endpoint requires Bearer authentication.

```dotenv
CHATVOICE_LOCAL_ASR_DEVICES=none
CHATVOICE_ASR_CHANNEL=api-server
CHATVOICE_ASR_API_URL=https://asr.example.com/transcribe
CHATVOICE_ASR_PREWARM=0
```

To review existing content only, switch to `CHATVOICE_ASR_CHANNEL=auto`, leave the HTTP ASR URL empty and turn off Agent Plan user-audio permission. With `none` and no automatic channel, automatic transcription returns HTTP 503 and the web app stays available. Independent TTS and cloning services are unaffected.

## Which features need API keys?

| Server-side use | Configuration |
| --- | --- |
| Local FunASR | Recognition needs no provider key. The first model download may require network access |
| Volcengine Agent Plan ASR | Separate `CHATVOICE_ASR_PLAN_API_KEY`. Confirm entitlement, audio processing permission and billing terms before enabling `CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED` |
| Notes and titles | Configure `API_BASE`, `API_KEY` and `MODEL` under the `CHATVOICE_MEETING_NOTES_` and `CHATVOICE_MEETING_TITLE_` prefixes respectively. Older deployments can use [legacy text providers](text-models.md) |
| System voices | Independent `CHATVOICE_TTS_API_KEY` plus [protocol, address, model and voices](tts-models.md). The legacy Bailian Token Plan channel and realtime conversation use `CHATVOICE_OPENAI_API_KEY` |
| Self-hosted cloning | ChatVoice uses a loopback HTTP address in `CHATVOICE_CLONE_LAB_URL` and a trusted HTTPS origin in `CHATVOICE_CLONE_LAB_ORIGIN`, which defaults to `CHATVOICE_PUBLIC_ORIGIN`. Self-hosted one-shot Qwen3-TTS needs no cloud TTS key |

Administrators and owners can manage samples and recipes in the [`/clone` lab](voice-cloning.md). Signed-in users can use one-shot cloning. Other providers selected in the lab may require their own credentials. `CHATVOICE_VOICECLONE_URL` is only for inspecting and cleaning up legacy IndexTTS jobs.

The server manages provider keys. The browser uses a login session. Programs calling `/v1/audio/speech` use a ChatVoice personal token with the `speech:generate` scope. External channels receive the corresponding audio or text and may consume quota.

## Verify availability

1. Open **Settings → Model channels** or read `GET /api/channels` for configuration and recent results. The top-level `ok` in `GET /api/heartbeat` reflects web and storage health. Check `asr.status` and `asr.prewarm_status` separately.
2. Check `local_devices`, `channels` and `routing.actual` in `GET /api/asr/channels`. `GET /api/asr/health` reads configuration and cached status. With no automatic route, `actual` is `null` and `fallback_reason` is `unavailable`.
3. To verify CPU recognition, select **local CPU** and test with a short, authorized recording. Confirm `funasr-cpu` handled it and compare the transcript with the recording. This loads the CPU model.
4. `GET /api/audio/channels` lists voices. `GET /api/voice-clone/status` and `GET /api/clone-lab/status` only describe configuration or access. Check the chosen backend and, when permitted to use its resources, generate and listen to a short clip.

## Optional Teochew speech

Choose literary reading for scripts or colloquial speech for conversation. Try short sentences first. Colloquial mode rewrites a limited vocabulary. Check local names and tone changes by ear. Each request accepts up to 100 characters. Download the WAV or opt in to saving it to your private library.

Set `CHATVOICE_TEOREAD_OWNER_ID` to the authorized account ID and `CHATVOICE_TEOREAD_SOCKET` to the absolute path of a private Unix socket. The mode is hidden for other accounts and when the socket is absent. The separate worker keeps the reference voice. It receives `POST /synthesize` with JSON fields `text` and `mode` (`literary` or `colloquial`) and returns PCM16 WAV with Content-Length. No automatic cloud fallback is used.

[潮读 TeoRead TTS by Joshua](https://huggingface.co/Joshlabsapp/TeoRead-TTS) · [www.askbible.me](https://www.askbible.me) · God is love. Weights and voice samples are separate. See the [license](https://huggingface.co/Joshlabsapp/TeoRead-TTS/blob/main/LICENSE.md) for noncommercial use, attribution and religious-use restrictions. Credit published audio with “Voice by TeoRead TTS”.
