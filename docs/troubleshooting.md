# 故障排查

先区分入口、业务处理和外部模型，不要反复重启所有组件。

| 现象 | 先检查 | 下一步 |
| --- | --- | --- |
| 页面或麦克风不可用 | 实际网址、HTTPS、浏览器权限 | [网页使用](web-guide.md) |
| 中断后无法继续录音 | 检查上一段是否保存完成，在原会议点 **续录**。如有冲突，先复制文字再重新打开 | [继续录音](web-guide.md#resume) |
| 摘要/Todo 失败 | 对应文本配置、502/503、额度 | [文本模型](text-models.md) |
| TTS 没有可用音色或生成失败 | 独立 TTS 配置与返回格式 | [语音后端](tts-models.md) |
| 复刻失败 | 参考音、实验室配置及模型状态 | [复刻排查](#voiceclone) |
| 刷新后记录不见 | 账号/访客模式、浏览器来源与保存状态 | [保留边界](recording-storage.md) |
| 只读 API 拒绝 | Token scope、过期、撤销、对象所有权 | [HTTP 接口](api-access.md) |

## 先看当前状态

```bash
chatvoice doctor --json
chatvoice health status --url https://speakr.example.com --json
```

`/api/heartbeat` 中的数据库状态是 `database.ok`，ASR 预热是 `asr.funasr_model_warm`。不要用不存在的同名顶层字段判断故障。

`/api/status` 和模型列表不是完整生成验收；模型可见不代表有额度或权限。记录实际请求时间、路由、HTTP 状态与安全错误信息，不收集原始密钥。

## 摘要与 Todo

- `503`：优先核对当前用途的独立配置，不修改无关 TTS/ASR。
- `502`：区分上游拒绝、网络失败、空/截断输出；保留原文。
- 浏览器显示请求失败，但相同 HTTP 请求成功：检查浏览器网络错误、代理和超时，不直接认定密钥失效。
- 对话未结束、SSE 缺少结束标记或输出不完整时，不把局部文本作为成功覆盖原文。

使用监督器的实际日志。例如 systemd 部署：

```bash
journalctl --user -u chatvoice.service -n 100 --no-pager
```

日志位置由启动方式决定；存在 `logs/` 目录不表示已经记录全部上游错误正文。

## 声音复刻失败 {#voiceclone}

1. 通过 **语音合成 → 音频渠道** 使用一次性克隆。普通账号看到 **声音克隆** 工作台仅限管理员的提示时，仍可使用一次性克隆。
2. 查看 `GET /api/voice-clone/status`。若 `configured=false`，核对 `CHATVOICE_CLONE_LAB_URL` 的回环地址、端口和 `CHATVOICE_CLONE_LAB_ORIGIN` 的 HTTPS 来源。若 `status=configured`，继续检查实验室进程及 `qwen3-tts-self` 对应的模型。配置状态不会触发推理。
3. 收到 400 或 413 时核对[参考音、逐字稿和授权](voice-cloning.md)。401 或 403 需检查登录与 CSRF。429 表示正在合成、注册或已触发限流，可按 `Retry-After` 等待。503 或 504 时检查模型服务和启动耗时。
4. 使用已授权的测试样本完成一次合成，核对 `channels[0].health.state` 及返回的 WAV。若勾选保存后请求中断，先刷新[我的作品](audio-library.md)。收到 409 时检查账号存储额度。

旧版创建任务接口已停用。看到 410 时请刷新页面，直接调用接口的客户端请改用 `POST /api/voice-clone/speech`。

## 保存与身份

访客数据属于当前浏览器，不会自动上传到账号。刷新后如出现入口选择框，重新选择对应模式；账号模式同时确认登录的账号和会议。只读 Token 无权代替网页 Cookie/CSRF 保存记录。

[部署与升级](deployment.md) · [测试方法](testing.md)
