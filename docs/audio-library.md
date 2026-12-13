# 我的合成音频

默认生成结果只返回给客户端。若想稍后在同一账号下试听或下载，生成时可明确选择保存。每条成品保留 **30 天**，每个账号最多 **50 条、合计 128 MiB**，单条最大 16 MiB。需要长期留存时，请在到期前下载到自己的设备。

## 在网页保存和管理成品

登录后进入语音合成页，选择系统音色或[一次性克隆](voice-cloning.md)，勾选保存到「我的作品」再生成。展开「我的作品」可以试听、下载或删除。这里也能查看同一账号用 API 保存的成品。保存一次性克隆的成品不会注册新音色。

使用浏览器会话保存时，`POST /api/tts` 的 JSON 带布尔字段 `"save": true`，`POST /api/voice-clone/speech` 的表单带 `save=true`。两者都需要当前登录会话的 `X-CSRF-Token`。

## 授权与接口

在设置中创建 API Token，仅勾选所需权限。旧 Token 保持原来的权限。`voices:read` 和 `voices:write` 管理音色，不允许读取或保存成品。自动化调用使用 `Authorization: Bearer <token>`。

| 操作 | 接口 | 所需权限 |
| --- | --- | --- |
| 一次性生成 | `POST /v1/audio/speech`，省略 `save` 或传 `false` | `speech:generate` |
| 生成并保存 | `POST /v1/audio/speech`，传 `"save": true` | `speech:generate` 和 `audio:write` |
| 列出自己的成品 | `GET /v1/audio` | `audio:read` |
| 试听或下载 | `GET /v1/audio/{id}` | `audio:read` |
| 删除 | `DELETE /v1/audio/{id}` | `audio:write` |

在[合成请求](speech-api.md)的 JSON 中加上布尔字段 `save` 即可。请选择本账号可以使用的音色 ID。

```json
{
  "input": "这是一段准备保存的旁白。",
  "voice": "YOUR_VOICE_ID",
  "response_format": "mp3",
  "save": true
}
```

成功后仍返回 WAV 或 MP3 二进制，响应头 `X-Audio-Id` 给出保存的成品 ID。列表按最新在前，返回 `{"object":"list","data":[...]}`。每项含 `id`、`voice`、`model`、`provider`、`media_type`、`bytes`、`created_at` 和 `expires_at`，时间为 UTC。删除成功返回 `{"id":"…","deleted":true}`。

无效凭据返回 401，权限不足返回 403。跨账号、已删除或到期的成品返回 404。超过配额返回 409。服务在合成前检查可用容量，生成后按文件实际大小再次检查。如果最后一步未能保存，上游可能已经完成生成，请勿自动重试。请求超时可先查列表，避免重复生成。

浏览器使用登录会话访问 `GET /api/audio-library`、`GET /api/audio-library/{id}` 和 `DELETE /api/audio-library/{id}`。删除还需当前会话的 `X-CSRF-Token`。浏览器 Cookie 不授予 `/v1` 的权限。

## 保存和删除的边界

- [会议录音](recording-storage.md)按会议设置保留。[注册音色](speech-api.md)保存获授权的参考录音与逐字稿。音频库只保存主动选择保留的成品与上述元数据，不保存输入全文或参考样本。
- 删除成品不会删除注册音色。删除音色也不会删除已有成品。撤销 Token 后，该 Token 无法再访问，账号仍可用其他有效凭据管理自己的文件。注销账号前请先自行删除不再需要的音色和成品，剩余成品按原到期时间清理。删除或到期不会收回下载和备份副本。
- 成品存放在运行目录的 `speech/generated/audio.sqlite3`，与会议库分开。到期后立即不可读，服务在启动时和运行期间每小时清理到期记录。停机期间延至下次启动。清理后 SQLite 可复用已释放的空间，文件大小可能不变。
- 服务通过 `chatvoice.audio_library` 记录 INFO 级审计事件。每条事件只含操作类型、经散列处理的账号和对象标识，或清理数量。不记录输入、原始音频、逐字稿或 Token。
