# 语音 API 与自有音色

用一个带权限的 API Token，将文字转换为 WAV 或 MP3。自建 Qwen3-TTS、CosyVoice 和已配置的系统音色共用同一入口；选择哪个音色和模型，就调用哪个后端，不会在失败后自动转到收费服务。

## 创建 Token

登录 Voice，打开设置中的 **API Token**。填写便于识别的用途和到期时间，按需要勾选：

| 权限 | 用途 |
| --- | --- |
| `voices:read` | 列出当前账号可使用的音色 |
| `speech:generate` | 用可访问的音色生成语音 |
| `voices:write` | 保存、删除自己的音色参考 |
| `read:meetings` / `read:conversations` | 原有记录导出，与语音权限独立 |

一般客户端只需前两项。已有 Token 不自动增加权限；需要新用途时创建新 Token。完整 Token 只在创建时显示一次，保存到客户端的凭据系统，服务端保存其哈希。不要把它放进前端代码、网页 URL、Git 或分享的终端截图。遗失时撤销后重新创建。

Token 继承所属账号的权限与状态。撤销、过期或账号停用后不能继续调用；普通成员不能靠勾选权限访问管理员的私人音色。网页 Cookie 不能代替以下接口的 Bearer Token。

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

不再需要时，用带 `voices:write` 的 Token 调用 `DELETE /v1/voices/{id}`。服务内建音色不可通过这个接口删除。删除不会回收已下载到其他设备的合成音频。生成结果由客户端自行保存，服务不建立合成历史库。

这个注册流程与网页的一次性参考上传不同：注册会保留参考以便后续按 ID 调用；一次性克隆任务仍按原来的生命周期处理。

## 接口与错误

| 方法与路径 | 权限 | 结果 |
| --- | --- | --- |
| `GET /v1/voices` | `voices:read` | 当前账号可访问的音色、支持的模型和格式 |
| `POST /v1/voices` | `voices:write` | 创建本人音色并返回稳定 ID |
| `DELETE /v1/voices/{id}` | `voices:write` | 删除自己的已注册音色 |
| `POST /v1/audio/speech` | `speech:generate` | WAV/MP3 二进制音频 |

自建模型生成文字最多 1000 字符，云舟最多 800 字符；音色列表的 `max_input_characters` 给出对应上限。长稿按句或段落拆分，缓存时同时包含文字、音色 ID、模型与格式，避免换音色后复用旧文件。服务按账号限制请求速率和并发，新增 Token 不会绕过同一账号的限制。

| 状态码 | 处理方式 |
| --- | --- |
| 401 | 检查 Token 是否存在、过期或已撤销 |
| 403 | 检查 scope 和账号角色 |
| 404 | 音色不存在或当前账号无权访问 |
| 400 / 413 / 422 | 修正参数、参考音频、格式或请求长度 |
| 429 | 达到速率或并发上限；按 `Retry-After` 等待 |
| 502 / 503 / 504 | 上游输出无效、服务未配置或超时；检查后端状态 |

超时不一定能撤销已开始的 GPU 推理。客户端不要自动并发重试，不要在失败后悄悄切换音色或收费后端。

## 部署者接入

本页介绍的新语音 API 目前需要从[包含该功能的源码](https://github.com/ChatArch/ChatVoice/tree/1a6a729234e614bfe032a6baa06e9061afc3f92f)构建安装。PyPI 已发布的 `ChatVoice 0.5.3` 尚不包含这些接口；只安装该旧发行包不会获得 `/v1/voices` 或 `/v1/audio/speech`。源码分支与后续发行版本的可用状态请以仓库说明为准。

网页登录和 API Token 使用同一账号库；`/v1/*` 复用现有 Voice 入口，不需要额外公网模型域名。自建合成通过 `CHATVOICE_CLONE_LAB_URL` 指定的回环实验室服务，沿用 `CHATVOICE_CLONE_LAB_ORIGIN` 与受管模型配置。模型服务和它们的内部 Token 不对外开放。

系统音色复用已有的独立 TTS 配置，只有明确选择系统音色时才调用相应服务。音色列表包含已配置的能力，并不等于所有模型刚刚通过真实合成探测；上线仍要真实生成、核对模型/音色响应头并完整解码音频。

当前限流在单个进程内共享：读取音色每分钟 60 次、生成每分钟 6 次、注册每小时 6 次、删除每小时 30 次；同账号只允许一个生成或注册操作进行。部署保持单 worker；改为多 worker 前应接入共享限流器。

保留运行目录内的音色资料与数据库一起备份；代码回滚不要覆盖用户注册音色、评分或 Token 数据。MP3 输出需要可执行的 `ffmpeg`。沿用部署环境的 local/public 入口机制，让应用收到正确的公网 Host 与 HTTPS origin，不把浏览器重定向到内网域名。

[HTTP 接口](api-access.md) · [声音复刻](voice-cloning.md) · [部署](deployment.md)
