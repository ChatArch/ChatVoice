# Web Guide

When the web app is online, you can read and organize existing meetings. Transcription, AI notes, system voices and cloning each have their own [resource requirements](resources.md).

voice is the unified speech web page, with four areas in the top bar: **Recording & transcription, Speech synthesis, Voice cloning and Voice library** (录音转写 / 语音合成 / 声音克隆 / 音色库). Recording is a workbench: the meeting list on the left, the current meeting in the middle and the recorder at the bottom. Realtime conversation is under **⋯ → Realtime conversation**. Copilot is parked as an internal beta without a web entry. Transcript, notes, note editing and to-dos are views of the same meeting. Settings open from the right via **⋯ → Settings**; light, dark or system appearance is supported. The page opens on a home screen; a meeting opens only after **New meeting** or a click on a meeting in the list, and deleting the current meeting returns home.

| Goal | Entry | Stored content |
| --- | --- | --- |
| Capture ideas or a meeting | Recording / transcript | Text, title and tags |
| Import existing audio or retain a recording | New-meeting mode button and import control | Recognition-only stores text; recording-and-transcription stores playable audio |
| Summarize and refine wording | Summary / note refinement | Summary and refinement conversation |
| Build an action plan | Convert to Todo below the summary | Markdown Todo and its conversation |
| Synthesize speech or use one-shot cloning | Speech synthesis | Preview and download by default. Signed-in users can save results for 30 days. |
| Use private samples or compare platforms | Voice cloning | Administrators and owners manage lab samples |
| Add or choose a voice | Voice library | Manage authorized recordings and transcripts when signed in, or listen to public samples |
| Talk to an audio model | ⋯ → Realtime conversation | Conversation text |
| Internal Copilot beta | No web entry | Code and materials retained for possible later development |

## Choose storage

- **Account mode:** invited accounts synchronize records through the server with owner isolation.
- **Guest mode:** records live in this browser's IndexedDB. After refresh, choose guest mode again to open local history. Clearing browser data deletes those records.

Account and guest data do not automatically migrate between modes. Sending audio/text for model processing is not the same as retaining an audio archive. See [retention](recording-storage.md).

## Record and transcribe {#recording}

1. Select **Auto** or a fixed channel in **Recording & transcription → Recognition channel**. A new browser uses the server default. If a saved channel is disabled, confirm the suggested choice or choose another before recording or importing. **Check channels** opens model status and failure details.
2. Select **New meeting**. The default **transcript-only** mode discards audio after processing. Signed-in users can enable **Keep recording** before the first recording. Guests use transcript-only mode. Starting the recording locks this choice.
3. Press the record button at the bottom and allow microphone access. Remote access requires HTTPS.
4. Select **End** to release the microphone immediately. Wait for the transcript to save and, if you chose to keep the recording, for the upload to finish. If saving fails, select **Retry save**.

### Recording on a phone

Open the HTTPS page directly in Safari or Chrome, choose automatic recognition and tap Record. Allow microphone access if asked. Check the input indicator before speaking. The page requests access during the tap and starts sending audio after permission and meeting setup succeed. Mobile clients using a local recognizer can send short segments over HTTPS. Allow about 3–7 seconds for each utterance, plus processing time. Explicit external selections keep their own transports.

If access was denied, allow the microphone in the site's browser settings. For silence, check the input device, Bluetooth headset and active calls. Keep the browser in the foreground. The page tries to resume interrupted audio and reports a missing input callback after about five seconds in the foreground. Locked screens and background tabs can interrupt capture. Return to the same meeting and tap Continue recording to start again.

### Continue recording in the same meeting {#resume}

| Situation | What to do |
| --- | --- |
| Taking a break | Select **Pause** and press the same button when you return. This keeps one segment and excludes the pause from the recorded duration. |
| Just finished | After saving, select **Continue recording** (续录) at the bottom. New text follows the previous transcript. The timer starts from the saved duration. |
| Returning after closing or refreshing the page | Sign in with the same account or choose guest mode in the original browser. Open the meeting from the sidebar and select **Continue recording**. Opening a meeting leaves the microphone off. |
| Network or microphone interrupted | Check the saved text and recordings. After restoring connectivity or microphone access, retry in the same meeting. If prompted about an unfinished recording, check that no other window is recording this meeting before confirming. |
| Editing an interrupted meeting without recording | The meeting opens in read-only mode. Check that no other window is recording it, select **Resume editing only** (只恢复编辑) and confirm. You can now edit and save with the microphone off. |
| Switching to another meeting | Select another meeting in the sidebar and confirm that you want to finish and save the current recording. When you return, open the original meeting and select **Continue recording**. |
| Another window updated the meeting | Copy any text you want to keep from this page, then select **Reopen** (重新打开) to review the latest saved record. |

Transcript-only meetings continue to save text without audio. With retention enabled, the owner can play or download **Recording 1**, **Recording 2** and subsequent files individually. Each file can be up to 128 MiB. If an upload fails and the **Download unsent recording** link appears, download the file before continuing or leaving the page. Reloading restores only saved content.

Continuing preserves the title, tags, edited notes and to-dos. Select **New meeting** to start a separate record or change the retention setting. **Clear** removes meeting content and all associated recordings while keeping the setting locked. Deleting the meeting also removes its recordings.

### Recognition channels and interruptions

The selector lists enabled channels and stays locked during recording and import. Self-hosted Qwen3-ASR looks for pauses in windows of about 3–7 seconds and automatically submits uninterrupted speech. Display time includes model loading, inference and network latency. FunASR CPU is primarily for debugging and fallback.

**Doubao web (experimental)** requires manual selection. Audio goes to Doubao through its web visitor protocol without an API key. That protocol can change. Speech is submitted automatically in windows of about 3–6 seconds. Keep speaking without pressing Pause. Some results arrive only when a window closes. Each window is sent once and the server confirms its final transcript. Opening Settings sends no audio.

Auto tries authorized Volcengine recognition, configured Recognition API, enabled local FunASR GPU and enabled local FunASR CPU in order. It skips disabled devices and excludes Doubao web. External channels receive audio and may incur charges. A channel-level failure (missing configuration, authentication, quota, network, model that cannot load) skips that channel for a while. A bad audio file never triggers a channel switch. Before cloud text has been shown, Auto may recover bounded unconfirmed audio through the next channel in that order. After text has appeared, an interruption preserves it without replaying confirmed audio. A fixed channel displays its failure reason. You may then select another channel manually and continue in the same meeting. Before Agent Plan use, an administrator must confirm active entitlement, disabled paid overage and provider permission for multi-user service use.

Edit or refresh the title, add tags, and open saved history. Copying a transcript does not export raw audio.

## Model channels {#channels}

Choose **Check channels** on the recording page or open **Settings → Model channels**. The list covers recognition, synthesis, notes, titles, realtime conversation and cloning. Sign in to check each configured channel once per minute per account. External checks require confirmation and may use credits or incur charges. Checks use fixed test inputs and never read the microphone, recordings or meeting history.

- **Available** means a call succeeded within the last five minutes. Synthesis checks validate test audio. Notes and title checks generate text from short fixed prompts.
- **Connected** means that a silence check, session configuration or readiness check succeeded. Verify performance with actual speech. Self-hosted Qwen3-ASR and cloning readiness checks leave GPU models stopped. Only administrators can check the cloning workbench itself.
- **Not ready** indicates a model that is still unavailable. **Failed** includes a reason. **Unverified** means no recent result. Unconfigured or unintegrated channels cannot be checked.

See [audio processing endpoints](api-access.md#audio).

## Import existing audio {#audio-import}

1. Choose the recognition channel on the recording page, sign in, then use **Import audio** to select a local file. Import uses the channel selected when it starts and locks selection until completion. Guests see a login explanation rather than an import that silently drops the audio.
2. WAV, MP3, WebM, Ogg, M4A/MP4 and FLAC are accepted up to 128 MiB per file; the configured ASR channel must support decoding the selected format.
3. The page shows upload/recognition status and a cancel control. Import always creates a recording-and-transcription meeting with retained, replayable original audio; continue with titles, summaries, note refinement and Todo.

To add spoken comments to the imported meeting, select **Continue recording**. The original file stays in place and the new audio is saved separately. Importing another file creates a separate meeting. Empty, invalid, oversized, failed or cancelled imports create no new meeting. If cancellation was not confirmed, check history before resubmitting. The model may still be processing the file. See [retention and backup](recording-storage.md).

## Summarize and refine {#summary}

The summary view supports update and copy. Note refinement provides an editable canvas and a conversation panel for audience changes, emphasis, action items and omissions. Manually or conversationally customized notes are not automatically overwritten by resumed recording. Explicit regeneration still needs review.

Failed or incomplete revision streams preserve the prior canvas. Undo restores the text before the latest model revision. Notes and titles can use different configured text models; missing text settings are not filled from voice credentials.

## Markdown Todo {#todo}

Click **Convert to Todo** below the summary to open a separate Todo page. It may also start empty: type Markdown yourself and refine it through conversation.

Todo text and its conversation do not overwrite the summary. Copy or download `.md`; change `- [ ]` to `- [x]` to mark completion. The current surface is a Markdown text editor, not a mind map. See the [Todo guide](markdown-todo.md).

## Speech synthesis {#studio}

1. Choose a provider/model in the native **Audio channel** dropdown, then choose one of that channel's voices in **Voice**. Changing the channel updates its voice list and default; generation sends the selected channel/voice pair.
2. Available voices and defaults depend on server settings and the installed voice library. Select the legacy Bailian Token Plan channel explicitly if configured. Missing or unsupported configurations disable generation and display a reason. Failures do not switch channels.
3. Enter text, choose MP3/WAV, then generate, play or download. When signed in, check the save option before generating to keep the output for 30 days. Open [My works](audio-library.md) to play, download or delete it. Saving is off by default.

To read Japanese dialogue, select **My voices** or **One-shot cloning with Qwen3-TTS**, choose **Japanese** under **Reading language** and enter your script or click **Insert Japanese example**. Changing languages updates the example and preserves your own text. The setting controls pronunciation without translating the script. **Default (Chinese)** uses the service default. **Auto-detect** explicitly asks the model to identify the language. The page shows an error if the service lacks the selected language. TeoRead remains a separate mode.

**Compare voices** uses only voices from the current channel. Select up to 6 and press **Generate comparison**; the same text is synthesized in turn, with playback and download side by side. Switching channels clears previous comparison selections and results.

**One-shot cloning with Qwen3-TTS** is available to all signed-in accounts. Choose it under **Audio channel**, upload or record a 3–30 second reference and enter its exact transcript. Add the new text, confirm permission and generate a WAV. Changing the reference resets the transcript and consent. Saving the result does not enroll a personal voice. See [voice cloning](voice-cloning.md).

## Voice cloning {#voice-clone}

Administrators and owners can use the same login to manage private samples and compare providers in **Voice cloning**. Other signed-in users can use one-shot cloning under **Speech synthesis**. The lab includes the following pages.

- **Overview** and **Platforms and models** describe cloud and self-hosted channels, pricing, setup and testing. The catalog depends on the connected lab.
- **Workbench** lets you choose a platform, enter credentials, upload a reference, clone a voice, synthesize, rate, export records and compare batches. Calling an external platform sends the required material and may incur charges.
- **My voice samples**: the owner's original-voice candidates with playback, keep/undecided/exclude, rating and notes (saved on the server), and "use as reference" into the workbench.
- **Comparison**, **Principles and guides**, **Connections and settings**.

The address bar remembers the current page (`/?area=clone&path=/samples`); opening `/clone/...` directly lands inside the voice page. Without `CHATVOICE_CLONE_LAB_URL` the area says it is not connected.

## Voice library {#voice-library}

### My voices

1. Sign in and open **Voice library → My voices → Add voice** or use the shortcut in **Speech synthesis**. The page shows your voice count and storage quota.
2. Name the voice and select a 3–30 second recording up to 8 MiB. A clear 10–20 second clip of one speaker works best. Your browser converts supported files locally to a 24 kHz mono PCM16 WAV.
3. Preview the recording, enter its exact transcript in the original language, confirm permission and click **Save voice**. Your account stores the audio and transcript privately. Public samples and download bundles exclude them. Repeat **Add voice** for each additional authorized recording.
4. Play the original reference or click **Use this voice** to open the studio. Confirming deletion removes the recording and transcript while keeping saved works.

### Public samples

The voice library plays installed sample clips. **By source** lets you select an engine and voice. **All voices** compares readings of the same text. **Favorites** lists voices starred in this browser. Switch texts or turn **Volume alignment** off to hear the originals. Download preview MP3s, original files or a ZIP via **Download all samples**. For supported voices, **Use this voice** opens speech synthesis with the voice selected. **Listen only** samples are for comparison.

The audio is not in the repository or the wheel. Deployment copies the release into `data/voice-library/` under the data root (each clip SHA256-checked); the page reads it through read-only routes with Range support.

## Realtime conversation {#realtime}

When enabled, signed-in users can select **Turn-based chat** in the model menu. Speak and pause for about 1.2 seconds, or click **Submit turn**. Each recording lasts up to 30 seconds. The site transcribes speech locally and sends up to seven recent messages to CRS, each limited to 500 characters. The account saves text only. The microphone closes before playback. The browser reads the answer with a local Chinese voice when available and otherwise displays text. Click **Continue speaking** to reopen the microphone or **End** to stop the conversation.

Choose an allowed model and voice, then start the conversation. Saved text can be reviewed and exported. The current realtime proxy targets Qwen audio interfaces, not arbitrary text models.

A listed model, a successful socket connection or a session-created event does not prove generation entitlement. Resolve quota/subscription errors explicitly; there is no implicit usage-billed fallback.

## Internal Copilot beta {#copilot}

Copilot has retired from the web: public navigation, post-login redirects and startup cannot enter the beta, and `/copilot` always returns 404. Enabling internal experimental APIs does not restore this page. Meeting recording, voice studio and realtime conversation remain available.

Backend/algorithm code, isolation/resource-safety regressions and existing materials remain, with the feature off by default. Future development requires a separate product decision. See the [internal API boundary](api-access.md#copilot); the beta flag is not a public web-launch switch.
