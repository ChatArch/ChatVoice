# 能力地图

这张图回答“ChatVoice 负责什么”。具体调用方式见[CLI 树](cli-tree.md)、[HTTP 接口](api-access.md)和[Python 接口树](interface-tree.md)。

| 能力 | 当前入口 | 依赖与边界 |
| --- | --- | --- |
| 录音转写 | 网页、ASR HTTP/WebSocket | 麦克风权限与已配置 ASR；stub 仅供验证 |
| 会议续录与保留设置 | 网页、会议音频接口 | 访客和登录用户都能续录。首次录音锁定保留设置，续录累加文字和时长，开启保留时分段保存原音 |
| 已有录音导入 | 网页、会议导入接口 | 需登录，固定保留并可回放；当前 ASR 通道、128 MiB、取消与失败回滚 |
| 摘要与完善 | 网页、纪要接口 | 独立文本模型；保留转写 |
| Markdown Todo | 网页、Todo 接口、Python 回调模块 | 手动触发、可编辑/对话/撤销/导出，不执行任务 |
| 会议与实时对话存储 | 网页、账号数据接口 | 账号 SQLite；访客 IndexedDB |
| 受邀账号用户管理 | `/user-management`、原账号 Cookie | 复用原 `accounts` / `auth_sessions`，不开放自助注册 |
| 只读数据接入 | Token、CLI、Python | scope 与所有权检查 |
| 系统语音合成 | 声音工作室、TTS 接口 | 独立 TTS 配置与动态音色 |
| [一次性声音克隆](voice-cloning.md) | 语音合成页、`/api/voice-clone/speech` | 登录后提供已获授权的参考音和逐字稿，使用自建 Qwen3-TTS |
| 克隆工作台 | `/clone/` | 仅 owner/admin，需配置回环实验室服务 |
| [注册音色与语音 API](speech-api.md) | `/v1/voices`、`/v1/audio/speech` | 按权限使用 Token，个人参考音色支持命名和固定 ID |
| [合成音频](audio-library.md) | 我的作品、`/v1/audio` | 逐次选择保存，30 天后到期 |
| 实时语音对话 | 网页与 WebSocket | 对应实时模型权限，不等于 TTS 权限 |
| 运行诊断、备份与[跨机迁移](migration.md) | CLI、Python | 账号数据库快照与可移植的文本归档分开管理，媒体需另行备份 |

## 状态如何理解

| 证据 | 能证明 | 不能证明 |
| --- | --- | --- |
| 命令出现在 `--tree` | 可调用的已注册接口 | 所有外部服务已配置 |
| 离线测试通过 | 约定的业务回归行为 | 麦克风、网络或模型额度 |
| 状态端点正常 | 当时可读的服务状态 | 合成输出一定正确 |
| 真实生成、保存与读回 | 被验证路径的结果 | 所有供应商与全部场景均可用 |

## 不属于当前能力

- 自动执行 Todo、思维导图或跨系统任务调度。
- 通用录音文件库、实时对话原始音频档案、自动保存全部合成结果。
- Postgres/MySQL 切换或分布式存储。
- 自动安装、迁移所有模型后端或管理反向代理。

[快速上手](quickstart.md) · [网页使用](web-guide.md) · [配置参考](configuration.md)
