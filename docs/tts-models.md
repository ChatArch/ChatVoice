# 语音合成后端

系统 TTS 通过服务端配置的接口朗读文字。网页根据渠道列出可用音色。使用参考音的一次性声音复刻另走自建 Qwen3-TTS，详见[资源与依赖](resources.md)。

| 协议 | `CHATVOICE_TTS_API_TYPE` | 额外要求 |
| --- | --- | --- |
| OpenAI 兼容语音 | `openai` | 支持 `/audio/speech` 的服务 |
| 火山引擎单向流 | `volcengine` | 资源 ID 与后端支持的音色 |
| Qwen WebSocket | `qwen` | 兼容后端、模型权限与对应 Plan 凭据 |

## OpenAI 兼容示例

```dotenv
CHATVOICE_TTS_API_TYPE=openai
CHATVOICE_TTS_API_BASE=https://speech.example.com/v1
CHATVOICE_TTS_API_KEY=[REDACTED]
CHATVOICE_TTS_MODEL=your-tts-model
CHATVOICE_TTS_VOICES='[{"id":"voice-id","label":"默认音色"}]'
```

替换全部占位值。音色目录是 JSON 数组，`label` 用于页面，`id` 发送给提供者。网页会合并同渠道、同模型支持的音色库条目。库中的默认音色可用时优先使用，否则使用配置首项。

## 其他协议

火山引擎需要独立的 `CHATVOICE_TTS_RESOURCE_ID` 和 `CHATVOICE_TTS_MODEL`。将 `CHATVOICE_TTS_API_BASE` 设为包含 API 版本的根地址，例如 `https://speech.example.com/api/v3`。适配器追加 `/tts/unidirectional`。OpenAI 兼容协议在根地址后追加 `/audio/speech`。

Qwen WebSocket 需要完整的 `ws` 或 `wss` 地址、`sk-sp` 类型的凭据和对应模型权限。其他协议按各自供应商的要求配置。

任一独立 TTS 字段非空即启用完整性校验，缺项会报错。独立字段全部留空时，默认使用旧百炼 Token Plan 渠道及其 `CHATVOICE_OPENAI_API_KEY`。若已配置百炼渠道，也可以在网页上主动选择。独立纪要和标题接口密钥不用于语音合成。

## 页面使用与验收

1. 进入声音工作室，选择配置中的系统音色。
2. 输入文字，选择页面提供的输出格式并生成。
3. 确认结果可播放，再下载文件。
4. 切换音色/格式后分别验证，不把一个成功样例当作全部协议可用。

API 的提供者、模型、音色响应头应与选择一致；还需检查实际容器、采样率和可播放音频，不能只看文件扩展名。`chatenv test -t chatvoice -I` 的合成探测会消耗额度。

[完整配置](configuration.md) · [声音复刻](voice-cloning.md) · [故障排查](troubleshooting.md)
