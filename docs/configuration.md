# 配置参考

先看[资源与依赖](resources.md)，选择 CPU 转写、独立推理服务或只使用网页。以下字段以 `ChatVoiceConfig` 为准。请在服务端 ChatEnv 保存密钥，页面仅显示脱敏状态。

| 要启用的能力 | 主要设置 | 详细说明 |
| --- | --- | --- |
| 录音转写 | ASR 通道、模型运行环境或 HTTP 地址 | [网页使用](web-guide.md#recording) |
| 摘要、纪要改写、Todo | 纪要接口地址、密钥、模型 | [文本模型](text-models.md) |
| 自动标题 | 标题接口地址、密钥、模型 | [文本模型](text-models.md) |
| 系统音色 | TTS 协议、地址、密钥、模型、音色 | [语音合成](tts-models.md) |
| 一次性声音复刻 | 同机克隆实验室地址、HTTPS 来源、Qwen3-TTS 模型 | [声音复刻](voice-cloning.md) |
| 实时对话 | 兼容语音配置与有效模型权限 | [网页使用](web-guide.md#realtime) |
| 会中助手内部 beta | 默认关闭；无网页入口 | [内部 beta 边界](web-guide.md#copilot) |

## 使用 ChatEnv {#chatenv}

先安装 ChatVoice，ChatEnv 才能发现它的配置类型。当前存储域为 `ChatVoice`，命令别名为 `chatvoice`；不要另建大小写不同的存储域。

```bash
chatenv status
chatenv init -t chatvoice -I
chatenv paste --stdin --profile speakr --yes
```

最后一条命令从标准输入接收 `KEY=VALUE` 文本。粘贴配置后结束输入，再激活同名配置：

```bash
chatenv use speakr -t chatvoice -I
chatenv test -t chatvoice -I
```

自检会真实调用已配置的文本/TTS 后端，可能消耗额度。服务需重新加载后才能使用新的启动期配置。ChatEnv 不会自动替其他进程导出环境变量；路径、命令行密码和读取 Token 等进程变量仍需由调用者提供。

## 独立文本模型 {#text}

| 字段 | 含义与要求 |
| --- | --- |
| `CHATVOICE_MEETING_NOTES_API_BASE` | OpenAI-compatible 根地址，程序追加 `/chat/completions` |
| `CHATVOICE_MEETING_NOTES_API_KEY` | 纪要专用密钥，敏感 |
| `CHATVOICE_MEETING_NOTES_MODEL` | 纪要模型标识；同时用于摘要、对话改写和 Todo |
| `CHATVOICE_MEETING_TITLE_API_BASE` | 标题专用根地址 |
| `CHATVOICE_MEETING_TITLE_API_KEY` | 标题专用密钥，敏感 |
| `CHATVOICE_MEETING_TITLE_MODEL` | 标题模型标识 |

填写某用途的独立地址或密钥时，该用途的地址、密钥、模型必须齐全。两用途可以显式填写相同的服务值，但不会互相借用缺失字段。Todo 不需要新增模型配置。会中助手快速回答也复用纪要模型；缺失时返回 503，不借用语音、标题或浏览器提供的任意模型设置。

```dotenv
CHATVOICE_MEETING_NOTES_API_BASE=https://model.example.com/v1
CHATVOICE_MEETING_NOTES_API_KEY=[REDACTED]
CHATVOICE_MEETING_NOTES_MODEL=notes-model
CHATVOICE_MEETING_TITLE_API_BASE=https://model.example.com/v1
CHATVOICE_MEETING_TITLE_API_KEY=[REDACTED]
CHATVOICE_MEETING_TITLE_MODEL=title-model
```

示例地址、密钥与模型名都是占位值，应替换为已获授权服务的真实设置。

## 会中助手内部 beta {#copilot}

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `CHATVOICE_COPILOT_ENABLED` | `0` | 仅供隔离实例启用内部 beta `/api/copilot/*`；不恢复网页导航，`/copilot` 始终 404 |
| `CHATVOICE_COPILOT_AUTO_PREPARE` | `0` | 允许后台准备草稿；默认关闭，手动 Submit 始终可用 |
| `CHATVOICE_COPILOT_THINKING_MODE` | `provider-default` | 快答思考策略：`provider-default` 不增加厂家字段；`ark-disabled` 仅对本次 Copilot 请求发送火山方舟 `thinking.type=disabled`；其他值拒绝启动请求 |
| `CHATVOICE_ENV_PROFILE` | 空 | 加载指定 ChatEnv ChatVoice profile，不修改全局 active profile；缺失不会回退 active profile |
| `CHATVOICE_PUBLIC_ORIGIN` | `http://127.0.0.1:18087` | 用户管理使用的受信任固定公网 origin，例如 `https://voice.example.invalid`；只允许 scheme/host/port，不含凭据、path、query 或 fragment，绝不从请求 Host 推导 |

材料上传支持 TXT、Markdown、基本文字 PDF、DOCX；不支持 URL 抓取。材料文件精确限制为 2 MiB，multipart 解析前同时限制声明长度和分块正文；回答/准备的 JSON 正文在解析前限制为 1 MiB。认证、CSRF 与预览开关在材料表单解析前检查。

PDF 使用 `pypdf>=6.19,<7.0`，先验证直接长度流、名称转义和解码上限，再提取文字。无过滤、Flate、ASCII85、ASCIIHex、RunLength 流可在限制内读取；间接长度、嵌套流、压缩对象/交叉引用流、Form 引用、自定义解码参数和不支持的图像/加密/LZW 过滤会明确拒绝。复杂文件请重新导出普通文字 PDF，或改用 TXT/Markdown；无文字的扫描 PDF 不做 OCR。

快速回答是预览功能：上游请求显式设置 `max_tokens=384`，并检查 SSE 行/事件/总字节、事件数、输出长度、60 秒截止时间与 15 秒单次读等待边界。token 参数不是费用保证；断开、退出账号或会话失效会在协作读边界停止、关闭响应，且不会返回 `done`。部分输出不是完成结果，已消耗的上游额度不会被取消操作撤销。材料与回答按账号隔离，写操作继续使用 Cookie + CSRF。

## ASR {#asr}

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `CHATVOICE_ASR_CHANNEL` | `auto` | 服务端初始偏好；可选 `auto`、`volcengine-plan`、`doubao-web`（实验）、`api-server`、`funasr-gpu`、`funasr-cpu`、`stub-local` |
| `CHATVOICE_LOCAL_ASR_DEVICES` | `cpu,gpu` | Web 允许的本地 FunASR 设备，可选 `cpu,gpu`、`cpu`、`gpu`、`none`。禁用的设备不参与手动或自动识别。外部渠道独立配置 |
| `CHATVOICE_ASR_PLAN_TRANSPORT` | `volcengine-ws` | Agent Plan 原生双向 WebSocket 协议；仅允许此值 |
| `CHATVOICE_ASR_PLAN_BASE` | 官方 Agent Plan ASR WS 地址 | 仅允许官方 `/api/v3/plan/sauc/bigmodel_async` 入口，不跟随重定向 |
| `CHATVOICE_ASR_PLAN_API_KEY` | 空 | 独立的 Agent Plan ASR 密钥，不借用 TTS、文本或 HTTP ASR 密钥 |
| `CHATVOICE_ASR_PLAN_MODEL` | `bigmodel` | 协议请求中的模型名 |
| `CHATVOICE_ASR_PLAN_RESOURCE_ID` | `volc.seedasr.sauc.duration` | Agent Plan 资源标识，与模型名分离 |
| `CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED` | `0` | 确认当前套餐有效、已开启 ASR 套餐抵扣、允许此服务处理用户音频且未开启超额后付费后，才设为 `1` |
| `CHATVOICE_ASR_API_URL` | 空 | `api-server` 的完整转写地址 |
| `CHATVOICE_ASR_API_ENGINE` | 空 | 自托管 Qwen3-ASR 使用 `qwen3-asr` 和 `http://127.0.0.1:<port>/asr`。检测只读取同端口的 `GET /healthz`，响应需含布尔值 `ready`。其他 HTTP 服务留空 |
| `CHATVOICE_ASR_API_KEY` | 空 | 可选 Bearer 密钥，敏感；按 ASR 服务要求配置 |
| `CHATVOICE_ASR_PREWARM` | `1` | 启动时预热选中的本地 FunASR 渠道。`0` 表示按需加载。预热失败时网页仍可启动 |
| `CHATVOICE_FUNASR_ALLOW_SUBPROCESS_WORKER` | `0` | 调试兼容开关；允许短命子进程反复加载模型，不建议生产启用 |

本地 FunASR 还读取进程变量 `FUNASR_MODEL`（默认 `iic/SenseVoiceSmall`）和 `FUNASR_GPU_DEVICE`（默认 `cuda:0`）。它们不是当前 ChatEnv 类型中的字段。CPU 通道使用 CPU；GPU 通道需要匹配的 PyTorch/CUDA/FunASR 环境。`stub-local` 不是真实识别。

自动模式依次尝试火山 Agent Plan、已配置的 HTTP ASR、已启用的 FunASR GPU 和 CPU。Agent Plan 需配置完整、允许处理用户音频且未处于失败退避期。自动模式跳过不可用渠道，也不会选用豆包网页或测试通道。无可用渠道时，自动转写返回 HTTP 503。固定渠道失败会直接报错。

公开 `GET /api/asr/health` 只读缓存与配置；登录、带 CSRF 且许可开关已启用的 `POST /api/asr/health/probe` 有每账号限频和 8 秒截止时间，会发送合成静音。有效终止推理回执只证明功能/权益，不能证明真实语音识别质量；真实识别成功才会标记语音已验证。状态区分未知、健康、不可用与过期。生产使用前还需单独确认个人套餐在多用户服务中的供应商许可。

## 系统语音合成 {#tts}

分轮对话可用 `CHATVOICE_TURN_CHAT_ENABLED=1` 开启，默认关闭。该功能需要登录和 `crs-responses` 纪要渠道。将自动识别配置为本机 Qwen3-ASR 或 FunASR，关闭外部识别。分轮对话拒绝向其他识别渠道发送语音。文字回答使用已配置的 CRS 模型，每个账号一次一个请求，每分钟最多 10 次。

可选的 `CHATVOICE_KOKORO_PYTHON` 指向独立运行环境中 `venv/bin/python` 的绝对路径。设置后，网页和未指定渠道的 `POST /api/tts` 默认选本地 `tts-kokoro`，失败时不会把文字转发到云端。显式选择其他渠道仍按原渠道处理。留空沿用原有合成配置。该项不改变 `/v1/audio/speech` 的模型选择。

运行环境需要 `kokoro-onnx`、`onnxruntime`、带中文支持的 `misaki` 和支持 MP3 的 `soundfile`。在与 `venv/` 同级的 `models/kokoro-1.1-zh/` 中放置 `kokoro-v1.1-zh.onnx`、`voices-v1.1-zh.bin`、`config.json`。服务不会自动下载模型。六种中文预设音色支持 WAV 与 MP3，单次最多 80 字。每个 Web 进程同时仅运行一个合成子进程，使用两个 CPU 推理线程，50 秒超时。子进程通过管道读写正文和音频，生成结束后退出。未勾选保存时，合成结果不会写入作品库。

| 字段 | 用途 |
| --- | --- |
| `CHATVOICE_TTS_API_TYPE` | 当前支持 `openai`、`volcengine`、`qwen` |
| `CHATVOICE_TTS_API_BASE` | HTTP 根地址；Qwen 为完整 `ws/wss` 地址 |
| `CHATVOICE_TTS_API_KEY` | 独立 TTS 密钥，敏感 |
| `CHATVOICE_TTS_MODEL` | 模型标识 |
| `CHATVOICE_TTS_RESOURCE_ID` | Volcengine 所需资源标识；不等同于模型名 |
| `CHATVOICE_TTS_VOICES` | JSON 音色列表，每项含 `id`、`label`。网页合并同一渠道和模型可用的音色库条目，优先用库中可用的默认音色，否则用配置首项 |

任何独立 TTS 字段非空都会启用完整性校验。`openai` / `qwen` 不要求资源标识，其他必要字段不能缺。Qwen 保留 `sk-sp` 密钥限制；这个限制不应用于其他协议。[查看配置示例与协议路径](tts-models.md)。

## 音乐生成 {#music}

音乐生成模块独立于语音合成，保留立体声 44.1 kHz 输出（MP3 / WAV / FLAC），采用异步任务队列与独立音乐库。支持内网自托管开源模型（ACE-Step 1.5）与显式开启的官方云音乐 API（Google Gemini Lyria、MiniMax Music），绝不因自托管停机而静默回退到收费渠道。

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `CHATVOICE_MUSIC_ACESTEP_URL` | 空 | 自托管 ACE-Step 1.5 API 服务的回环 HTTP 地址（例如 `http://127.0.0.1:18193`） |
| `CHATVOICE_MUSIC_ACESTEP_API_KEY` | 空 | 回环 ACE-Step 服务的 Bearer 密钥，敏感 |
| `CHATVOICE_MUSIC_ACESTEP_MODEL` | `acestep-v15-turbo` | 自托管默认 DiT 模型名 |
| `CHATVOICE_MUSIC_GEMINI_BASE` | `https://generativelanguage.googleapis.com` | Google Gemini Interactions API (`v1beta`) 的 HTTPS 根地址 |
| `CHATVOICE_MUSIC_GEMINI_API_KEY` | 空 | 独立用于 Google Lyria（`lyria-4` / `lyria-3.5` / `lyria-3-clip-preview`）的付费层密钥，敏感 |
| `CHATVOICE_MUSIC_GEMINI_ALLOWED` | `0` | 确认已启用付费层计费授权后才设为 `1` |
| `CHATVOICE_MUSIC_MINIMAX_BASE` | `https://api.minimaxi.com` | 官方 MiniMax Music API 的 HTTPS 根地址 |
| `CHATVOICE_MUSIC_MINIMAX_API_KEY` | 空 | 独立用于 MiniMax Music 的密钥，敏感 |
| `CHATVOICE_MUSIC_MINIMAX_MODEL` | `music-2.5+` | MiniMax 音乐模型标识（如 `music-2.5+` 或 `minimax-music-v3.0`） |
| `CHATVOICE_MUSIC_MINIMAX_ALLOWED` | `0` | 确认已授权 MiniMax 付费音乐接口后才设为 `1` |
| `CHATVOICE_MUSIC_CONCURRENCY` | `1` | 同一账号同时进行中的音乐生成任务数，1–8 |
| `CHATVOICE_MUSIC_PER_HOUR` | `20` | 同一账号每小时可提交的音乐生成任务数，1–240 |

## 声音复刻与运行目录 {#runtime}

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `CHATVOICE_VOICECLONE_URL` | 空 | 选填，仅用于管理员查看和清理旧 IndexTTS 任务 |
| `CHATVOICE_TEOREAD_OWNER_ID` | 空 | 仅此账号 ID 可使用独立潮读服务的个人音色。不能填显示名 |
| `CHATVOICE_TEOREAD_SOCKET` | 空 | 受保护的 Unix 套接字绝对路径，和账号 ID 同时设置后启用。详见[潮汕话合成](resources.md) |
| `CHATVOICE_CLONE_LAB_URL` | 空 | 一次性 Qwen3-TTS 和管理员工作台共用的实验室回环 HTTP 地址，须带端口，例如 `http://127.0.0.1:18189`。留空会停用这两个入口 |
| `CHATVOICE_CLONE_LAB_ORIGIN` | 同 `CHATVOICE_PUBLIC_ORIGIN` | 实验室配置里登记的站点 origin（它只接受精确的 https origin） |
| `CHATVOICE_VOICECLONE_TIMEOUT_SECONDS` | `180` | 旧任务查询与清理的超时秒数 |
| `CHATVOICE_SPEECH_CONCURRENCY` | `1` | 同一账号同时进行的合成数，1–16 |
| `CHATVOICE_SPEECH_PER_MINUTE` | `6` | 同一账号每分钟可发起的合成数，1–600 |
| `CHATVOICE_SPEECH_ACCOUNT_LIMITS` | 空 | 按账号名单独放宽合成额度的 JSON 对象，例如 `{"alice": {"concurrency": 4, "per_minute": 30}}`；缺省的键沿用上面两项。值不合法时服务拒绝启动 |
| `CHATVOICE_HOME` | `$CHATARCH_HOME/chatvoice` 或 `~/.chatarch/chatvoice` | 运行根目录；为 CLI 和服务启动器设置进程环境覆盖 |
| `CHATVOICE_SQLITE_PATH` | 运行根目录下 `data/meetings.sqlite3` | 显式 SQLite 路径；用进程环境统一账号命令与 Web 服务 |
| `CHATVOICE_REALTIME_MODELS` | 空 | 逗号分隔的实时模型允许列表；仍须符合后端支持范围和使用权限 |

共享的 `CHATARCH_HOME` 由 ChatEnv 提供。路径解析、旧路径别名和备份方法见[运行目录](runtime-layout.md)。

## 遗留部署兼容字段 {#legacy}

这些字段仍在发布包中，但新文本/TTS 部署优先使用上面的独立配置，不必为了 Todo 设置它们。

| 字段 | 兼容用途 |
| --- | --- |
| `CHATVOICE_OPENAI_API_BASE` | 原有语音账户的 HTTP 根地址；默认 Token Plan compatible-mode 地址 |
| `CHATVOICE_OPENAI_API_KEY` | 原有系统 TTS / 实时语音密钥，敏感，要求 `sk-sp` |
| `CHATVOICE_OPENAI_API_MODEL` | 未配置独立文本接口时的旧默认文本模型，默认 `qwen3.7-plus` |
| `CHATVOICE_MEETING_NOTES_PROVIDER` | 旧纪要后端选择，默认 `token-plan-chat-completions` |
| `CHATVOICE_MEETING_TITLE_PROVIDER` | 标题后端选择，默认 `token-plan-chat-completions` |
| `CHATVOICE_MEETING_NOTES_CRS_PROFILE` | 仅显式选择 CRS 的用途读取此 ChatEnv OpenAI 配置 |
| `CHATVOICE_MEETING_NOTES_CRS_API_BASE` | 旧纪要后端的显式地址覆盖 |
| `CHATVOICE_MEETING_NOTES_CRS_API_KEY` | 旧纪要后端的显式密钥覆盖，敏感 |
| `CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS` | 留空时沿用系统代理策略。若路径 MTU 导致大请求失败，且允许直连，可填 536–1460 字节。仅对受信任的 CRS 主机 HTTPS 443 直连生效，保留证书与主机名校验 |

已有 CRS 的部署可分别将纪要和标题的 `PROVIDER` 设为 `crs-responses` 或 `crs-chat-completions`。两者共用受信任的 HTTPS 入口和 CRS 凭据，模型可通过各自的 `MODEL` 指定。纪要、改写和待办共用纪要设置。标题需单独选择 CRS。

显式独立文本配置优先，配置不完整时返回错误，不借用这些兼容字段。套餐额度、接口协议与账户权限是不同概念；不要用更换按量入口来掩盖套餐耗尽。
