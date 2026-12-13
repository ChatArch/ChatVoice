# Web Guide

voice is the unified speech web page, with four areas in the top bar: **Recording & transcription, Speech synthesis, Voice cloning and Voice library** (录音转写 / 语音合成 / 声音克隆 / 音色库). Recording is a workbench: the meeting list on the left, the current meeting in the middle and the recorder at the bottom. Realtime conversation is under **⋯ → Realtime conversation**. Copilot is parked as an internal beta without a web entry. Transcript, notes, note editing and to-dos are views of the same meeting. Settings open from the right via **⋯ → Settings**; light, dark or system appearance is supported. The page opens on a home screen; a meeting opens only after **New meeting** or a click on a meeting in the list, and deleting the current meeting returns home.

| Goal | Entry | Stored content |
| --- | --- | --- |
| Capture ideas or a meeting | Recording / transcript | Text, title and tags |
| Import existing audio or retain a recording | New-meeting mode button and import control | Recognition-only stores text; recording-and-transcription stores playable audio |
| Summarize and refine wording | Summary / note refinement | Summary and refinement conversation |
| Build an action plan | Convert to Todo below the summary | Markdown Todo and its conversation |
| Synthesize speech or use one-shot cloning | Speech synthesis | Preview and download by default. Signed-in users can save results for 30 days. |
| Use private samples or compare platforms | Voice cloning | Administrators only. Platform credentials stay in page memory. |
| Choose a voice | Voice library | Read-only listening samples, no user data |
| Talk to an audio model | ⋯ → Realtime conversation | Conversation text |
| Internal Copilot beta | No web entry | Code and materials retained for possible later development |

## Choose storage

- **Account mode:** invited accounts synchronize records through the server with owner isolation.
- **Guest mode:** records live in this browser's IndexedDB. After refresh, choose guest mode again to open local history. Clearing browser data deletes those records.

Account and guest data do not automatically migrate between modes. Sending audio/text for model processing is not the same as retaining an audio archive. See [retention](recording-storage.md).

## Record and transcribe {#recording}

1. Select Auto (API first, local fallback) or a fixed channel directly in **Recording & transcription → Recognition channel**. The same dropdown is visible on the home screen and in meetings, without opening Settings first; choose the channel before starting a recording. A browser with no saved preference uses the server default `auto`; explicit choices persist in that browser. The page shows the actual recognition channel and any fallback reason. **Settings → Speech recognition** keeps a link back to channel selection and the health check. The Volcengine check requires sign-in and a manual click; refresh does not run one. Opening Settings rereads status every time; "unverified" only means no recent real call, not an expired subscription.
2. A blank meeting defaults to **transcript-only**, discarding source audio without replay. Signed-in users may switch **Keep recording** (保留录音：开/关) on and off freely before start; when on, this meeting's audio is retained for replay. Starting a capture (or importing) locks the mode and the button shows "locked". Guests are recognition-only. Grant microphone access over HTTPS remotely.
3. Pause and let the current recognition window commit; resuming continues the same meeting.
4. Starting locks the mode permanently for this meeting. Finish and wait for the last recognition result; in recording-and-transcription, also wait for the audio-save confirmation before replay/download.

Use the same dropdown on the recording page to select **Volcengine recognition**, **local GPU**, **local CPU** or **Doubao web (experimental)**; **Recognition API** also appears when an HTTP ASR endpoint is configured. Each recording or import uses the channel selected when that operation starts. Selection is locked while connecting, recording, paused, finishing or importing. Switch after completion, before starting another recording or import. The preference is stored only in this browser; it does not change another user's choice or the server default.

Doubao needs no account API key, but sends audio to Doubao's servers. It uses a normal web visitor and an unofficial speech protocol that may change or become unavailable; it does not guarantee low latency, long-term stability, timestamps or diarization. Recording audio is sent once per commit window, with explicit final-result and session-completion checks rather than cumulative replay. Merely opening Settings never probes Doubao or sends audio. Availability is established by the actual recognition request.

Auto is always API first, local last: Volcengine recognition → Recognition API (when configured) → local FunASR GPU → local FunASR CPU; it never selects Doubao. A channel-level failure (missing configuration, authentication, quota, network, model that cannot load) skips that channel for a while; a bad audio file never triggers a channel switch. Before cloud text has been shown, Auto may recover bounded unconfirmed audio through the next channel in that order. If cloud text has already been shown, an interruption keeps that text and instructs you to create a new meeting to continue; confirmed audio is never replayed. A fixed channel displays its failure reason and does not fall back to Auto or another channel. Before Agent Plan use, an administrator must confirm active entitlement, disabled paid overage and provider permission for multi-user service use.

Edit or refresh the title, add tags, and open saved history. Copying a transcript does not export raw audio. Clearing, creating or deleting an active meeting interrupts recording resources; confirm that you intend to discard the active state.

The mode cannot switch after starting or finishing. Recognition-only cannot gain audio later, and a recording-and-transcription meeting cannot become recognition-only. A further recording requires a new meeting; pause/resume stays in the same capture. Clearing audio does not unlock the mode; deleting a meeting removes its associated files. Only the owner can replay/download audio. Archives are limited to 128 MiB.

## Model channels {#channels}

**Settings → Model channels** lists every model integration: speech recognition, speech synthesis, notes, titles, realtime conversation and voice cloning. Each row shows the kind (API / local), provider and model, health, whether it takes part in automatic routing ("auto #N" or "manual only") and whether it is in effect.

Health counts real calls only: **available** means a real call succeeded in the last 5 minutes; **failed** shows the last failure reason; older or never-called channels show **unverified**; missing configuration shows **unconfigured**. The list contains no secrets. See [`GET /api/channels`](api-access.md#audio).

## Import existing audio {#audio-import}

1. Choose the recognition channel on the recording page, sign in, then use **Import audio** to select a local file. Import uses the channel selected when it starts and locks selection until completion. Guests see a login explanation rather than an import that silently drops the audio.
2. WAV, MP3, WebM, Ogg, M4A/MP4 and FLAC are accepted up to 128 MiB per file; the configured ASR channel must support decoding the selected format.
3. The page shows upload/recognition status and a cancel control. Import always creates a recording-and-transcription meeting with retained, replayable original audio; continue with titles, summaries, note refinement and Todo.

An imported meeting is locked and cannot gain a second recording; an existing recognition-only meeting cannot be converted by import. Empty, invalid, oversized, failed or cancelled imports create no new meeting. Check history instead of resubmitting if cancellation was not confirmed; model computation may still need to finish normally. See [retention and backup](recording-storage.md).

## Summarize and refine {#summary}

The summary view supports update and copy. Note refinement provides an editable canvas and a conversation panel for audience changes, emphasis, action items and omissions. Manually or conversationally customized notes are not automatically overwritten by resumed recording. Explicit regeneration still needs review.

Failed or incomplete revision streams preserve the prior canvas. Undo restores the text before the latest model revision. Notes and titles can use different configured text models; missing text settings are not filled from voice credentials.

## Markdown Todo {#todo}

Click **Convert to Todo** below the summary to open a separate Todo page. It may also start empty: type Markdown yourself and refine it through conversation.

Todo text and its conversation do not overwrite the summary. Copy or download `.md`; change `- [ ]` to `- [x]` to mark completion. The current surface is a Markdown text editor, not a mind map. See the [Todo guide](markdown-todo.md).

## Speech synthesis {#studio}

1. Choose a provider/model in the native **Audio channel** dropdown, then choose one of that channel's voices in **Voice**. Changing the channel updates its voice list and default; generation sends the selected channel/voice pair.
2. The current Volcengine channel offers 12 voices and defaults to Yunzhou 2.0. The legacy Bailian Token Plan channel can also be selected explicitly when configured. Missing or unintegrated channels remain visible with a reason and generation is disabled; no other channel is silently substituted.
3. Enter text, choose MP3/WAV, then generate, play or download. When signed in, check the save option before generating to keep the output for 30 days. Open [My works](audio-library.md) to play, download or delete it. Saving is off by default.

**Compare voices** uses only voices from the current channel. Select up to 6 and press **Generate comparison**; the same text is synthesized in turn, with playback and download side by side. Switching channels clears previous comparison selections and results.

**One-shot cloning with Qwen3-TTS** is available to all signed-in accounts. Choose it under **Audio channel**, upload or record a 3–30 second reference and enter its exact transcript. Add the new text, confirm permission and generate a WAV. Changing the reference resets the transcript and consent. Saving the result does not enroll a personal voice. See [voice cloning](voice-cloning.md).

## Voice cloning {#voice-clone}

The voice cloning area is the former clone lab, now one area of voice with the same login and look. It is open to administrator accounts only (it holds the owner's own voice samples): guests see a sign-in prompt and ordinary accounts see an "administrators only" note. Its second-level navigation:

- **Overview**, **Platforms and models**: 22 domestic cloud, international cloud and self-hosted options, each with overview, pricing, setup guide and integration pages.
- **Workbench**: choose a platform, enter credentials, upload a reference, create a cloned voice, synthesize, rate, export records, compare in batch. Credentials stay in page memory, are cleared on reload and are never stored or logged. Every click really calls the chosen platform and may be billed.
- **My voice samples**: the owner's original-voice candidates with playback, keep/undecided/exclude, rating and notes (saved on the server), and "use as reference" into the workbench.
- **Comparison**, **Principles and guides**, **Connections and settings**.

The address bar remembers the current page (`/?area=clone&path=/samples`); opening `/clone/...` directly lands inside the voice page. Without `CHATVOICE_CLONE_LAB_URL` the area says it is not connected.

## Voice library {#voice-library}

The voice library holds the former TTS Lab samples: 4 engines, 32 voices, 3 clips each (poem, speech, story), 96 clips in total. The page keeps the TTS Lab layout: **By source** shows one panel per engine with a voice dropdown and the three clips side by side; **All voices** lines up all 32 voices on one text; **Favorites** shows starred voices (stored in this browser). Switch the text (all three / poem / speech / story); turning **Volume alignment** off plays the original files. Each clip downloads as preview MP3 and original; **Download all samples** is the whole zip. Volcengine voices show **Use this voice**, which opens speech synthesis with that voice selected; Kokoro, the IndexTTS references and Edge are **listen only**. Kokoro and Edge appear as "not integrated" in the model channel list.

The audio is not in the repository or the wheel. Deployment copies the release into `data/voice-library/` under the data root (each clip SHA256-checked); the page reads it through read-only routes with Range support.

## Realtime conversation {#realtime}

Choose an allowed model and voice, then start the conversation. Saved text can be reviewed and exported. The current realtime proxy targets Qwen audio interfaces, not arbitrary text models.

A listed model, a successful socket connection or a session-created event does not prove generation entitlement. Resolve quota/subscription errors explicitly; there is no implicit usage-billed fallback.

## Internal Copilot beta {#copilot}

Copilot has retired from the web: public navigation, post-login redirects and startup cannot enter the beta, and `/copilot` always returns 404. Enabling internal experimental APIs does not restore this page. Meeting recording, voice studio and realtime conversation remain available.

Backend/algorithm code, isolation/resource-safety regressions and existing materials remain, with the feature off by default. Future development requires a separate product decision. See the [internal API boundary](api-access.md#copilot); the beta flag is not a public web-launch switch.
