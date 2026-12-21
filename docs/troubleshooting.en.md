# Troubleshooting

Separate user entry, business processing and external models before restarting components.

| Symptom | Inspect first | Reference |
| --- | --- | --- |
| Page/microphone unavailable | Actual URL, HTTPS, browser permission | [Web guide](web-guide.md) |
| Cannot continue an interrupted recording | Check that saving has finished and select **Continue recording** in the original meeting. If another window changed the meeting, copy any unsaved text before reopening it. | [Continue recording](web-guide.md#resume) |
| Summary/Todo failure | Purpose-specific settings, 502/503, quota | [Text models](text-models.md) |
| TTS catalog/generation failure | Independent TTS settings and audio format | [Speech backends](tts-models.md) |
| Cloning failed | Reference audio, lab configuration and model status | [Clone diagnosis](#voiceclone) |
| Missing record after refresh | Account/guest mode, origin and save state | [Retention](recording-storage.md) |
| Read-only API denied | Scope, expiry, revocation, ownership | [HTTP API](api-access.md) |

## Read actual state

```bash
chatvoice doctor --json
chatvoice health status --url https://speakr.example.com --json
```

Database readiness in `/api/heartbeat` is `database.ok`; ASR warm state is `asr.funasr_model_warm`. Do not check nonexistent top-level aliases.

`/api/status` and model visibility do not establish generation, quota or entitlement. Record request time, route, HTTP status and sanitized errors, not raw credentials.

## Notes and Todo

- `503`: inspect the current purpose's independent settings, not unrelated TTS/ASR.
- `502`: distinguish upstream rejection, network errors and empty/truncated output; preserve source text.
- Browser fetch failure with a successful equivalent HTTP request: inspect browser network, proxy and timeouts before blaming credentials.
- Incomplete conversations/SSE without a terminal marker must not overwrite the document as a successful result.

Use the actual supervisor log, for example:

```bash
journalctl --user -u chatvoice.service -n 100 --no-pager
```

Logging depends on the launcher. A `logs/` directory does not imply complete upstream error-body capture.

## Cloning failed {#voiceclone}

1. Use **Speech synthesis → Audio channel** for one-shot cloning. Regular users can do this even when the separate **Voice cloning** workbench shows an administrator prompt.
2. Check `GET /api/voice-clone/status`. For `configured=false`, verify the loopback host and port in `CHATVOICE_CLONE_LAB_URL` and the HTTPS origin in `CHATVOICE_CLONE_LAB_ORIGIN`. For `status=configured`, check the lab process and model behind `qwen3-tts-self`. Reading configuration does not run inference.
3. For 400 or 413, review the [reference, transcript and consent requirements](voice-cloning.md). For 401 or 403, verify login and CSRF. A 429 may indicate a busy model, a concurrent enrollment or a rate limit. Respect `Retry-After`. For 503 or 504, check model availability and cold start time.
4. Synthesize with an authorized test sample, decode the returned WAV and inspect `channels[0].health.state`. If a request to save a result was interrupted, refresh [My works](audio-library.md) first. Check the account storage quota for 409.

A 410 from the old job creation endpoint means the client is using a retired interface. Refresh the page or update the integration to use `POST /api/voice-clone/speech`.

## Storage and identity

Guest records belong to the current browser and are not uploaded automatically. After refresh, select the appropriate mode if prompted. For accounts, verify the signed-in identity and meeting. A read-only token cannot substitute for Cookie/CSRF when saving.

[Deployment/upgrades](deployment.md) · [Testing](testing.md)
