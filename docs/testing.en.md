# Testing and Acceptance

Offline regressions, real-provider checks and visual acceptance are separate evidence layers.

| Layer | Coverage | Real external service |
| --- | --- | --- |
| Python units/routes | Config, auth, storage, model boundaries, backup | No; boundary fakes |
| Non-browser frontend | Actual controllers, events, cancellation, late results, cleanup | No; device/network fakes |
| Real service | Model output, persistence readback, actual audio | Yes |
| Visual/device | Desktop/mobile layout, microphone, playback, download | Yes, as scoped |

## Local regression

Install development dependencies and Node.js, which is required by frontend-controller tests.

```bash
python -m pip install -e ".[web,dev,docs]"
python -m pytest tests -q
python scripts/check_ui_contract.py
chatvoice --tree
mkdocs build --strict
python -m build
python -m twine check dist/*
```

Tests isolate accounts and databases. Do not inject production HOME, database paths or credentials. Start new business behavior with a failing regression; fake device/model/network boundaries rather than implementing a parallel test-only business flow.

## Regression priorities

- Ownership, CSRF, token scopes and old-record compatibility.
- Recording start/pause/resume/finish and destructive-action resource cleanup.
- Source preservation, persistence, undo and late-result isolation for notes/Todo.
- TTS protocol, format and voice settings. Exercise consent, transcript, upload limits, lost responses and legacy cleanup permissions for cloning.
- Check [My works](audio-library.md) for default privacy, explicit saving, account isolation, quotas, expiry and deletion. Exercise [migration](migration.md) with synthetic data, dry runs, conflicts, checksum failures and recovery.
- Real stream completion markers; an unresolved Promise is not a passing test.
- Multi-channel ASR: run `python -m pytest tests/test_asr_plan_routing.py -q` and `node tests/nonbrowser_asr_settings.cjs` offline for default/fixed selection, binary frames, send-once audio, fallback, probe authorization and rate limits. Public health reads must not call upstream; a silence probe does not verify spoken-word recognition.

## Real service

The source distribution includes a separate verifier; inspect its current options first:

```bash
python scripts/verify_service.py --help
```

Use `--live` only when authorized to call real providers. For cloning, provision a dedicated account starting with `qa-verify-` and supply credentials through `CHATVOICE_VERIFY_ACCOUNT` and `CHATVOICE_VERIFY_PASSWORD`. Pass `--clone-reference` (authorized synthetic PCM16 WAV, 3–30 seconds), `--clone-prompt-file` (UTF-8 transcript) and `--clone-consent` together. The verifier checks the Qwen3-TTS response, decodes the WAV and logs out. Protect the generated audio in the output directory.

Distinguish PASS, FAIL, BLOCKED and NOT_RUN. Keep per-case responses, visible results and cleanup evidence. Do not change billing policy or swap unrelated models simply to make a test pass.

Real Agent Plan checks require separate confirmation of entitlement, disabled paid overage and multi-user permission. Offline GREEN with a fake provider does not establish current subscription readiness. Inspect fixed-channel failures and auto fallback for duplicate visible text and incomplete uploads.

After deployment, verify version/process, database, warm ASR and text/audio outputs at the real public entry. For cloning, decode the returned WAV and listen for the intended text and voice. The status endpoint reports configuration and recent calls.

[Deployment](deployment.md) · [Troubleshooting](troubleshooting.md)
