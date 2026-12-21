# ChatVoice

[Documentation](https://arch.gh.wzhecnu.cn/ChatVoice/en/) · [Chinese README](README.md) · [PyPI](https://pypi.org/project/ChatVoice/) · [Source](https://github.com/ChatArch/ChatVoice) · [Runtime and backup](https://arch.gh.wzhecnu.cn/ChatVoice/en/runtime-layout/)

ChatVoice is the ChatArch Python package behind the Speakr recording and meeting workspace. Turn speech into text, refine a summary, and explicitly convert useful ideas into an editable Markdown Todo.

## Choose your task

| Goal | Start here |
| --- | --- |
| Choose CPU, API and GPU resources | [Resource guide](https://arch.gh.wzhecnu.cn/ChatVoice/en/resources/) |
| Install and open the app | [Quick start](https://arch.gh.wzhecnu.cn/ChatVoice/en/quickstart/) |
| Record, summarize and refine notes | [Web guide](https://arch.gh.wzhecnu.cn/ChatVoice/en/web-guide/) |
| Convert a summary into an action plan | [Markdown Todo](https://arch.gh.wzhecnu.cn/ChatVoice/en/markdown-todo/) |
| Configure ASR, text, TTS or voice cloning | [Configuration](https://arch.gh.wzhecnu.cn/ChatVoice/en/configuration/) |
| Register voices and save or download audio | [Speech API](https://arch.gh.wzhecnu.cn/ChatVoice/en/speech-api/) · [Audio library](https://arch.gh.wzhecnu.cn/ChatVoice/en/audio-library/) |
| Move accounts and text between hosts | [dump and load](https://arch.gh.wzhecnu.cn/ChatVoice/en/migration/) |
| Deploy, invite accounts and back up data | [Deployment](https://arch.gh.wzhecnu.cn/ChatVoice/en/deployment/) |
| Manage invited accounts and profiles | [User Management](https://arch.gh.wzhecnu.cn/ChatVoice/en/user-management/) |
| Integrate with automation | [CLI tree](https://arch.gh.wzhecnu.cn/ChatVoice/en/cli-tree/) · [HTTP API](https://arch.gh.wzhecnu.cn/ChatVoice/en/api-access/) · [Python interfaces](https://arch.gh.wzhecnu.cn/ChatVoice/en/interface-tree/) |

## Install and inspect

Python 3.10+ is required. Use a dedicated virtual environment.

```bash
python -m pip install "ChatVoice[web]==0.6.7"
chatvoice --version
chatvoice --tree
chatvoice serve app --dry-run --json
```

Installation neither starts a service nor downloads GPU models. The quick start separates a model-free UI trial from real transcription.

## Synthesize from the terminal

Set `VOICE_BASE_URL` to your trusted ChatVoice HTTPS origin. Inject `VOICE_API_TOKEN` with `voices:read` and `speech:generate` scopes. Replace `VOICE_ID` with an ID from the list.

```bash
chatvoice speech voices --json
chatvoice speech gen "Welcome" --voice VOICE_ID --out welcome.wav
```

The second command previews locally. Add `--submit` to generate audio, which can incur charges. [Speech CLI guide](docs/speech-api.en.md).

## Capabilities

Choose a recognition channel on the recording page. Use **Check channels** to see recent results or sign in to run individual checks. Automatic selection tries enabled providers in order, starting with Volcengine Plan, followed by the HTTP ASR service, FunASR GPU and FunASR CPU. A self-hosted Qwen3-ASR service can process short utterances with CPU as a fallback. Selecting experimental Doubao web sends audio to Doubao in short windows over an unofficial protocol. See the [web guide](docs/web-guide.en.md).

**End** releases the microphone immediately. Once saving finishes, select **Continue recording** (续录) to add to the same meeting. You can also reopen it from the sidebar and continue later. New text follows the saved transcript, the timer continues from the previous duration, and your edited notes and to-dos stay in place. Use **New meeting** for a separate record.

- Guests and signed-in users can continue a meeting in transcript-only mode, the default. Signed-in users can enable **Keep recording** before the first recording. The same choice applies to all later segments. Each saved audio file is available for separate playback and download.
- Import requires login and retains the source file for replay. Files can be up to 128 MiB. Files over 12 MiB are decoded in sequential 30-second windows.
- Summary generation, direct editing, conversation-based refinement and undo.
- Explicit summary-to-Todo conversion, a separate Markdown editor and refinement conversation, copy and `.md` export. No automatic conversion or task execution.
- Select a system voice or sign in to use Qwen3-TTS. Try an authorized recording once or save multiple references and transcripts in My Voices. Select Japanese or another available language on supported backends. Saving the generated clip is optional.
- Qwen realtime voice conversations when the configured backend grants access.
- Copilot is a parked internal beta: no app navigation or `/copilot` page. Backend and algorithm code remain for possible later development; internal experimental APIs stay off by default and material data is not deleted.
- CLI and Python clients, scoped API tokens and single-file SQLite backup/restore.

Model configuration is server-side. Independent text settings serve notes and titles; Todo reuses the notes model. HTTP ASR uses `CHATVOICE_ASR_API_URL`, while local FunASR requires additional model/runtime dependencies.

The Copilot preview adapts Backchannel's bounded live context and lightweight parsing ideas into `chatvoice.copilot`. It does not import Backchannel's database, audio, PII or agent stack. See `third_party/Backchannel-COPILOT-NOTICE.md`.

## Data and security

Account records use SQLite below `~/.chatarch/chatvoice`. Guest records remain in the browser. Original audio is discarded by default; explicit account opt-in stores private files associated with the meeting. Playback, download and deletion check ownership. Guests cannot retain server recordings. Provider keys never reach the browser.

Clearing a meeting removes all associated recordings and leaves the retention setting locked. Deleting a meeting also removes its recordings. Upgrading in place preserves existing audio files. A database backup excludes recording files, so back up the private audio directory as well. After an interruption, check the saved transcript and recordings. History cannot recover audio that never uploaded. See [recording retention and backups](docs/recording-storage.en.md).

Self-registration is disabled; operators provision invited accounts. ChatVoice 0.5.x reuses ChatLogin 0.2.0 `ChatVoiceAuth`, existing accounts, sessions and CSRF, and mounts `/user-management`: OWNER/ADMIN users manage the directory and members manage their own profile. ChatVoice retains meeting ownership and token policy. Guest drafts must commit their IndexedDB transaction before login navigation.

## Development

```bash
python -m pip install -e ".[web,dev,docs]"
python -m pytest tests -q
mkdocs build --strict
```

Frontend controller tests require Node.js 22+. Offline tests are not evidence of live model availability; see [testing](https://arch.gh.wzhecnu.cn/ChatVoice/en/testing/).
