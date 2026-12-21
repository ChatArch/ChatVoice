# Capability Map

This map explains what ChatVoice owns. Invocation details live in the [CLI tree](cli-tree.md), [HTTP API](api-access.md) and [Python interface tree](interface-tree.md).

| Capability | Entry | Dependency/boundary |
| --- | --- | --- |
| Recording and transcription | Web, ASR HTTP/WebSocket | Microphone permission and configured ASR; stub is only a fixture |
| Continue recording and retain audio | Web and meeting audio APIs | Guests and signed-in users can extend the transcript and duration. The first recording locks the retention setting. Each retained segment has its own audio file |
| Existing audio import | Web and meeting-import APIs | Login required, always retained and replayable; configured ASR, 128 MiB, cancellation/rollback |
| Summaries and refinement | Web, notes API | Independent text model; transcript is retained |
| Markdown Todo | Web, Todo API, Python callback module | Explicit conversion/edit/refinement/undo/export; no task execution |
| Meeting and conversation storage | Web and account APIs | Account SQLite or guest IndexedDB |
| Invited-account management | `/user-management`, original account cookie | Reuses original `accounts` / `auth_sessions`, no self-registration |
| Read-only data integration | Token, CLI, Python | Scopes and ownership |
| System speech synthesis | Voice studio, TTS API | Independent TTS settings and dynamic voices |
| [One-shot cloning](voice-cloning.md) | Voice studio, `/api/voice-clone/speech` | Sign in, confirm permission and send a reference with its transcript to Qwen3-TTS |
| Clone workbench | `/clone/` | Owner/admin session and a configured loopback lab |
| [Registered voices and speech](speech-api.md) | `/v1/voices`, `/v1/audio/speech` | Scoped token, private named references, stable IDs |
| [Saved clips](audio-library.md) | My works, `/v1/audio` | Opt in per request. Clips expire after 30 days |
| Realtime voice conversation | Web and WebSocket | Realtime entitlement is separate from TTS entitlement |
| Diagnostics, backup and [migration](migration.md) | CLI, Python | Account database snapshots and portable text archives. Back up media separately |

## Interpret evidence correctly

| Evidence | Establishes | Does not establish |
| --- | --- | --- |
| Registered `--tree` command | An implemented invocation surface | External-service configuration |
| Offline regression | Tested business contracts | Microphone/network/model quota |
| Healthy status endpoint | Readable state at that time | Correct generated audio |
| Real generation/save/readback | The exercised path's result | Every provider and scenario |

## Outside current scope

- Todo execution, mind maps or cross-system task orchestration.
- A general recording-file library, raw realtime-conversation archives, or automatic retention of all generated speech.
- Postgres/MySQL switching or distributed storage.
- Automatic deployment/migration of every model backend or proxy management.

[Quick start](quickstart.md) · [Web guide](web-guide.md) · [Configuration](configuration.md)
