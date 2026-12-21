# Data Retention Boundary

Blank meetings default to **recognition-only**. Signed-in users can toggle **Keep recording** until capture starts. Saving a meeting recording and saving a synthesized clip are independent choices.

| Data | Account mode | Guest mode |
| --- | --- | --- |
| Title, tags and transcript | Owner-isolated server SQLite | Current-browser IndexedDB |
| Summary, note refinement, Markdown Todo and conversations | Stored with the meeting | Stored with the local meeting |
| Original meeting recording | Recognition-only discards it; recording + recognition retains it privately | Recognition-only; no recording archive |
| Imported original file | Always privately retained and replayable | Import is unavailable with a visible login explanation |
| Realtime conversation text | Stored with the conversation | Browser-local record |
| One-shot clone input | Reference and transcript used for this request only | Login required |
| Registered voice | Private reference and transcript until deleted | Login required |
| Generated speech | Returned directly by default. Saved clips expire after 30 days | System TTS playback and download only |
| Provider credentials | Server-side only | Never sent to the browser |

## Choose a recording mode

| Mode | Behavior | Available to |
| --- | --- | --- |
| Recognition-only | Discard all source audio after processing and expose no replay | Default for accounts and guests |
| Recording + recognition | Capture from recording start, associate it with this meeting after normal completion, and allow replay | Logged-in accounts |

In a blank meeting, you can toggle **Keep recording**. The first recording locks this setting. Pausing and resuming keeps the same segment. After you select **End** and saving finishes, you can [continue recording](web-guide.md#resume) in the same meeting. Clearing, reopening or reloading leaves the setting locked.

Transcript-only meetings gain text and recording time. With retention enabled, each recording that finishes and uploads successfully adds a separate file to the meeting. Each file can be up to 128 MiB and has its own playback and download controls. An imported meeting keeps the original file alongside any later recordings. To change the retention setting, create a new meeting.

If recording stops unexpectedly, reopen the meeting to continue from the saved content. History cannot recover audio that never uploaded. If **Download unsent recording** appears, use it before continuing, reloading or leaving the page. Upgrading in place preserves existing audio files.

## Import existing audio

Select **Import audio** in the meeting recorder. WAV, MP3, WebM, Ogg, M4A/MP4 and FLAC files are accepted up to 128 MiB each. Decoding depends on the selected ASR channel. A successful import opens a new meeting where you can generate a title, summarize the transcript and refine the notes.

Import requires login and always creates a locked recording + recognition meeting with the original file retained for replay. Each import creates a separate meeting. Recognition failures, empty results, confirmed cancellations and storage failures leave no partial meeting. Cancellation prevents saving the result, though the upstream model may still be running. If cancellation is unconfirmed, check history before trying again.

Files over 12 MiB require FFmpeg on the main-service host. Decoding produces sequential 30-second, 16-kHz mono WAV windows through the selected ASR channel and reuses the existing persistent GPU model. Server recognition has a 15-minute budget with cancellation checks between windows. The browser has a 30-minute total upload-and-recognition budget; a long upload consumes that total. Allow 128 MiB plus multipart overhead at the reverse proxy and an ASR request wait of at least 1020 seconds. Smaller files retain the original ASR path.

## Private files and deletion

- Retained files live in runtime `data/meeting-audio/`, using server-generated names, `0700` directories and `0600` files.
- Playback and download require a valid account session and meeting ownership. They are not anonymous links; read-only data tokens do not automatically grant audio-file access.
- Clearing a meeting deletes associated audio and invalidates old uploads; deleting a meeting also cleans its audio. Cleanup failures are reported rather than counted as successful deletion.
- Downloaded, exported, backed-up or third-party copies have independent lifecycles. Confirm authorization before retaining or using recordings.

## Processing is not archiving

Microphone and imported audio pass through the browser, ChatVoice and the selected ASR provider. Temporary files under `temp/asr` or `temp/audio-uploads` may be used for decoding, recognition or validation and are removed during normal cleanup. External services have their own policies. Discarding recordings does not mean audio never crosses the network or disk, nor that guest transcription works offline.

[One-shot cloning](voice-cloning.md) requires permission from the speaker. To reuse a reference, [register a voice](speech-api.md). To keep the output, choose [saved speech](audio-library.md) when generating it. Deleting a registered reference leaves saved clips intact. Meeting retention does not apply to raw realtime conversation audio.

## Backups

`chatvoice data dump` snapshots the account and meeting database. For a complete backup, stop the service normally and preserve that snapshot together with `data/meeting-audio/`, `speech/owners/` and `speech/generated/` where present. The [portable migration archive](migration.md) excludes recordings, voice references and generated clips. Code rollback must preserve newer records.

[Runtime and backup](runtime-layout.md) · [Access and API](api-access.md) · [Web guide](web-guide.md)
