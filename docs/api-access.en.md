# HTTP API

Web sessions, stored records and model processing have distinct boundaries. All paths below are relative to your service origin.

| Group | Authorization | Purpose |
| --- | --- | --- |
| Sessions | Account login and cookies; CSRF for writes | Invited-account sessions |
| Meeting/conversation storage | Cookie, owner checks and `X-CSRF-Token` for writes | Your saved records |
| Data export | Bearer token with matching scope | Programmatic read-only export |
| Speech, registered voices and clips | Bearer token, matching scopes and owner checks | Synthesize by voice ID, register voices and manage clips |
| Text, ASR and system TTS | Guests may process content. Saving speech requires login and CSRF | Model credentials remain server-side |
| One-shot voice cloning | Session cookie and CSRF | Generate WAV from an authorized sample and transcript |
| Saved clips in the browser | Session cookie, owner checks and CSRF for writes | List, play, download and delete your clips |
| Copilot | Account cookies and owner checks; CSRF for writes | Account materials and fast answers |

!!! warning "Protect public processing endpoints"
    Model-processing routes are not Bearer data-export routes. Operators must control abuse and upstream quota. Hiding credentials from the browser does not make unrestricted model access safe.

## Shared login component {#login-ui}

ChatVoice directly uses `ChatLogin>=0.2.0,<0.3.0` and its built-in `ChatVoiceAuth` backend, preserving existing account/session schema, password material and cookies. The host retains only connection callbacks, HTTP mapping and business policy.

`/login` renders shared LoginUI forms, CSS and scripts with host branding. Supply another theme or trusted template from the Python entrypoint without editing site-packages:

```python
from chatlogin.ui import LoginUI
from chatvoice.web import create_app

app = create_app(login_ui=LoginUI(
    title="My voice workspace", palette="forest", layout="split",
    appearance="system", guest_url="/?mode=guest",
))
```

Drafts are saved and the IndexedDB transaction must complete before leaving for login. Abort/save failure or an active recording/realtime conversation prevents navigation. Guest records are not uploaded automatically; passwords, sessions and CSRF are not written to browser persistent storage.

## Health, sessions and records {#records}

| Method and path | Purpose |
| --- | --- |
| `GET /api/heartbeat` | Version, database state and ASR prewarm/heartbeat |
| `GET /api/status` | Sanitized configuration and model/backend status |
| `GET /login` | Customizable shared ChatLogin page |
| `GET /user-management/users` | User-management page; visible to OWNER/ADMIN |
| `GET /user-management/profile` | Current-account profile page |
| `POST /api/auth/login` | `account` or `username`, `password`, optional safe local `next`; returns user/CSRF/redirect data and sets a session cookie |
| `GET /api/auth/session` | Current session state |
| `POST /api/auth/logout` | End a session; CSRF required |
| `POST /api/auth/register` | Disabled self-registration; HTTP 403 |
| `GET /api/meetings` | Current owner's meeting metadata |
| `GET/PUT/DELETE /api/meetings/{id}` | Meeting detail, save or delete |
| `GET /api/conversations` | Current owner's conversation metadata |
| `GET/PUT/DELETE /api/conversations/{id}` | Conversation detail, save or delete |

Meeting writes contain title, timestamps, duration, tags, transcript segments, summary/refinement conversation and `todo_markdown` / `todo_chat_messages`. Detail responses include content; lists stay lightweight. Older clients omitting Todo fields preserve existing values; explicit empty text/lists clear them.

`/user-management/*` is a same-origin page/API group and reuses the original `meeting_session` cookie. Role, status, deletion, password change, and owner transfer invalidate affected sessions; business meetings, audio, and tokens still follow ChatVoice ownership and scope authorization.

## Meeting-audio retention and import {#meeting-audio}

These endpoints require account cookies and ownership, with CSRF for writes. Read-only data tokens do not automatically grant audio-file access.

| Method and path | Input and result |
| --- | --- |
| `POST /api/meetings/{id}/capture/start` | JSON `meeting_mode`, `capture_token`; atomically lock a blank meeting and own its capture |
| `POST /api/meetings/{id}/capture/resume` | Continue with the same `meeting_mode`, a fresh `capture_token`, `expected_generation` and `expected_updated_at`. Taking over an unfinished capture also requires `recover: true`. |
| `POST /api/meetings/{id}/capture/finish` | JSON `capture_token`; mark the matching started capture finished, idempotently |
| `POST /api/meetings/{id}/audio` | Multipart `file`, `upload_token`, `capture_token`, `generation`; normal recording-route tail, up to 128 MiB |
| `GET /api/meetings/{id}/audio/{audio_id}` | Private playback with controlled audio MIME and no caching |
| `GET /api/meetings/{id}/audio/{audio_id}/download` | Attachment download of the same private file |
| `DELETE /api/meetings/{id}/audio` | Delete all associated audio and increment recording generation |
| `POST /api/meetings/{id}/import` | Multipart `file`, `import_token`, optional `channel`, `correct`; always retains source, up to 128 MiB |
| `DELETE /api/meeting-imports/{import_token}` | Cancel an owned import, also removing a just-committed meeting in a completion race |

Meeting writes return `meeting_mode`, `mode_locked` and `capture_state` (`mode_locked` is false for a blank meeting and true once capture starts or content exists); legacy `audio_retention` still maps to the two modes, and omitted mode fields preserve the current choice. Explicit reverse mutation after lock returns 409. Details also include `audio_assets` and read-only `audio_generation`. Recognition-only has no audio asset/replay. Recording uploads validate both capture ownership and generation; stale uploads after clear return 409.

Import requires an account, never overwrites a meeting, and returns a locked, finished recording + recognition meeting with replayable source. Even legacy `retain_audio=false` cannot downgrade it. Repeating a completed token returns the existing result; cancelled/failed tokens cannot silently recognize again. Empty files return 400, size limits 413, invalid container/MIME 415, conflicts/cancellation 409, invalid model output 502, storage failure 503, and ASR timeout 504. Failures create no half-finished meeting.

### Continue a meeting

1. Open a finished or imported meeting. Copy its `audio_generation` and `updated_at` into `expected_generation` and `expected_updated_at`. Send these values and a fresh `capture_token` to `/capture/resume`. A paused recorder can resume its current segment without a new request.
2. For a meeting still marked `started`, check whether another page is recording. Send `recover: true` only after the user confirms a takeover. Audio that never reached the server cannot be recovered by this endpoint.
3. The response contains the full `meeting` and `duplicate`. A fresh segment increments `audio_generation` and preserves the prior record and media. If the acknowledgement was lost, retry the identical request before finishing this segment. The server returns `duplicate: true` and keeps the same generation.
4. Use the latest returned version for each save. Include `If-Match: *` and both expected values in updates to existing meetings. Include the active `capture_token` during recording. Submit the cumulative duration and transcript and retain manual edits. For retained recordings, upload this segment with the new `generation` before calling `/capture/finish`. Each segment accepts one audio file. Retry with the same `upload_token`.
5. To clear all audio, supply both expected values as DELETE query parameters. Missing or stale generations after continuation or clearing, stale capture tokens and late import cancellations return 409. Reload the meeting after a conflict. A conditional PUT to a deleted record returns 412.

## Text processing {#text}

| Method and path | Input | Output |
| --- | --- | --- |
| `POST /api/meeting-title` | `transcript`, optional `model` | `title`, `model` |
| `POST /api/meeting-notes/polish` | `transcript`, optional `instruction`/`model` | `content`, `model` |
| `POST /api/meeting-notes/revise/stream` | `transcript`, `current_summary`, `instruction`, optional `messages`/`model` | SSE `meta`, `delta`, `done` or `error` |

Revision deltas use canvas/reply separator markers. Require explicit `done`; socket EOF is not completion. Keep the prior document when the stream fails.

## Internal Copilot beta {#copilot}

The web entry is retired and `GET /copilot` always returns 404. The following retained internal beta APIs may be tested with explicit `CHATVOICE_COPILOT_ENABLED=1` in an isolated experimental instance; this does not restore public app navigation:

| Method and path | Purpose |
| --- | --- |
| `GET /copilot` | Retired web entry; always returns 404 |
| `GET /api/copilot/status` | Enabled state, material limits and preparation policy |
| `GET /api/copilot/materials` | Current owner's materials |
| `POST /api/copilot/materials` | Multipart `file`; TXT/MD/PDF/DOCX, CSRF required |
| `DELETE /api/copilot/materials/{id}` | Delete your material, CSRF required |
| `POST /api/copilot/answer/stream` | SSE fast answer, CSRF required |
| `POST /api/copilot/prepare` | Optional speculative preparation; returns 409 when disabled |

Material files are capped at 2 MiB, with declared and actual body limits before multipart parsing. Answer/prepare JSON bodies are capped at 1 MiB before parsing. PDFs accept basic text and bounded direct-length streams; escaped names participate in validation. Complex object/xref/Form layouts, nested streams, custom decode parameters, indirect lengths and unsupported filters are rejected before extraction. Re-export complex files as basic text PDFs or use TXT/Markdown; scanned files do not receive OCR.

Answer stream events are `meta`, `delta`, `done` or `error`. `meta.evidence` contains retrieved snippets, not verified external citations; clients must wait for `done.completion_marker == "copilot.answer.done"`. Copilot explicitly requests `max_tokens=384`, and separately checks SSE line/event/aggregate bytes, event count, output length, a 60-second elapsed deadline and a 15-second socket-read timeout. Disconnect, logout, invalid sessions, limit errors and truncation produce no `done`; partial output is not completion. Requests bind `request_id`, `transcript_revision` and `material_revision`; clients discard late or stale results.

## Markdown Todo {#todo}

Generation processes the supplied summary and does not create a meeting record:

```http
POST /api/meeting-notes/todo
Content-Type: application/json
```

```json
{"summary":"Collect the key findings, draft the article, then check citations."}
```

The response contains the full Markdown `content` and `model`. A source without actionable work returns an explicit no-actions result instead of fabricated tasks.

Conversation refinement:

```http
POST /api/meeting-notes/todo/revise
Content-Type: application/json
```

```json
{
  "summary": "Organize the research and write an article.",
  "current_todo": "# Todo\n- [x] Confirm topic\n- [ ] Write a draft",
  "instruction": "Split drafting into two steps and preserve completion states.",
  "messages": []
}
```

The response contains complete `content`, short `reply`, and `model`. Summary/current text are each limited to 20000 characters; the instruction to 2000; history to 12 messages, each with `role: user|assistant` and `text`. Save the resulting Markdown through the normal meeting-write endpoint.

## Audio processing {#audio}

| Method and path | Purpose |
| --- | --- |
| `GET /api/audio/channels` | Synthesis-page catalog: `default_channel` and `channels`; each entry includes `id`, capability, API/local kind, provider/model, `voices`, `default_voice`, `selectable`, unavailable `reason` and health; does not probe upstream synthesis |
| `GET /api/channels` | Lists models, routing and cached health states without running checks. States include `available`, `connected`, `idle`, `failed`, `unverified`, `unconfigured` and `unintegrated` |
| `POST /api/channels/{channel_id}/probe` | Requires a signed-in browser session and `X-CSRF-Token`. Only configured channels can be checked. Workbench checks require admin access. If `probe_requires_confirmation` is true, confirm potential charges and add `?confirm=true`. Send no body. Returns `id` and `health`. Limited to one check per account per channel per minute (429 on excess) |
| `GET /api/voice-library` | Voice library: engines, voices, play/download URLs for each voice's 3 clips, original files, duration and sample rate, which voices can be synthesized, default voice, whole-release zip (`bundle_url`); `available: false` before import |
| `GET /api/clone-lab/status` | Whether the Voice cloning area is open to this visitor: `configured`, `allowed`, `reason` (`login` / `role` / empty) |
| `GET/HEAD/POST /clone/{path}` | Voice cloning area (forwarded to the clone lab on loopback); administrators only, writes need `X-CSRF-Token`; session cookies are not forwarded |
| `GET /api/voice-library/audio/{path}` | Read-only listening clips (only files listed in the manifest), Range supported; `?download=1` downloads as an attachment |
| `GET /api/asr/channels` | Available recognition channels |
| `POST /api/asr` | Multipart `file`, optional `channel`/`correct`; returns `raw_text`, `corrected_text`, `channel`, `meta` |
| `POST /api/asr/segment` | Guests and signed-in users can submit short HTTPS segments. Returns `text`, the actual `channel` and `fallback_reason` |
| `WS /ws/asr/stream` | Bounded PCM16 protocol used by the browser, not a generic cloud-ASR protocol |
| `POST /api/tts` | JSON `text` and optional `channel`, `voice`, `format` (`mp3` or `wav`) and boolean `save` |
| `GET /api/voice-clone/status` | Configuration and health for `voice-clone-qwen3`. Check channel health separately from `configured` or `ok` |
| `POST /api/voice-clone/speech` | One-shot Qwen3-TTS synthesis from multipart data. Returns WAV directly |
| `GET /api/audio-library` | Your saved clips in reverse chronological order |
| `GET /api/audio-library/{id}` | Play or download WAV or MP3 bytes |
| `DELETE /api/audio-library/{id}` | Delete a clip using `X-CSRF-Token` |
| `GET /api/realtime/models` | Model selection list, not entitlement proof |
| `WS /ws/realtime?model={id}` | Current Qwen realtime proxy |

**Short microphone segments over HTTPS**. Read `stream_policy.http_segments` and `segment_channel` in `GET /api/asr/channels` to check support for the automatic recording route. Send one nonempty segment at a time to `POST /api/asr/segment?channel=auto`. Use `Content-Type: application/octet-stream` with raw 16 kHz mono signed little-endian PCM16 bytes. Omit the WAV header. Each segment may contain up to 8 seconds (256,000 bytes). This endpoint neither stores recordings nor creates meetings.

`auto` uses only the configured self-hosted Qwen3-ASR loopback service and enabled FunASR devices. Set `channel` to `api-server` (that loopback service only), `funasr-gpu` or `funasr-cpu` to pin a recognizer without fallback. The response may contain an empty `text` string. `fallback_reason` is `null` when the selected recognizer succeeds directly. Submit segments in order. Each web process runs up to four concurrent segment inferences. Invalid requests return 400, 413 or 415. An upload timeout returns 408, a busy or unavailable service returns 503, and an inference timeout returns 504.

Read channel IDs and their voices from `GET /api/audio/channels`. With an explicit `channel`, an unknown channel, a non-TTS channel or a `voice` outside that channel returns 400. An unconfigured or unintegrated channel returns 503; there is no silent fallback. Omitting `channel` retains the existing active server TTS configuration and default-voice behavior.

TTS responses include `X-TTS-Channel`, `X-TTS-Provider`, `X-TTS-Model` and `X-TTS-Voice`. Check the channel/voice identity and actual audio, not HTTP 200 alone.

[One-shot cloning](voice-cloning.md) requires login and `X-CSRF-Token`. Send `multipart/form-data` without duplicate fields.

| Field | Value |
| --- | --- |
| `reference_audio` | Authorized PCM16 WAV, 3–30 seconds, mono or stereo, 16–48 kHz, up to 4 MiB |
| `prompt_text` | Exact reference transcript, 1–500 characters |
| `text` | New text to speak, 1–1000 characters |
| `consent` | `true` after obtaining the speaker’s permission |
| `save` | Optional `true` or `false`. Defaults to `false` |

Both speech routes return the audio without creating a clip by default. Saving requires login and `X-CSRF-Token`, and adds the `X-Audio-Id` response header. Saved clips expire after 30 days. See [saved speech](audio-library.md) for quotas and deletion rules.

Authenticated legacy requests to `POST /api/voice-clone/jobs` (with CSRF) or `GET /api/voice-clone/jobs/{id}/audio` return 410. Only administrators can inspect or delete remaining jobs with `GET/DELETE /api/voice-clone/jobs/{id}`. Deletion requires CSRF.

## Music generation {#music}

Music generation provides both web-session routes (`/api/music/*`, CSRF required for writes) and Bearer token routes (`/v1/music/*`, scoped by `music:read`, `music:generate`, and `music:write`), supporting self-hosted ACE-Step 1.5 and explicit opt-in official cloud APIs (Google Gemini Lyria and MiniMax Music):

| Method and path | Purpose |
| --- | --- |
| `GET /v1/music/models` · `GET /api/music/models` | List music models, self-hosted readiness, billing flags and account quota |
| `POST /v1/music/generations` · `POST /api/music/generations` | Submit an async music job (`mode`: `bgm`/`song`, `prompt`, `lyrics`, `model`, `duration_seconds`, `bpm`, `format`); returns `202` |
| `GET /v1/music/generations/{job_id}` · `GET /api/music/generations/{job_id}` | Poll async job status and completed `track_id` |
| `GET /v1/music/tracks` · `GET /api/music/tracks` | List saved stereo tracks owned by the caller |
| `GET /v1/music/tracks/{track_id}/audio` · `GET /api/music/tracks/{track_id}/audio` | Stream with HTTP `Range 206` support; `?download=1` downloads as an attachment |
| `DELETE /v1/music/tracks/{track_id}` · `DELETE /api/music/tracks/{track_id}` | Delete an owned music track and reclaim quota |

## Tokens and exports {#tokens}

See the [speech API](speech-api.md) for `GET /v1/voices` (`voices:read`), `POST /v1/voices` and `DELETE /v1/voices/{id}` (`voices:write`) and `POST /v1/audio/speech` (`speech:generate`). `GET /v1/audio` and `GET /v1/audio/{id}` require `audio:read`. Saving during synthesis or calling `DELETE /v1/audio/{id}` requires `audio:write`. Existing tokens keep their original scopes.

Create/revoke tokens in web settings, or use the CLI:

```bash
chatvoice tokens create --url https://speakr.example.com --account member@example.com --password-env CHATVOICE_ACCOUNT_LOGIN --name export --expires-days 30 --scope read:meetings --json
chatvoice data meetings --url https://speakr.example.com --token-env CHATVOICE_DATA_READ --json
chatvoice data meeting MEETING_ID --url https://speakr.example.com --token-env CHATVOICE_DATA_READ --json
```

Supply the one-time token securely through `CHATVOICE_DATA_READ`, never public logs. `read:meetings` grants `/api/data/meetings[/{id}]`; `read:conversations` grants `/api/data/conversations[/{id}]`. Tokens cannot cross owners or expand their scope.

| Status | Typical meaning |
| --- | --- |
| 401 | Missing/expired session or token |
| 403 | CSRF, scope, permission or disabled operation |
| 404 | Missing record or another owner's record |
| 422 | Invalid input shape or length |
| 503 | Missing/incomplete required configuration |
| 502 | Upstream failure or invalid/incomplete model output |

[Python client](interface-tree.md) · [Troubleshooting](troubleshooting.md)
