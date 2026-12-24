# HTTP 接口

网页操作、账号数据和模型处理是不同的接口边界。使用自己的服务根地址；下文路径均为相对路径。

| 接口组 | 授权方式 | 主要用途 |
| --- | --- | --- |
| 会话与账号 | 账号登录后使用 Cookie；写操作验证 CSRF | 受邀账号会话 |
| 会议/对话存储 | Cookie + 所有权检查；写操作需 `X-CSRF-Token` | 保存自己的记录 |
| 数据导出 | Bearer Token 与对应 scope | 程序化只读导出 |
| 语音 API、注册音色与成品 | Bearer Token、对应权限及所有权检查 | 按音色 ID 合成、注册音色、管理成品 |
| 文本、ASR 和系统 TTS | 访客可处理内容，保存成品需登录和 CSRF | 服务端持有模型密钥 |
| 一次性声音克隆 | 账号会话与 CSRF | 使用授权参考音和逐字稿生成 WAV |
| 网页“我的作品” | 会话、所有权检查，写操作需 CSRF | 列出、试听、下载与删除自己的成品 |
| 会中助手 | 账号 Cookie + 所有权检查；写操作需 CSRF | 账号材料与快速回答 |

!!! warning "公开入口需要访问与额度控制"
    模型处理接口不是 Bearer 数据导出接口。部署者应限制滥用并核实上游额度，不要把“密钥未暴露给浏览器”误当成无限制开放模型调用。

## 共享登录组件 {#login-ui}

ChatVoice 使用 `ChatLogin>=0.2.0,<0.3.0` 内建的 `ChatVoiceAuth`，直接复用旧账号/会话 schema、密码材料与 Cookie；不另建用户库。宿主只保留连接、HTTP 响应与业务权限映射。

`/login` 使用共享 `LoginUI` 的表单、CSS 和脚本，并提供声笺品牌覆盖。需要其他主题或宿主模板时，通过 Python 入口配置，无需编辑 site-packages：

```python
from chatlogin.ui import LoginUI
from chatvoice.web import create_app

app = create_app(login_ui=LoginUI(
    title="我的语音工作台", palette="forest", layout="split",
    appearance="system", guest_url="/?mode=guest",
))
```

登录前先保存当前草稿并等待 IndexedDB 事务完成。事务中止、保存失败、录音或实时对话尚未结束时，不离开当前页面。访客记录不自动上传，密码、会话和 CSRF 不写入浏览器持久存储。

## 健康、会话与数据 {#records}

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/heartbeat` | 服务版本、数据库状态、ASR 心跳与预热状态 |
| `GET /api/status` | 脱敏配置/模型/语音后端状态 |
| `GET /login` | 可定制的 ChatLogin 共享登录页 |
| `GET /user-management/users` | 用户管理页；OWNER/ADMIN 可见 |
| `GET /user-management/profile` | 当前账号个人资料页 |
| `POST /api/auth/login` | `account` 或 `username`、`password`，可选安全本地 `next`；返回用户、CSRF 和回跳信息，并设置会话 Cookie |
| `GET /api/auth/session` | 当前会话状态 |
| `POST /api/auth/logout` | 退出会话；需 CSRF |
| `POST /api/auth/register` | 自助注册关闭，返回 403 |
| `GET /api/meetings` | 当前账号会议元数据列表 |
| `GET/PUT/DELETE /api/meetings/{id}` | 当前账号会议详情/保存/删除 |
| `GET /api/conversations` | 当前账号实时对话元数据 |
| `GET/PUT/DELETE /api/conversations/{id}` | 实时对话详情/保存/删除 |

会议保存包含标题、时间、时长、标签、转写片段、摘要、完善对话，以及 `todo_markdown`、`todo_chat_messages`。详情返回正文，列表保持轻量。旧客户端省略 Todo 字段不会清空既有值，显式空字符串/空列表可以清空。

`/user-management/*` 是同源页面/API 组，复用原 `meeting_session` Cookie。角色、状态、删除、改密和 owner 交接会使受影响会话失效；业务会议、录音和 Token 仍按 ChatVoice 所有权与 scope 授权。

## 会议录音保存与导入 {#meeting-audio}

下列接口要求账号 Cookie 与会议所有权，写操作同时校验 CSRF；只读数据 Token 不自动获得音频文件访问权。

| 方法与路径 | 请求与结果 |
| --- | --- |
| `POST /api/meetings/{id}/capture/start` | JSON：`meeting_mode`、`capture_token`；仅空白会议，原子锁定路线与本次采集 |
| `POST /api/meetings/{id}/capture/resume` | 原会议续录。提交原 `meeting_mode`、新 `capture_token`、`expected_generation` 和 `expected_updated_at`，接管未结束的录音另需 `recover: true` |
| `POST /api/meetings/{id}/capture/finish` | JSON：`capture_token`；把匹配的已开始采集标记为完成，可幂等重试 |
| `POST /api/meetings/{id}/audio` | multipart：`file`、`upload_token`、`capture_token`、`generation`；录音+识别的正常尾部，最大 128 MiB |
| `GET /api/meetings/{id}/audio/{audio_id}` | 私有音频播放；受控音频 MIME 与禁止缓存 |
| `GET /api/meetings/{id}/audio/{audio_id}/download` | 同一私有文件的附件下载 |
| `DELETE /api/meetings/{id}/audio` | 清理会议所有音频并递增录音代次 |
| `POST /api/meetings/{id}/import` | multipart：`file`、`import_token`，可选 `channel`、`correct`；固定保留原文件，最大 128 MiB |
| `DELETE /api/meeting-imports/{import_token}` | 取消自己的导入；完成与取消交错时也清理刚建立的会议 |

会议保存返回 `meeting_mode`、`mode_locked`、`capture_state`（空白会议 `mode_locked` 为 false，开始采集或已有内容后为 true）；旧 `audio_retention` 字段继续映射两种模式，省略模式字段会保留既有选择。锁定后显式反向修改返回 409。详情还返回 `audio_assets` 和只读 `audio_generation`。纯识别无音频资产/回放；录音上传同时校验采集身份与代次，清空后的旧上传返回 409。

导入要求账号且不覆盖已有会议，固定返回已锁定、已完成的录音+识别 `meeting` 并保留可回放原文件；旧客户端提交 `retain_audio=false` 也不会降级。相同完成 token 返回既有结果。取消或失败 token 不能静默重复识别。空文件 400、超限 413、容器/MIME 错误 415、冲突/取消 409、无效模型结果 502、存储失败 503、识别超时 504；失败时不留下半成品会议。

### 在原会议中继续录音

1. 打开已完成或已导入的会议。将详情中的 `audio_generation` 和 `updated_at` 原样填入 `expected_generation` 和 `expected_updated_at`。每段生成新的 `capture_token`，通过 `/capture/resume` 申请续录。当前录音只是暂停时，继续沿用同一段，无需申请。
2. 如果服务器仍标记为 `started`，请先确认其他页面已停止录音。只有用户明确接管后才传 `recover: true`。此前未上传的声音无法通过此接口恢复。
3. 成功响应含完整 `meeting` 和 `duplicate`。新段将 `audio_generation` 加一，原有记录和文件不变。若未收到确认，在本段结束前可原样重发同一请求，返回 `duplicate: true`，不会再创建一段。
4. 保存时使用最新返回的版本。已有会议的 PUT 请求带 `If-Match: *` 和上述两个预期值，采集时另带当前 `capture_token`。提交完整的累计时长和转写，保留已有手工内容。保留录音时先用新代次作为 `generation` 上传本段，再调用 `/capture/finish`。每段可上传一个原音，重试沿用本段的 `upload_token`。
5. 清空全部音频时，将两个预期值放入 DELETE 查询参数。续录或清空后，缺失或过期的代次、错误的录音标识及旧导入取消请求返回 409。遇到版本冲突应重读详情。已删除的记录收到条件 PUT 时返回 412。

## 文本处理 {#text}

| 方法与路径 | 请求关键字段 | 返回 |
| --- | --- | --- |
| `POST /api/meeting-title` | `transcript`，可选 `model` | `title`、`model` |
| `POST /api/meeting-notes/polish` | `transcript`、可选 `instruction`/`model` | `content`、`model` |
| `POST /api/meeting-notes/revise/stream` | `transcript`、`current_summary`、`instruction`、可选 `messages`/`model` | SSE：`meta`、`delta`、`done` 或 `error` |

纪要修改流的 `delta.text` 使用画布/回复分隔标记；消费者必须等待明确 `done`，不能把连接断开当成完成。失败时保留当前正文。

## 会中助手内部 beta {#copilot}

网页入口已下线，`GET /copilot` 固定返回 404。以下仅是保留的内部 beta API；在隔离实验实例显式设置 `CHATVOICE_COPILOT_ENABLED=1` 后可测试，不会恢复正式网页导航：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /copilot` | 网页入口已退场，始终返回 404 |
| `GET /api/copilot/status` | 启用状态、材料限制、后台准备策略 |
| `GET /api/copilot/materials` | 当前账号材料列表 |
| `POST /api/copilot/materials` | multipart `file`；支持 TXT/MD/PDF/DOCX，需 CSRF |
| `DELETE /api/copilot/materials/{id}` | 删除自己的材料，需 CSRF |
| `POST /api/copilot/answer/stream` | SSE 快速回答，需 CSRF |
| `POST /api/copilot/prepare` | 可选后台准备；未启用自动准备时返回 409 |

材料文件限制为 2 MiB，multipart 解析前检查声明/实际正文长度；回答和准备 JSON 正文在解析前限制为 1 MiB。PDF 只接受安全限制内的基本文字与直接长度流；名称转义参与校验，复杂对象/交叉引用/Form、嵌套流、自定义解码参数、间接长度和不支持过滤器会明确拒绝。复杂文件请导出普通文字 PDF 或使用 TXT/Markdown；扫描文件不做 OCR。

回答流事件为 `meta`、`delta`、`done` 或 `error`。`meta.evidence` 是检索片段，不是外部验证引用；必须等待 `done.completion_marker == "copilot.answer.done"`。上游显式设置 `max_tokens=384`，服务端另检查输入/输出字节、事件数、60 秒截止时间与 15 秒单次读等待边界。断开、登出、会话失效、超限或截断不会产生 `done`，不能把部分输出当成完成。请求绑定 `request_id`、`transcript_revision`、`material_revision`；迟到或失效结果应由客户端丢弃。

## Markdown Todo {#todo}

生成只处理传入摘要；不会自动创建会议记录。

```http
POST /api/meeting-notes/todo
Content-Type: application/json
```

```json
{"summary":"先整理核心结论，再撰写初稿并检查引用。"}
```

返回 `content`（完整 Markdown）和 `model`。没有明确行动时可返回“暂无明确待办。”，不强行生成任务。

继续对话修改：

```http
POST /api/meeting-notes/todo/revise
Content-Type: application/json
```

```json
{
  "summary": "整理研究结果并撰写文章。",
  "current_todo": "# Todo\n- [x] 确认主题\n- [ ] 撰写初稿",
  "instruction": "把撰写初稿拆成两个步骤，保留完成状态。",
  "messages": []
}
```

返回完整 `content`、简短 `reply` 和 `model`。摘要/正文各不超过 20000 字符，修改要求不超过 2000 字符，对话最多 12 条，每条为 `role: user|assistant` 与 `text`。当前 Todo 正文由调用方通过原会议保存接口写入。

## 语音处理 {#audio}

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/audio/channels` | 语音合成页渠道目录：`default_channel` 与 `channels`；每项包含 `id`、能力、API/本地类型、提供方/模型、`voices`、`default_voice`、`selectable`、不可用 `reason` 和健康状态；不执行上游合成探测 |
| `GET /api/channels` | 读取各模型、路由和缓存状态。状态有 `available`、`connected`、`idle`、`failed`、`unverified`、`unconfigured` 和 `unintegrated`。仅查看不会发起检测 |
| `POST /api/channels/{channel_id}/probe` | 需要网页登录和 `X-CSRF-Token`。仅限已配置的渠道，工作台检测限管理员。若 `probe_requires_confirmation` 为真，确认可能产生费用后加 `?confirm=true`。无需请求体，返回 `id` 和 `health`。每账号每渠道每分钟一次，超限返回 429 |
| `GET /api/voice-library` | 音色库：引擎、音色、每个音色 3 段试听的播放/下载地址、原始文件、时长和采样率、哪些音色能直接合成、默认音色、整包 zip 地址（`bundle_url`）；未导入时 `available: false` |
| `GET /api/clone-lab/status` | 声音克隆区对当前访问者是否可用：`configured`、`allowed`、`reason`（`login` / `role` / 空） |
| `GET/HEAD/POST /clone/{path}` | 声音克隆区（转发到回环上的克隆实验室）；仅管理员，写操作需 `X-CSRF-Token`；会话 Cookie 不转发 |
| `GET /api/voice-library/audio/{path}` | 只读试听音频（仅清单里列出的文件），支持 Range；`?download=1` 以附件下载 |
| `GET /api/asr/channels` | 当前可选识别通道 |
| `POST /api/asr` | multipart：`file`、可选 `channel`/`correct`；返回 `raw_text`、`corrected_text`、`channel`、`meta` |
| `POST /api/asr/segment` | 访客与登录用户均可通过 HTTPS 提交短段，返回 `text`、实际 `channel` 和 `fallback_reason` |
| `WS /ws/asr/stream` | 网页使用的有界 PCM16 流；不是通用云 ASR 协议 |
| `POST /api/tts` | JSON 含 `text`，可选 `channel`、`voice`、`format`（`mp3` / `wav`）和布尔值 `save` |
| `GET /api/voice-clone/status` | `voice-clone-qwen3` 的配置与健康状态。请在渠道里查看实际健康状态，`configured` 和 `ok` 只表示已配置 |
| `POST /api/voice-clone/speech` | 以 multipart 表单提交一次性 Qwen3-TTS 克隆请求，直接返回 WAV |
| `GET /api/audio-library` | 按生成时间倒序列出自己的成品 |
| `GET /api/audio-library/{id}` | 试听或下载 WAV 或 MP3 文件 |
| `DELETE /api/audio-library/{id}` | 删除自己的成品，需 `X-CSRF-Token` |
| `GET /api/realtime/models` | 实时模型选择列表，不代表生成权限 |
| `WS /ws/realtime?model={id}` | 当前 Qwen 实时语音代理 |

**手机短段识别**。先读取 `GET /api/asr/channels` 的 `stream_policy.http_segments` 和 `segment_channel`，确认自动录音路径支持本地分段。每次向 `POST /api/asr/segment?channel=auto` 发送一段非空的 16 kHz、单声道、有符号小端 PCM16 原始字节，使用 `Content-Type: application/octet-stream`。每段最多 8 秒（256,000 字节），不附加 WAV 文件头。接口不保存录音，也不创建会议。

`auto` 仅在已配置的自托管 Qwen3-ASR 回环服务和启用的 FunASR 设备中选择。可指定 `api-server`（限该回环服务）、`funasr-gpu` 或 `funasr-cpu`，显式选择失败时不会切换。响应中的 `text` 可为空字符串，未回退时 `fallback_reason` 为 `null`。请按录音顺序依次提交。每个 Web 进程最多同时处理 4 个短段推理。格式、长度或渠道无效时返回 400、413 或 415，读取超时返回 408，服务繁忙或不可用返回 503，推理超时返回 504。

从 `GET /api/audio/channels` 取得渠道 ID 与所属音色。显式提供 `channel` 时，未知渠道、非 TTS 渠道或不属于该渠道的 `voice` 返回 400；渠道未配置或未接入返回 503，不静默回退。省略 `channel` 保留原有服务端活动 TTS 配置和默认音色行为。

TTS 响应提供 `X-TTS-Channel`、`X-TTS-Provider`、`X-TTS-Model`、`X-TTS-Voice` 等元数据；调用方应核对渠道/音色与实际音频内容，而不仅是 HTTP 200。

[一次性克隆](voice-cloning.md)要求登录和 `X-CSRF-Token`。用 `multipart/form-data` 提交以下字段，每个字段最多出现一次。

| 字段 | 要求 |
| --- | --- |
| `reference_audio` | 已授权的 PCM16 WAV，3–30 秒，单声道或双声道，16–48 kHz，最大 4 MiB |
| `prompt_text` | 与参考音匹配的逐字稿，1–500 字符 |
| `text` | 需要合成的新文字，1–1000 字符 |
| `consent` | 获得声音本人授权后传 `true` |
| `save` | 可选，传 `true` 或 `false`，默认为 `false` |

两个合成入口默认只返回音频，保存成品时均需登录和 `X-CSRF-Token`。保存成功后，响应头 `X-Audio-Id` 提供成品 ID。成品保留 30 天，配额及删除规则见[我的合成音频](audio-library.md)。

旧版 `POST /api/voice-clone/jobs`（需 CSRF）和 `GET /api/voice-clone/jobs/{id}/audio` 通过登录校验后返回 410。仅管理员可通过 `GET/DELETE /api/voice-clone/jobs/{id}` 查看和清理遗留任务，删除需 CSRF。

## 音乐生成 {#music}

音乐生成接口同时提供网页会话入口（`/api/music/*`，写操作需 `X-CSRF-Token`）与 Bearer Token 入口（`/v1/music/*`，对应 `music:read`、`music:generate`、`music:write` 权限），支持自托管 ACE-Step 1.5 与显式开启的官方云 API（Google Gemini Lyria、MiniMax Music）：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /v1/music/models` · `GET /api/music/models` | 列出可用音乐模型、自托管就绪状态、是否计费及个人音乐库配额 |
| `POST /v1/music/generations` · `POST /api/music/generations` | 提交异步音乐生成任务（`mode`: `bgm`/`song`、`prompt`、`lyrics`、`model`、`duration_seconds`、`bpm`、`format`），返回 `202` 与 `job` |
| `GET /v1/music/generations/{job_id}` · `GET /api/music/generations/{job_id}` | 轮询任务进度与完成后的 `track_id` |
| `GET /v1/music/tracks` · `GET /api/music/tracks` | 列出本人已保存的立体声音乐作品 |
| `GET /v1/music/tracks/{track_id}/audio` · `GET /api/music/tracks/{track_id}/audio` | 支持 HTTP `Range 206` 拖动播放；`?download=1` 以附件下载 |
| `DELETE /v1/music/tracks/{track_id}` · `DELETE /api/music/tracks/{track_id}` | 删除自己的音乐作品并释放空间 |

## API Token 与导出 {#tokens}

[语音 API 与自有音色](speech-api.md)中，`GET /v1/voices` 需要 `voices:read`，`POST /v1/voices` 和 `DELETE /v1/voices/{id}` 需要 `voices:write`，`POST /v1/audio/speech` 需要 `speech:generate`。`GET /v1/audio` 和 `GET /v1/audio/{id}` 需要 `audio:read`，合成时保存成品或调用 `DELETE /v1/audio/{id}` 需要 `audio:write`。已有 Token 不自动扩权。

网页设置可创建和撤销 Token。也可用命令行：

```bash
chatvoice tokens create --url https://speakr.example.com --account member@example.com --password-env CHATVOICE_ACCOUNT_LOGIN --name export --expires-days 30 --scope read:meetings --json
chatvoice data meetings --url https://speakr.example.com --token-env CHATVOICE_DATA_READ --json
chatvoice data meeting MEETING_ID --url https://speakr.example.com --token-env CHATVOICE_DATA_READ --json
```

将创建结果中的一次性密钥安全提供给 `CHATVOICE_DATA_READ`；不要把它写进公共日志。`read:meetings` 对应 `/api/data/meetings[/{id}]`，`read:conversations` 对应 `/api/data/conversations[/{id}]`。Token 不能跨账号或扩大 scope。

| 状态码 | 常见含义 |
| --- | --- |
| 401 | 未登录、会话/Token 失效 |
| 403 | CSRF、权限或明确关闭的操作 |
| 404 | 记录不存在，或不属于当前用户 |
| 422 | 请求形状或长度不合法 |
| 503 | 所需模型配置不完整或能力未配置 |
| 502 | 上游失败、响应无效或模型结果不完整 |

[Python 客户端](interface-tree.md) · [排障](troubleshooting.md)
