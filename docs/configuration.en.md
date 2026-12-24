# Configuration Reference

See [Resources and dependencies](resources.md) to choose CPU transcription, dedicated inference or web-only operation. This reference follows `ChatVoiceConfig`. Keep credentials in server-side ChatEnv. The browser receives sanitized readiness only.

| Capability | Primary settings | Guide |
| --- | --- | --- |
| Transcription | ASR channel and local runtime or HTTP endpoint | [Web guide](web-guide.md#recording) |
| Notes, revision, Todo | Notes base, key and model | [Text models](text-models.md) |
| Automatic titles | Title base, key and model | [Text models](text-models.md) |
| System speech | TTS protocol, endpoint, key, model and voices | [TTS](tts-models.md) |
| One-shot voice cloning | Local lab URL, HTTPS origin and Qwen3-TTS model | [Voice cloning](voice-cloning.md) |
| Realtime | Legacy audio credentials and valid model entitlement | [Web guide](web-guide.md#realtime) |
| Internal Copilot beta | Off by default; no web entry | [Internal beta boundary](web-guide.md#copilot) |

## Use ChatEnv {#chatenv}

Install ChatVoice before provider discovery. Its canonical storage namespace is `ChatVoice` and its command alias is `chatvoice`.

```bash
chatenv status
chatenv init -t chatvoice -I
chatenv paste --stdin --profile speakr --yes
```

The last command reads `KEY=VALUE` text from standard input. Paste your values, finish input, then activate the named profile:

```bash
chatenv use speakr -t chatvoice -I
chatenv test -t chatvoice -I
```

The probe makes real text/TTS requests and can consume quota. Reload the service to apply startup configuration changes. ChatEnv does not automatically export variables to unrelated processes; runtime path overrides, CLI passwords and read tokens must also be supplied by the caller where required.

## Independent text models {#text}

| Field | Meaning |
| --- | --- |
| `CHATVOICE_MEETING_NOTES_API_BASE` | OpenAI-compatible base; `/chat/completions` is appended |
| `CHATVOICE_MEETING_NOTES_API_KEY` | Sensitive notes credential |
| `CHATVOICE_MEETING_NOTES_MODEL` | Notes model, also used for revisions and Todo |
| `CHATVOICE_MEETING_TITLE_API_BASE` | Independent title base |
| `CHATVOICE_MEETING_TITLE_API_KEY` | Sensitive title credential |
| `CHATVOICE_MEETING_TITLE_MODEL` | Title model identifier |

Setting an independent base or key requires the complete base/key/model triple for that purpose. You may explicitly configure equal values for both purposes, but missing values are never borrowed. Todo needs no additional model setting. The in-meeting Copilot fast answer path also reuses the notes model; missing notes configuration returns HTTP 503 and never borrows voice, title or browser-supplied arbitrary model settings.

```dotenv
CHATVOICE_MEETING_NOTES_API_BASE=https://model.example.com/v1
CHATVOICE_MEETING_NOTES_API_KEY=[REDACTED]
CHATVOICE_MEETING_NOTES_MODEL=notes-model
CHATVOICE_MEETING_TITLE_API_BASE=https://model.example.com/v1
CHATVOICE_MEETING_TITLE_API_KEY=[REDACTED]
CHATVOICE_MEETING_TITLE_MODEL=title-model
```

All example addresses, keys and model names are placeholders.

## Internal Copilot beta {#copilot}

| Field | Default | Meaning |
| --- | --- | --- |
| `CHATVOICE_COPILOT_ENABLED` | `0` | Enables internal beta `/api/copilot/*` in isolated instances only; no app navigation, `/copilot` always 404 |
| `CHATVOICE_COPILOT_AUTO_PREPARE` | `0` | Allows speculative draft preparation; off by default, manual Submit remains available |
| `CHATVOICE_COPILOT_THINKING_MODE` | `provider-default` | Fast-answer thinking policy: `provider-default` adds no vendor field; `ark-disabled` sends Volcengine Ark `thinking.type=disabled` only for the Copilot request; other values fail closed |
| `CHATVOICE_ENV_PROFILE` | Empty | Load a named ChatEnv ChatVoice profile without changing the global active profile; missing names do not fall back to active |
| `CHATVOICE_PUBLIC_ORIGIN` | `http://127.0.0.1:18087` | Trusted fixed public origin used by user management, for example `https://voice.example.invalid`; scheme/host/port only, no credentials/path/query/fragment, never derived from request Host |

Uploads accept TXT, Markdown, basic text PDFs and DOCX; URL fetch is not supported. Files are capped at 2 MiB, with declared and chunked body limits before multipart parsing. Answer/prepare JSON bodies are limited to 1 MiB before parsing. Authentication, CSRF and the preview flag are checked before the material form is parsed.

PDF parsing uses `pypdf>=6.19,<7.0` and validates direct-length streams, escaped names and decode limits before extraction. No-filter, Flate, ASCII85, ASCIIHex and RunLength streams are supported within those limits. Indirect lengths, nested streams, compressed object/xref streams, Form references, custom decode parameters and unsupported image/encryption/LZW filters fail closed. Re-export complex files as basic text PDFs or use TXT/Markdown. Scanned PDFs with no text do not receive OCR.

Copilot explicitly requests `max_tokens=384` and checks SSE line/event/aggregate bytes, event count, output length, a 60-second elapsed deadline and a 15-second socket-read timeout. The token parameter is not a spending guarantee. Disconnect, logout and session invalidation stop processing at cooperative read boundaries, close the response and never produce `done`. Partial output is not completion, and cancellation cannot reverse quota already spent. Owner and cookie/CSRF boundaries remain unchanged.

## ASR {#asr}

| Field | Default | Meaning |
| --- | --- | --- |
| `CHATVOICE_ASR_CHANNEL` | `auto` | Initial server preference: `auto`, `volcengine-plan`, experimental `doubao-web`, `api-server`, `funasr-gpu`, `funasr-cpu` or `stub-local` |
| `CHATVOICE_LOCAL_ASR_DEVICES` | `cpu,gpu` | Local FunASR devices allowed in the web process. Choose `cpu,gpu`, `cpu`, `gpu` or `none`. Disabled devices are unavailable for manual and automatic recognition. External channels have separate settings |
| `CHATVOICE_ASR_PLAN_TRANSPORT` | `volcengine-ws` | Native bidirectional Agent Plan WebSocket transport; only this value is accepted |
| `CHATVOICE_ASR_PLAN_BASE` | Official Agent Plan ASR WS endpoint | Only the official `/api/v3/plan/sauc/bigmodel_async` path is accepted; redirects are disabled |
| `CHATVOICE_ASR_PLAN_API_KEY` | Empty | Dedicated Agent Plan ASR key; no borrowing from TTS, text or HTTP ASR |
| `CHATVOICE_ASR_PLAN_MODEL` | `bigmodel` | Model name in the protocol request |
| `CHATVOICE_ASR_PLAN_RESOURCE_ID` | `volc.seedasr.sauc.duration` | Agent Plan resource ID, separate from model |
| `CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED` | `0` | Set to `1` only after confirming entitlement, ASR package deduction is enabled, permission for this service's user audio, and that paid overage is disabled |
| `CHATVOICE_ASR_API_URL` | Empty | Complete transcription endpoint |
| `CHATVOICE_ASR_API_ENGINE` | Empty | For self-hosted Qwen3-ASR, use `qwen3-asr` with `http://127.0.0.1:<port>/asr`. The check reads only `GET /healthz` on the same port and expects a boolean `ready` field. Leave empty for other HTTP providers |
| `CHATVOICE_ASR_API_KEY` | Empty | Optional sensitive Bearer credential |
| `CHATVOICE_ASR_PREWARM` | `1` | Prewarm the selected local FunASR channel at startup. Use `0` to load on demand. The web app can start even if prewarming fails |
| `CHATVOICE_FUNASR_ALLOW_SUBPROCESS_WORKER` | `0` | Debug compatibility only; short-lived workers reload models per request |

Local FunASR also reads process variables `FUNASR_MODEL` (default `iic/SenseVoiceSmall`) and `FUNASR_GPU_DEVICE` (default `cuda:0`). They are not fields in the current typed ChatEnv schema. CPU uses the CPU; GPU requires compatible PyTorch/CUDA/FunASR dependencies. The stub channel is not real recognition.

Auto tries Volcengine Agent Plan, configured HTTP ASR, enabled FunASR GPU and enabled FunASR CPU in order. Agent Plan needs complete configuration, user-audio permission and no active failure backoff. Auto skips unavailable channels and excludes Doubao web and the test stub. Automatic transcription returns HTTP 503 if no channel is available. A fixed channel reports its own failure.

Public `GET /api/asr/health` reads cached/configuration state only. Signed-in, CSRF-protected `POST /api/asr/health/probe` also requires the permission switch, is rate limited and has an 8-second deadline; it sends synthetic silence. A valid terminal inference response verifies function/entitlement only, while successful real recognition separately verifies speech. Status distinguishes unknown, healthy, unavailable and stale. Confirm provider permission for using a personal Plan in a multi-user service before production use.

## System TTS {#tts}

Set `CHATVOICE_TURN_CHAT_ENABLED=1` to enable turn-based conversation. It is off by default and requires sign-in and the `crs-responses` notes provider. Configure automatic recognition with local Qwen3-ASR or FunASR and disable external recognition. Turn-based chat refuses other recognition channels. The configured CRS model handles one answer at a time per account, with up to ten requests per minute.

Optionally set `CHATVOICE_KOKORO_PYTHON` to the absolute path of a dedicated `venv/bin/python`. The web studio and `POST /api/tts` requests without a channel then default to local `tts-kokoro`. If it fails, the text stays local. Explicit channel choices remain in effect. Leave the field empty to keep existing defaults. This setting does not change model selection for `/v1/audio/speech`.

Install `kokoro-onnx`, `onnxruntime`, Chinese-capable `misaki` and MP3-capable `soundfile` in that environment. Place `kokoro-v1.1-zh.onnx`, `voices-v1.1-zh.bin` and `config.json` in `models/kokoro-1.1-zh/` alongside the `venv/` directory. The service never downloads weights. Six Chinese presets support WAV and MP3, up to 80 characters per request. Each web process admits one child at a time with two CPU inference threads and a 50-second deadline. Text and audio travel over pipes. The child exits after generation. Saving audio to the library remains opt-in.

| Field | Meaning |
| --- | --- |
| `CHATVOICE_TTS_API_TYPE` | `openai`, `volcengine` or `qwen` |
| `CHATVOICE_TTS_API_BASE` | HTTP base; exact `ws/wss` endpoint for Qwen |
| `CHATVOICE_TTS_API_KEY` | Sensitive independent TTS credential |
| `CHATVOICE_TTS_MODEL` | Model identifier |
| `CHATVOICE_TTS_RESOURCE_ID` | Volcengine resource ID, separate from model |
| `CHATVOICE_TTS_VOICES` | JSON list of `id` and `label` entries. The web app merges compatible library voices for the channel and model, then uses the available library default or the first configured entry |

Any nonempty independent field enables completeness checks. The resource ID is not required for `openai` or `qwen`; other required fields cannot be omitted. The Qwen path retains its `sk-sp` guard, which is not applied to other protocols. See [TTS examples and endpoint paths](tts-models.md).

## Music generation {#music}

Music generation is decoupled from speech synthesis, preserves stereo 44.1 kHz output (MP3 / WAV / FLAC), and uses async jobs plus a dedicated music library. It supports self-hosted open-source ACE-Step 1.5 and explicit opt-in official cloud APIs (Google Gemini Lyria and MiniMax Music), and never silently falls back from a stopped local GPU server to a billed cloud API.

| Field | Default | Meaning |
| --- | --- | --- |
| `CHATVOICE_MUSIC_ACESTEP_URL` | Empty | Loopback HTTP origin for self-hosted ACE-Step 1.5 API server (e.g. `http://127.0.0.1:18193`) |
| `CHATVOICE_MUSIC_ACESTEP_API_KEY` | Empty | Sensitive optional Bearer credential for the loopback ACE-Step server |
| `CHATVOICE_MUSIC_ACESTEP_MODEL` | `acestep-v15-turbo` | Default self-hosted ACE-Step DiT model identifier |
| `CHATVOICE_MUSIC_GEMINI_BASE` | `https://generativelanguage.googleapis.com` | HTTPS origin for Google Gemini Interactions API (`v1beta`) used by Lyria models |
| `CHATVOICE_MUSIC_GEMINI_API_KEY` | Empty | Sensitive dedicated paid-tier API key for Google Lyria (`lyria-4`, `lyria-3.5`, `lyria-3-clip-preview`) |
| `CHATVOICE_MUSIC_GEMINI_ALLOWED` | `0` | Set to `1` only after confirming paid-tier billing authorization for Lyria |
| `CHATVOICE_MUSIC_MINIMAX_BASE` | `https://api.minimaxi.com` | HTTPS origin for official MiniMax Music API |
| `CHATVOICE_MUSIC_MINIMAX_API_KEY` | Empty | Sensitive dedicated API key for MiniMax Music |
| `CHATVOICE_MUSIC_MINIMAX_MODEL` | `music-2.5+` | MiniMax Music model identifier (e.g. `music-2.5+` or `minimax-music-v3.0`) |
| `CHATVOICE_MUSIC_MINIMAX_ALLOWED` | `0` | Set to `1` only after confirming paid authorization for MiniMax Music |
| `CHATVOICE_MUSIC_CONCURRENCY` | `1` | Active music generation jobs per account, 1–8 |
| `CHATVOICE_MUSIC_PER_HOUR` | `20` | Music generation jobs an account may submit per hour, 1–240 |

## Voice cloning and runtime {#runtime}

| Field | Default | Meaning |
| --- | --- | --- |
| `CHATVOICE_VOICECLONE_URL` | Empty | Optional legacy endpoint for administrators to inspect and remove old IndexTTS jobs |
| `CHATVOICE_TEOREAD_OWNER_ID` | Empty | Account ID permitted to use the private TeoRead voice. A display name will not work. |
| `CHATVOICE_TEOREAD_SOCKET` | Empty | Absolute path to the private Unix socket. Requires the owner ID. See [Teochew synthesis](resources.md). |
| `CHATVOICE_CLONE_LAB_URL` | Empty | Shared lab for one-shot Qwen3-TTS and the administrator workbench. Use loopback HTTP with a port such as `http://127.0.0.1:18189`. Leaving it empty disables both. |
| `CHATVOICE_CLONE_LAB_ORIGIN` | Same as `CHATVOICE_PUBLIC_ORIGIN` | The site origin registered in the lab (it accepts exact https origins only) |
| `CHATVOICE_VOICECLONE_TIMEOUT_SECONDS` | `180` | Legacy job status and cleanup timeout in seconds |
| `CHATVOICE_SPEECH_CONCURRENCY` | `1` | Syntheses one account may run at the same time, 1–16 |
| `CHATVOICE_SPEECH_PER_MINUTE` | `6` | Syntheses one account may start per minute, 1–600 |
| `CHATVOICE_SPEECH_ACCOUNT_LIMITS` | Empty | JSON object that raises the speech limits for named accounts, such as `{"alice": {"concurrency": 4, "per_minute": 30}}`; a missing key keeps the setting above. An invalid value stops the service from starting |
| `CHATVOICE_HOME` | `$CHATARCH_HOME/chatvoice` or `~/.chatarch/chatvoice` | Runtime root; provide a process override consistently for CLI and service launcher |
| `CHATVOICE_SQLITE_PATH` | `data/meetings.sqlite3` under runtime root | Explicit database path supplied through the process environment |
| `CHATVOICE_REALTIME_MODELS` | Empty | Comma-separated allowlist, subject to backend support and entitlement |

`CHATARCH_HOME` is the shared ChatEnv home setting. See [runtime layout](runtime-layout.md) for path precedence and backup.

## Legacy deployment compatibility {#legacy}

These fields remain supported. Prefer independent text/TTS configuration for new deployments; Todo does not require legacy selectors.

| Field | Compatibility purpose |
| --- | --- |
| `CHATVOICE_OPENAI_API_BASE` | Legacy audio account HTTP base; defaults to the Token Plan compatible-mode endpoint |
| `CHATVOICE_OPENAI_API_KEY` | Sensitive legacy system-TTS/realtime credential; requires `sk-sp` |
| `CHATVOICE_OPENAI_API_MODEL` | Legacy text default when independent settings are absent; `qwen3.7-plus` |
| `CHATVOICE_MEETING_NOTES_PROVIDER` | Legacy notes selector; defaults to `token-plan-chat-completions` |
| `CHATVOICE_MEETING_TITLE_PROVIDER` | Title selector, defaults to `token-plan-chat-completions` |
| `CHATVOICE_MEETING_NOTES_CRS_PROFILE` | ChatEnv OpenAI profile for purposes explicitly configured to use CRS |
| `CHATVOICE_MEETING_NOTES_CRS_API_BASE` | Legacy explicit base override |
| `CHATVOICE_MEETING_NOTES_CRS_API_KEY` | Sensitive legacy key override |
| `CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS` | Leave empty for system proxy routing. If a path MTU issue stalls large requests and direct access is allowed, set 536–1460 bytes. This enables direct HTTPS on port 443 only for trusted CRS hosts, with hostname and certificate verification |

Deployments with an existing CRS can set each `PROVIDER` independently to `crs-responses` or `crs-chat-completions`. Both use the same trusted HTTPS endpoint and CRS credential. Use each purpose's `MODEL` to select its model. Notes, revisions and Todo use the notes selector. Opt in separately for titles.

Independent text configuration takes precedence and fails if partial; it does not borrow these fields. Plan quota, API protocol and entitlement are separate concerns. Do not switch to usage-billed endpoints as an implicit exhaustion fallback.
