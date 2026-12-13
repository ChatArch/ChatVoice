# Saved speech

By default, the client receives the generated audio without creating a library entry. Opt in when generating speech to play or download it later under the same account. Each clip expires after **30 days**. Each account can store **50 clips and 128 MiB total**, with a maximum of 16 MiB per clip. Download any clips you need to keep before they expire.

## Save and manage clips in the browser

Sign in and open speech synthesis. Choose a system voice or a [one-shot clone](voice-cloning.md), select the option to save to **我的作品** (My works), and generate speech. Expand **我的作品** to play, download or delete your clips. This includes clips saved through the API under the same account. Saving a one-shot clone's output does not register a new voice.

To save with a browser session, send the JSON boolean `"save": true` to `POST /api/tts` or the form field `save=true` to `POST /api/voice-clone/speech`. Both require the session's `X-CSRF-Token`.

## Permissions and endpoints

Create an API token in Settings with only the permissions you need. Existing tokens keep their original permissions. The voice registry scopes `voices:read` and `voices:write` grant no access to saved audio. Send `Authorization: Bearer <token>` with machine requests.

| Action | Endpoint | Required scopes |
| --- | --- | --- |
| Generate once | `POST /v1/audio/speech`, omit `save` or set it to `false` | `speech:generate` |
| Generate and save | `POST /v1/audio/speech` with `"save": true` | `speech:generate` and `audio:write` |
| List your clips | `GET /v1/audio` | `audio:read` |
| Play or download | `GET /v1/audio/{id}` | `audio:read` |
| Delete | `DELETE /v1/audio/{id}` | `audio:write` |

Add the boolean field `save` to a [speech request](speech-api.md). Use a voice ID available to your account.

```json
{
  "input": "Save this narration for the next edit.",
  "voice": "YOUR_VOICE_ID",
  "response_format": "mp3",
  "save": true
}
```

The response contains WAV or MP3 bytes, with the saved clip ID in the `X-Audio-Id` header. The list returns `{"object":"list","data":[...]}`, newest first. Each item includes `id`, `voice`, `model`, `provider`, `media_type`, `bytes`, `created_at` and `expires_at`. Times are in UTC. Deletion returns `{"id":"…","deleted":true}`.

Invalid credentials return 401. Missing scopes return 403. Another account’s clip, a deleted clip and an expired clip all return 404. Quota errors return 409. The service checks capacity before synthesis and verifies the actual size again before saving. A provider may have completed generation even when saving fails, so avoid automatic retries. If a request times out, check the list before generating another copy.

Browser sessions use `GET /api/audio-library`, `GET /api/audio-library/{id}` and `DELETE /api/audio-library/{id}`. Deletion also requires the current session’s `X-CSRF-Token`. Session cookies grant no access to `/v1`.

## Retention and deletion

- [Meeting recordings](recording-storage.md) follow the meeting’s settings. [Registered voices](speech-api.md) retain authorized references and their transcripts. The library stores only opted-in output and the metadata listed above. It excludes full input text and reference samples.
- A saved clip and its voice can be deleted independently. Revoking a token removes access through that token. The account can still manage clips using other valid credentials. Before closing an account, delete unwanted profiles and clips. Remaining clips expire on their original schedule. Deletion and expiry cannot recall downloads or backups.
- Library data lives in `speech/generated/audio.sqlite3` under the runtime root, separate from the meeting database. Expired clips become inaccessible immediately. Cleanup runs at startup and hourly while the service runs. If the service is offline, cleanup resumes at the next startup. SQLite may reuse freed space without shrinking the file.
- The `chatvoice.audio_library` logger emits INFO audit events containing the action, hashed account and object identifiers, or a cleanup count. They omit input, audio, transcripts and tokens.
