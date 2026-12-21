# Voice Cloning

Any invited user can sign in and generate a WAV in **Speech synthesis**. One-shot cloning sends the authorized reference and transcript to self-hosted Qwen3-TTS for that request only. To reuse a voice, register it in **My Voices**. The web app and [Speech API](speech-api.md) share its stable ID. The **Voice cloning** workbench and its private samples remain restricted to administrators.

## Generate speech

1. Open **Speech synthesis → Audio channel** and select **一次性声音克隆 · Qwen3-TTS**.
2. Upload or record 3–30 seconds of clear speech, ideally 10–20 seconds. Use your own voice or obtain explicit permission. The browser accepts files up to 8 MiB and converts them to mono PCM16 WAV before uploading.
3. Enter the words spoken in the reference in **参考音逐字稿** (up to 500 characters). Enter the new speech in the shared text box (up to 800 characters in the browser). Changing the reference clears its transcript and consent.
4. To keep the output on your account, check **Save this result to My works**. By default, the server returns audio without adding it to the library.
5. Confirm permission and press **用克隆声音生成**. Wait for synthesis to finish, then listen or download. Cold starts can take longer. If you requested saving and the response was lost, refresh **My works** before trying again.

[My works](audio-library.md) keeps the generated file and metadata for 30 days. Saving a result does not enroll a voice. You manage any copies you download.

## Connect the service

Run the independent clone lab on the same host as ChatVoice. Supply a loopback HTTP origin with an explicit port. The HTTPS origin must match the one registered in the lab and defaults to `CHATVOICE_PUBLIC_ORIGIN`.

```dotenv
CHATVOICE_CLONE_LAB_URL=http://127.0.0.1:18189
CHATVOICE_CLONE_LAB_ORIGIN=https://speakr.example.com
```

The lab's `/api/catalog` must show an active managed connection for `qwen3-tts-self` with model `Qwen3-TTS-12Hz-1.7B-Base`. ChatVoice receives audio synchronously from `/api/action`. If the model is unavailable, generation fails without switching to a paid cloud provider. Keep the lab on loopback. ChatVoice proxies the administrator workbench under `/clone`.

## Browser session API

`POST /api/voice-clone/speech` requires a login cookie, the current session's `X-CSRF-Token` and `multipart/form-data`. Send each field at most once.

| Field | Requirement |
| --- | --- |
| `reference_audio` | Non-silent PCM16 WAV, 3–30 seconds, mono or stereo, 16–48 kHz, at most 4 MiB |
| `prompt_text` | Exact reference transcript, 1–500 characters |
| `text` | New speech, 1–1000 characters at the API |
| `language` | Optional. Use `ja` for Japanese or `auto` for language detection. Omit for the backend default. See [Speech API](speech-api.md) for all codes |
| `consent` | Explicit `true` required |
| `save` | Optional `true` or `false`, defaults to `false` |

Success returns `audio/wav` directly with `Cache-Control: no-store`. A saved result also carries `X-Audio-Id`. This endpoint and the speech API share a limit of six synthesis requests per account per minute. Only one synthesis or enrollment may be in progress per account. Limits apply per worker.

On `GET /api/voice-clone/status`, `configured=true`, `ok=true` and `status=configured` indicate configuration. Read `channels[0].health.state` for recent call results. To validate a deployment, synthesize with an authorized sample, decode the WAV and listen for the intended words and voice. See [clone troubleshooting](troubleshooting.md#voiceclone).

## Legacy IndexTTS jobs

The retired `POST /api/voice-clone/jobs` endpoint returns 410 after login and CSRF checks. The old audio endpoint returns 410 to signed-in users. When `CHATVOICE_VOICECLONE_URL` is configured, administrators can inspect known jobs with `GET /api/voice-clone/jobs/{id}` and remove them with a CSRF-protected `DELETE`. New requests create no such jobs. Check the old service's retention policy for temporary files whose IDs are unknown.
