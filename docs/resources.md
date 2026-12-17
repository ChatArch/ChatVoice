# 资源与依赖

**ChatVoice 网页可以常驻，GPU 可以按需开。** 阅读旧会议不需要模型。新录音转写需要一个可用的语音识别渠道，CPU 就能做。用系统音色朗读可以走服务商 API。用自己的参考音复刻声音，当前要启动克隆工作台和自建 Qwen3-TTS。

## 哪些资源可以关

| 功能 | 需要什么 | 资源关停后的影响 |
| --- | --- | --- |
| 网页、会议和历史作品 | Web 运行环境、可读写的 SQLite、持久化文件。账号功能还需要 ChatLogin | 推理全关也能查看会议、手动编辑文字、播放或下载仍有文件的作品。访客数据在当前浏览器 |
| 录音和导入转写 | 任选本地 FunASR CPU / GPU、外部 HTTP ASR 或已授权的火山 Agent Plan。部分文件解码和大文件处理需要 FFmpeg | 无可用识别渠道时无法产生新转写。已有文字仍可用 |
| 摘要、纪要改写和 Todo | 共用纪要文本接口，可单独配置地址、密钥和模型 | 停用该接口会影响智能生成和修改。手动整理不需要模型 |
| 自动标题 | 独立的标题文本接口或兼容配置 | 可手动改标题 |
| 系统音色朗读 | 选择火山引擎、OpenAI 兼容语音、Qwen WebSocket 或百炼 Token Plan。部分音频转换和校验需要 FFmpeg | 该渠道不可用时无法用它生成新音频。关掉克隆 GPU 不影响外部 TTS |
| 一次性声音复刻 | 登录、已授权的 3–30 秒参考 WAV 和逐字稿、同机克隆工作台、自建 Qwen3-TTS 推理服务 | 工作台或推理服务关闭后无法生成。不会自动改走付费 TTS |
| 已登记音色配音 | 自建音色按模型使用 Qwen3-TTS 或部分预置音色支持的 CosyVoice3。配置好的云舟系统音色直接走火山引擎 | 只影响依赖停机服务的音色。见[配音 API](speech-api.md) |
| 实时语音对话 | 百炼 Token Plan WebSocket 和实时模型使用权限 | 无此权限仍能单独转写或使用其他合成渠道 |
| 会中助手 | 内部测试功能，默认关闭。快答需要独立纪要文本接口 | 关闭不影响常规会议功能 |

网页安装项 `[web]` 不包含本地 FunASR、PyTorch 和 CUDA。SQLite 记录会议及音频索引，备份还要包括[实际音频文件](recording-storage.md)。试听样本、历史作品和新合成分别依赖各自资源，能试听并不代表能生成。

## 给常驻 Web 选择转写方式

### 只用本机 CPU 转写

在服务端 [ChatEnv 配置](configuration.md#chatenv)中设置以下三项。另为 **Web 进程** 设置 `CUDA_VISIBLE_DEVICES=-1`。这个进程变量无需传给独立的 GPU 推理服务。

```dotenv
CHATVOICE_LOCAL_ASR_DEVICES=cpu
CHATVOICE_ASR_CHANNEL=funasr-cpu
CHATVOICE_ASR_PREWARM=0
```

另装 CPU 版 PyTorch、FunASR 及其依赖，准备模型文件或允许首次下载。关闭预热后，首次转写仍会加载模型，占用 CPU 和内存，首次响应会慢一些。

- `CHATVOICE_LOCAL_ASR_DEVICES` 限制 Web 可以使用的本地识别设备。兼容默认值为 `cpu,gpu`，也可选 `cpu`、`gpu` 或 `none`。禁用的本地渠道从列表和自动路由中移除，直接请求也会被拒绝。
- `CHATVOICE_ASR_CHANNEL` 是初始选择，用户可以在网页改选并保存浏览器偏好。`CHATVOICE_ASR_PREWARM=0` 只控制启动预热。
- `auto` 依次尝试已获许可的火山 Agent Plan、已配置的 HTTP ASR、允许的本地 GPU 和 CPU，跳过不可用渠道。固定渠道失败后直接报错。豆包网页实验渠道需手动选择，测试通道不产生真实转写。

**本地设备限制只管本地识别。** 即使只启用 CPU，选择外部识别渠道仍会发送音频。若要求音频留在本机，使用固定本地渠道，同时检查其他可选渠道和网络访问策略。

### 把推理移到独立服务

Web 只转发音频时可用以下设置。`CHATVOICE_ASR_API_URL` 需要完整转写地址，服务接收 multipart `file` 并返回含 `text` 的 JSON。需要 Bearer 认证时另配 `CHATVOICE_ASR_API_KEY`。

```dotenv
CHATVOICE_LOCAL_ASR_DEVICES=none
CHATVOICE_ASR_CHANNEL=api-server
CHATVOICE_ASR_API_URL=https://asr.example.com/transcribe
CHATVOICE_ASR_PREWARM=0
```

只查阅已有内容时，改为 `CHATVOICE_ASR_CHANNEL=auto`，留空 HTTP ASR 地址并关闭 Agent Plan 用户音频许可。此时 `none` 下没有自动识别渠道，自动转写返回 HTTP 503，网页仍可使用。此设置不影响独立的 TTS 和克隆服务。

## 哪些功能需要 API 密钥

| 服务端用途 | 配置入口 |
| --- | --- |
| 本地 FunASR | 识别本身无需供应商 API 密钥。模型首次下载可能需要网络 |
| 火山 Agent Plan 转写 | 独立 `CHATVOICE_ASR_PLAN_API_KEY`。确认套餐、音频处理许可和计费条件后再开启 `CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED` |
| 纪要和标题 | 分别配置 `CHATVOICE_MEETING_NOTES_` 和 `CHATVOICE_MEETING_TITLE_` 前缀下的 `API_BASE`、`API_KEY`、`MODEL`。旧部署还可使用[文本模型兼容渠道](text-models.md) |
| 系统音色 | 独立 `CHATVOICE_TTS_API_KEY` 配合[协议、地址、模型和音色](tts-models.md)。百炼 Token Plan 兼容渠道与实时语音使用 `CHATVOICE_OPENAI_API_KEY` |
| 自建克隆 | ChatVoice 使用同机回环 HTTP 地址 `CHATVOICE_CLONE_LAB_URL` 和受信任的 HTTPS 来源 `CHATVOICE_CLONE_LAB_ORIGIN`，后者默认沿用 `CHATVOICE_PUBLIC_ORIGIN`。自建 Qwen3-TTS 一次性复刻无需云端 TTS 密钥 |

管理员或所有者可在 [`/clone` 工作台](voice-cloning.md)管理样本和方案。登录用户可使用一次性复刻。工作台里若选择其他供应商，还需按平台配置凭据。`CHATVOICE_VOICECLONE_URL` 只用于旧 IndexTTS 任务查询与清理。

供应商密钥由服务端管理。网页使用登录会话，程序调用 `/v1/audio/speech` 使用具有 `speech:generate` 权限的 ChatVoice 个人 Token。外部渠道会收到对应的音频或文字，并可能消耗额度。

## 如何核对实际状态

1. 打开 **设置 → 模型渠道** 或查看 `GET /api/channels`，核对已配置的渠道与最近调用结果。`GET /api/heartbeat` 顶层 `ok` 反映网页和存储状态，另看 `asr.status` 和 `asr.prewarm_status`。
2. 查看 `GET /api/asr/channels` 的 `local_devices`、`channels` 和 `routing.actual`。`GET /api/asr/health` 读取配置和缓存。没有自动路由时，`actual` 为 `null`，`fallback_reason` 为 `unavailable`。
3. 若要验证本地 CPU，固定选择 **本地 CPU**，用一段有权处理的短音频测试。核对实际渠道为 `funasr-cpu`，并听读比对转写内容。此操作会加载 CPU 模型。
4. `GET /api/audio/channels` 可查音色。`GET /api/voice-clone/status` 和 `GET /api/clone-lab/status` 只反映接入配置或访问权限。实际合成还要检查所选后端的运行状态，在允许使用相应资源时生成并试听一段短音频。

## 潮汕话合成（可选）

在 **语音合成 → 潮汕话** 中，文读适合照稿朗读，口语适合日常对话。先用一两句短句试听。口语模式只替换部分常见词，地名、多音字和变调仍需听校。每次最多 100 字，可下载 WAV 或选择保存到「我的作品」。

管理员将 `CHATVOICE_TEOREAD_OWNER_ID` 设为获授权账号的固定 ID，将 `CHATVOICE_TEOREAD_SOCKET` 设为同机私有 Unix 套接字的绝对路径。缺少配置、套接字或账号不匹配时不显示入口。Web 只向该套接字发送 `POST /synthesize`，JSON 字段为 `text` 和 `mode`（`literary` 或 `colloquial`），要求返回带 Content-Length 的 PCM16 WAV。参考音由独立服务保管。停用后不切换到云端，也不影响转写。

[潮读 TeoRead TTS by Joshua](https://huggingface.co/Joshlabsapp/TeoRead-TTS) · [www.askbible.me](https://www.askbible.me) · God is love。软件包不附带权重和参考音。请遵守[上游许可](https://huggingface.co/Joshlabsapp/TeoRead-TTS/blob/main/LICENSE.md)，限非商业使用，宗教用途仅限基督教会，发布音频时注明「由 TeoRead TTS 合成」。
