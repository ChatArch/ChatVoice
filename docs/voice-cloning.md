# 声音复刻

登录受邀账号后，可在 **语音合成** 页用授权参考音生成一段 WAV。一次性克隆只在本次请求中将参考音和逐字稿交给自建 Qwen3-TTS 处理。需要多次使用时，请在 **我的音色** 中注册，网页和[语音 API](speech-api.md)可以共用固定 ID。管理员可在 **声音克隆** 区使用独立工作台和个人素材。

## 生成一段语音

1. 在 **语音合成 → 音频渠道** 选择 **一次性声音克隆 · Qwen3-TTS**。
2. 上传或录制 3–30 秒清晰人声，建议 10–20 秒。仅使用本人或已取得明确授权的声音。浏览器接收不超过 8 MiB 的文件，解码后转换为单声道 PCM16 WAV 再上传。
3. 在 **参考音逐字稿** 填写原音频里说的话，最多 500 字。在下方文字框输入希望生成的新内容，网页最多 800 字。更换参考音后重新填写逐字稿并确认授权。
4. 若希望以后从同一账号查看成品，勾选 **将这次生成的音频保存到我的作品**。默认只返回这次生成的音频。
5. 点击 **用克隆声音生成**，等待合成完成后试听或下载。模型冷启动可能需要更长时间。若已选择保存且请求中断，先刷新 **我的作品**，避免重复生成。

[我的作品](audio-library.md)只保存成品和元数据，每条保留 30 天。保存成品不会登记参考音。下载到其他设备的副本需自行管理。

## 服务端接入

独立克隆实验室应与 ChatVoice 运行在同一主机。设置回环 HTTP 地址及明确端口，并填写实验室登记的 HTTPS 来源。后者默认取 `CHATVOICE_PUBLIC_ORIGIN`。

```dotenv
CHATVOICE_CLONE_LAB_URL=http://127.0.0.1:18189
CHATVOICE_CLONE_LAB_ORIGIN=https://speakr.example.com
```

实验室的 `/api/catalog` 应列出已连接的 `qwen3-tts-self` 和模型 `Qwen3-TTS-12Hz-1.7B-Base`。ChatVoice 通过 `/api/action` 同步获取音频。模型未启动或不可用时会返回错误，不会改用平台付费音色。实验室原始接口仅限回环访问。管理员工作台由 ChatVoice 在 `/clone` 下代理。

## 浏览器会话接口

`POST /api/voice-clone/speech` 需要登录 Cookie、当前会话的 `X-CSRF-Token` 和 `multipart/form-data`。每个字段只能提交一次。

| 字段 | 要求 |
| --- | --- |
| `reference_audio` | 非静音 PCM16 WAV，3–30 秒，单声道或双声道，16–48 kHz，最大 4 MiB |
| `prompt_text` | 参考音逐字稿，1–500 字 |
| `text` | 目标文字，接口允许 1–1000 字 |
| `language` | 可选。日语使用 `ja`，自动识别使用 `auto`，省略沿用后端默认值。完整代码见[语音 API](speech-api.md) |
| `consent` | 必须明确传入 `true` |
| `save` | 可选，`true` 或 `false`，默认 `false` |

成功时直接返回 `audio/wav`，响应带 `Cache-Control: no-store`。成功保存时另带 `X-Audio-Id`。此接口与该账号的语音 API 共享每分钟 6 次合成额度，同一账号同时只能有一个合成或注册操作。限流按工作进程计算。

`GET /api/voice-clone/status` 的 `configured=true`、`ok=true` 和 `status=configured` 表示已配置。最近调用结果见 `channels[0].health.state`。上线时使用授权测试样本完成一次合成，解码并试听 WAV，核对文本和音色。详见[复刻排查](troubleshooting.md#voiceclone)。

## 旧 IndexTTS 任务

旧版创建入口 `POST /api/voice-clone/jobs` 在登录和 CSRF 检查后返回 410。旧音频下载入口对登录用户返回 410。配置 `CHATVOICE_VOICECLONE_URL` 后，只有管理员可对已知任务调用 `GET /api/voice-clone/jobs/{id}` 查询状态，或携带 CSRF 令牌调用 `DELETE` 清理。新合成不会创建这类任务。已有未知 ID 的临时文件需在旧服务端按其保留策略核查。
