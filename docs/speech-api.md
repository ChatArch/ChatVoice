# 语音 API 与自有音色

用一个带权限的 API Token，将文字转换为 WAV 或 MP3。自建 Qwen3-TTS、CosyVoice 和已配置的系统音色共用同一入口；选择哪个音色和模型，就调用哪个后端，不会在失败后自动转到收费服务。

## 创建 Token

登录 Voice，打开设置中的 **API Token**。填写便于识别的用途和到期时间，按需要勾选：

| 权限 | 用途 |
| --- | --- |
| `voices:read` | 列出当前账号可使用的音色 |
| `speech:generate` | 用可访问的音色生成语音 |
| `voices:write` | 保存、删除自己的音色参考 |
| `audio:read` | 列出、试听与下载本账号保存的合成音频 |
| `audio:write` | 保存或删除本账号的合成音频 |
| `read:meetings` / `read:conversations` | 原有记录导出，与语音权限独立 |

一般客户端只需前两项。已有 Token 不自动增加权限；需要新用途时创建新 Token。完整 Token 只在创建时显示一次，保存到客户端的凭据系统，服务端保存其哈希。不要把它放进前端代码、网页 URL、Git 或分享的终端截图。遗失时撤销后重新创建。

Token 继承所属账号的权限与状态。撤销、过期或账号停用后不能继续调用。账号之间不能互相使用私人音色。`/v1/*` 接口需要 Bearer Token。

## 命令行合成

客户端安装 `ChatVoice==0.7.0`。将 `VOICE_BASE_URL` 指向可信的服务根地址，通过凭据系统注入 `VOICE_API_TOKEN`。也可以用 `--url` 指定地址，用 `--token-env` 指定其他环境变量的名称。远端只接受 HTTPS，本机回环允许 HTTP，默认地址为 `http://127.0.0.1:18087`。客户端拒绝重定向。

```bash
chatvoice speech voices --json
chatvoice speech gen "欢迎收听" --voice VOICE_ID --out welcome.wav --json
```

将 `VOICE_ID` 替换成音色列表中的 ID。预览不会联网或写文件。确认模型可能产生的费用后，追加 `--submit` 执行一次合成。输出文件需位于已有目录，扩展名为 `.wav` 或 `.mp3`，已有文件不会被覆盖。把正文参数改为 `-` 可读取标准输入。可用 `--model` 指定音色支持的模型，或用 `--save` 同步保存到账号作品库，后者需要 `audio:write`。若请求超时，请先确认服务端状态再重试。

### 注册个人音色，生成日语旁白

准备授权录音和逐字稿。以下命令默认只在本机校验，适合先检查文件。用 `--prompt-text -` 从标准输入读取逐字稿，避免将内容写进命令历史。

```bash
chatvoice speech register --name "旁白" --reference narration.wav --prompt-text - < transcript.txt
chatvoice speech gen "今日はいい天気ですね。" --voice VOICE_ID --language ja --out narration-ja.wav
chatvoice speech delete VOICE_ID
```

1. 先运行第一条。核实授权后，在 `< transcript.txt` 之前加上 `--consent --submit` 提交注册，记下返回的 `id`。
2. 将第二条中的 `VOICE_ID` 替换为该 ID，加上 `--submit` 生成日语音频。每段旁白都可沿用此 ID。
3. 需要清理音色时，将第三条中的占位符替换为同一个 ID，核对后再加 `--submit` 删除。注册和删除都需要 `voices:write`。

## 选择朗读语言

Qwen3-TTS 接受 `POST /v1/audio/speech` 的可选字段 `language`。例如 `{"input":"おはようございます。","voice":"VOICE_ID","language":"ja"}`。输入应为目标语言的文字，服务不会翻译。逐字稿始终与参考录音一致。

可选代码为 `zh` 中文、`ja` 日语、`en` 英语、`ko` 韩语、`de` 德语、`fr` 法语、`ru` 俄语、`pt` 葡萄牙语、`es` 西班牙语、`it` 意大利语及 `auto` 自动识别。省略字段会沿用后端默认值。CosyVoice 和系统音色请省略此字段。未知代码或不匹配的模型会返回 400。若实验室目录未声明支持指定语种，服务返回 503 和 `language_unavailable`，不会提交合成。

## 从文字生成音频

下面以 `VOICE_BASE_URL` 表示你的 Voice HTTPS 根地址。示例凭据从环境变量读取；在长期脚本中应由 ChatEnv、系统钥匙串或应用的秘密管理器注入。

```bash
export VOICE_BASE_URL='https://voice.example.com'
# VOICE_API_TOKEN 由本机凭据系统提供，不在示例中填写真实值。

curl --fail-with-body "$VOICE_BASE_URL/v1/voices" \
  -H "Authorization: Bearer $VOICE_API_TOKEN"
```

从结果中选择 `id`。管理员已配置的 **Rex QR-07** 使用固定 ID `rex-qr-07`，默认模型为 `qwen3-tts`。它不是所有部署或所有账号的公共音色；以当前 Token 的音色列表为准。自定义音色使用注册接口返回的 ID。

```python
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

base = os.environ["VOICE_BASE_URL"].rstrip("/")
token = os.environ["VOICE_API_TOKEN"]
payload = {
    "input": "你好，这段语音通过我自己的 Voice 服务生成。",
    "voice": "rex-qr-07",
    "model": "qwen3-tts",
    "response_format": "wav",
}
request = Request(
    base + "/v1/audio/speech",
    data=json.dumps(payload).encode(),
    headers={"Authorization": "Bearer " + token,
             "Content-Type": "application/json"},
)
output = Path("voice-demo.wav")
if output.exists():
    raise FileExistsError(output)
with urlopen(request, timeout=180) as response:
    audio = response.read()
    if response.headers.get_content_type() != "audio/wav":
        raise ValueError("服务没有返回 WAV")
    print("实际音色：", response.headers.get("X-TTS-Voice"))
    print("实际模型：", response.headers.get("X-TTS-Model"))
with output.open("xb") as stream:
    stream.write(audio)
```

`model` 可省略，此时采用所选音色的默认模型；显式模型必须是该音色支持的组合。`response_format` 为 `wav` 或 `mp3`，默认 WAV。自建模型先生成原始 WAV，MP3 由服务端转换。接口返回音频二进制，不是 Base64 JSON，也不是事件流。

响应的 `X-TTS-Provider`、`X-TTS-Model`、`X-TTS-Voice` 说明实际后端和固定音色 ID。请求模型可以是简写，响应模型可能是完整 checkpoint 名称。当前为一次请求返回完整音频，不提供流式语音。

## 保存本次生成的音频

默认只返回音频。需要在本账号保留 **30 天**时，向请求中加入 JSON 布尔字段 `"save": true`。Token 需要同时拥有 `speech:generate` 和 `audio:write` 权限。响应仍返回音频，新增的 `X-Audio-Id` 响应头给出成品 ID。查阅[我的合成音频](audio-library.md)了解读取、配额与删除方式。

## 接入自己的音色

准备本人或已获授权的参考录音：**3–30 秒、PCM16 WAV、单声道或双声道、16–48 kHz、最大 4 MiB**。参考文字必须与录音内容对应，长度为 1–500 字符。干净、连续的人声更适合作为参考。

使用带 `voices:write` 的 Token 注册一次，之后只需传返回的 ID，无需每次上传录音：

```python
import base64
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

body = {
    "name": "我的旁白音色",
    "model": "qwen3-tts",
    "reference_audio_base64": base64.b64encode(
        Path("my-reference.wav").read_bytes()).decode(),
    "prompt_text": "这里填写这段参考录音实际说出的完整文字。",
    "consent": True,
}
request = Request(
    os.environ["VOICE_BASE_URL"].rstrip("/") + "/v1/voices",
    data=json.dumps(body).encode(),
    headers={"Authorization": "Bearer " + os.environ["VOICE_API_TOKEN"],
             "Content-Type": "application/json"},
)
with urlopen(request, timeout=30) as response:
    print(json.load(response))  # 保存返回的音色 ID
```

将返回的 `id` 用作生成请求的 `voice`。默认每个账号最多保存 8 个音色、合计 32 MiB 参考音频。自己的参考录音和文字存储在服务端私有运行目录，归属于注册账号；其他账号不能列出、生成或删除它。Token 撤销不自动删除音色，可换用同一账号的新 Token。

用带 `voices:write` 的 Token 调用 `DELETE /v1/voices/{id}` 删除自己的参考音和逐字稿。服务内建音色不可通过该接口删除。已有成品与下载副本独立保留，不需要的成品请另行调用 `DELETE /v1/audio/{id}` 删除。

网页[一次性克隆](voice-cloning.md)仅在本次合成中使用参考音和逐字稿。选择保存成品也不会注册音色，成品元数据中的临时 `voice` ID 无法再次用于合成。

### 网页「我的音色」

网页、CLI 和 API 共用同一账号下的个人音色。以下网页接口需要登录会话，所有写操作都需要 `X-CSRF-Token`。即使持有 `voices:read`，仅凭 Bearer Token 也无法下载参考原音。

| 网页接口 | 用途 |
| --- | --- |
| `GET /api/my-voices` | 返回个人音色和配额，不请求推理服务 |
| `POST /api/my-voices` | 使用与 `POST /v1/voices` 相同的 JSON 注册，名称为 1–80 个字符 |
| `GET /api/my-voices/{id}/reference` | 仅本账号可试听已保存的 WAV 参考原音 |
| `POST /api/my-voices/speech` | 使用 `/v1/audio/speech` 的合成参数，必须提供本账号的个人音色 ID |
| `DELETE /api/my-voices/{id}` | 删除参考原音和逐字稿 |

临时克隆使用 `POST /api/voice-clone/speech`，可在 multipart 表单中附带相同的 `language` 代码。

## 接口与错误

| 方法与路径 | 权限 | 结果 |
| --- | --- | --- |
| `GET /v1/voices` | `voices:read` | 当前账号可访问的音色、支持的模型和格式 |
| `POST /v1/voices` | `voices:write` | 创建本人音色并返回稳定 ID |
| `DELETE /v1/voices/{id}` | `voices:write` | 删除自己的已注册音色 |
| `POST /v1/audio/speech` | `speech:generate`，保存时另需 `audio:write` | WAV 或 MP3，保存后返回 `X-Audio-Id` |
| `GET /v1/audio` | `audio:read` | 本账号尚未到期的成品列表 |
| `GET /v1/audio/{id}` | `audio:read` | 成品二进制音频 |
| `DELETE /v1/audio/{id}` | `audio:write` | 删除指定成品 |

自建模型生成文字最多 1000 字符，云舟最多 800 字符。音色列表的 `max_input_characters` 给出对应上限。长稿按句或段落拆分，缓存时同时包含文字、音色 ID、模型、语言与格式。服务按账号限制请求速率和并发，新增 Token 不会绕过同一账号的限制。

| 状态码 | 处理方式 |
| --- | --- |
| 401 | 检查 Token 是否存在、过期或已撤销 |
| 403 | 检查 scope 和账号角色 |
| 404 | 音色或成品不存在、已过期或无权访问 |
| 409 | 保存空间或数量超限 |
| 400 / 413 / 422 | 修正参数、参考音频、格式或请求长度 |
| 429 | 达到速率或并发上限；按 `Retry-After` 等待 |
| 502 / 503 / 504 | 上游输出无效、服务未配置或超时；检查后端状态 |

超时不一定能撤销已开始的 GPU 推理。客户端不要自动并发重试，不要在失败后悄悄切换音色或收费后端。

## 部署者接入

安装 `ChatVoice[web]==0.7.0` 或更新版本。要启用显式语言选择，请确认实验室 `/api/catalog` 的 `qwen3-tts-self` 条目在 `managedLanguages` 数组中列出支持的语言代码，并能将 `/api/action` 的 `language` 传给推理服务。

网页登录和 API Token 使用同一账号库；`/v1/*` 复用现有 Voice 入口，不需要额外公网模型域名。自建合成通过 `CHATVOICE_CLONE_LAB_URL` 指定的回环实验室服务，沿用 `CHATVOICE_CLONE_LAB_ORIGIN` 与受管模型配置。模型服务和它们的内部 Token 不对外开放。

系统音色复用已有的独立 TTS 配置，只有明确选择系统音色时才调用相应服务。音色列表包含已配置的能力，并不等于所有模型刚刚通过真实合成探测；上线仍要真实生成、核对模型/音色响应头并完整解码音频。

单进程内按账号共享额度。默认每分钟读取音色或成品合计 60 次、合成 6 次，每小时注册 6 次、删除 30 次。默认同一账号同时只能进行一次合成或注册。合成的并发数和每分钟次数可用 `CHATVOICE_SPEECH_CONCURRENCY`、`CHATVOICE_SPEECH_PER_MINUTE` 调整，也可用 `CHATVOICE_SPEECH_ACCOUNT_LIMITS` 只为指定账号放宽（见[配置](configuration.md#runtime)）；注册始终独占，不与同账号的合成并行。网页的一次性克隆和成品读取、删除也计入相应额度。多 worker 部署前须引入共享限流器。

按[备份指南](runtime-layout.md#backup)将注册音色、成品库与账号数据库一起备份；代码回滚不要覆盖用户注册音色、评分或 Token 数据。MP3 输出需要可执行的 `ffmpeg`。沿用部署环境的 local/public 入口机制，让应用收到正确的公网 Host 与 HTTPS origin，不把浏览器重定向到内网域名。

[HTTP 接口](api-access.md) · [声音复刻](voice-cloning.md) · [部署](deployment.md)
