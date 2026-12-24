# ChatVoice

[文档](https://arch.gh.wzhecnu.cn/ChatVoice/) · [英文版](README.en.md) · [PyPI](https://pypi.org/project/ChatVoice/) · [源码](https://github.com/ChatArch/ChatVoice) · [运行与备份](https://arch.gh.wzhecnu.cn/ChatVoice/runtime-layout/)

ChatVoice 是 ChatArch 的录音转写与会议工作区 Python 包，包含 Speakr 网页界面：从语音获得文字，整理摘要，再把值得推进的想法转成可编辑的 Markdown Todo。

## 按场景开始

| 你要做什么 | 阅读入口 |
| --- | --- |
| 看哪些功能需要 GPU 或 API Key | [资源与依赖](https://arch.gh.wzhecnu.cn/ChatVoice/resources/) |
| 安装并打开网页 | [快速上手](https://arch.gh.wzhecnu.cn/ChatVoice/quickstart/) |
| 录音、整理摘要和继续完善纪要 | [网页使用](https://arch.gh.wzhecnu.cn/ChatVoice/web-guide/) |
| 将摘要转为待办，继续对话修改并导出 | [Markdown Todo](https://arch.gh.wzhecnu.cn/ChatVoice/markdown-todo/) |
| 配置 ASR、文本模型、语音合成或声音复刻 | [配置参考](https://arch.gh.wzhecnu.cn/ChatVoice/configuration/) |
| 注册个人音色、保存和下载合成结果 | [语音 API](https://arch.gh.wzhecnu.cn/ChatVoice/speech-api/) · [我的作品](https://arch.gh.wzhecnu.cn/ChatVoice/audio-library/) |
| 跨机迁移账号和业务文本 | [dump 和 load](https://arch.gh.wzhecnu.cn/ChatVoice/migration/) |
| 部署服务、邀请账号、备份数据 | [部署与启动](https://arch.gh.wzhecnu.cn/ChatVoice/deployment/) |
| 管理受邀账号和本人资料 | [用户管理](https://arch.gh.wzhecnu.cn/ChatVoice/user-management/) |
| 查看命令或接入自己的程序 | [CLI 树](https://arch.gh.wzhecnu.cn/ChatVoice/cli-tree/) · [HTTP 接口](https://arch.gh.wzhecnu.cn/ChatVoice/api-access/) · [Python 接口树](https://arch.gh.wzhecnu.cn/ChatVoice/interface-tree/) |

## 安装与检查

要求 Python 3.10 或更高版本，建议安装到独立虚拟环境。

```bash
python -m pip install "ChatVoice[web]==0.7.0"
chatvoice --version
chatvoice --tree
chatvoice serve app --dry-run --json
```

安装包本身不会自动启动服务，也不会自动下载 GPU 模型。[快速上手](https://arch.gh.wzhecnu.cn/ChatVoice/quickstart/)区分无模型界面体验与真实转写部署。

## 命令行合成语音

将 `VOICE_BASE_URL` 设为可信的 ChatVoice HTTPS 根地址，由凭据系统注入带 `voices:read` 和 `speech:generate` 权限的 `VOICE_API_TOKEN`。将 `VOICE_ID` 换成列表中的音色 ID。

```bash
chatvoice speech voices --json
chatvoice speech gen "欢迎收听" --voice VOICE_ID --out welcome.wav
```

第二条命令仅在本机预览参数。追加 `--submit` 后才会生成音频，所选模型可能收费。详见[语音命令用法](docs/speech-api.md)。

## 当前能力

在 **录音转写 → 识别渠道** 选择录音和导入共用的渠道。点 **检测渠道** 可以查看每个渠道最近一次结果，登录后可以单独检测。自动模式按火山 Plan、已配置的 HTTP ASR、FunASR GPU、FunASR CPU 的顺序跳过未启用或暂时失败的渠道。可用自托管 Qwen3-ASR 处理短句，让 CPU 用于调试和兜底。手选豆包网页时，音频会发送到豆包，每隔几秒自动提交，依赖可能变化的非官方协议。详见[网页使用](docs/web-guide.md)。

点 **结束** 会立即关闭麦克风。想接着说，等本段保存完成后点 **续录**。也可以从左侧打开原会议再续录。新文字接在原文后，时长累加，手工纪要和待办保留。要单独记录另一个主题，点 **新建会议**。

- **会议记录**默认仅转写，访客和登录用户都能在原会议续录。登录后可在首次录音前开启 **保留录音**。后续各段沿用同一设置，已保存的各段音频可分别回放和下载。
- **录音导入**：登录后导入不超过 128 MiB 的已有音频；导入固定属于“录音+识别”，保留原文件并支持回放。超过 12 MiB 时顺序解码为 30 秒语音块复用当前 ASR 通道。
- **摘要与纪要**：生成摘要，手动编辑纪要，或通过对话修改并撤销。
- **Markdown Todo**：由用户点击“转为 Todo”，在独立页面继续编辑、对话完善、复制或下载 `.md`；不会自动转换或执行任务。
- **声音工作室**支持系统音色和 Qwen3-TTS。登录后可临时使用授权录音，也可将多条录音及逐字稿存入「我的音色」并切换使用。支持日语等语种的后端可指定朗读语言。勾选保存后，成品会出现在「我的作品」。
- **实时对话**：对接当前支持的 Qwen 实时语音模型，需服务端配置和有效使用权限。
- **会中助手（内部 beta）**：暂不提供网页导航或 `/copilot` 页面，后续按需求再开发；后端与算法保留，内部实验 API 默认关闭，材料数据不删除。
- **程序化访问**：命令行、Python 客户端、受限 API Token，以及单文件数据库备份与恢复。

模型配置保留在服务端。摘要和标题使用独立文本设置；Todo 复用摘要模型，不增加一套密钥。ASR HTTP 服务使用 `CHATVOICE_ASR_API_URL`，本地 FunASR 则需要另行准备模型依赖。

会中助手预览借鉴并改写 Backchannel 的有界 live context 与轻量文件解析思想，代码以 `chatvoice.copilot` 主机集成形式保存；没有导入 Backchannel 的数据库、音频、PII 或 agent 栈。第三方说明见 `third_party/Backchannel-COPILOT-NOTICE.md`。

## 数据与安全边界

账号记录保存到 `~/.chatarch/chatvoice` 下的 SQLite；访客记录仅存于当前浏览器。访客仅能使用纯识别；录音+识别及文件导入要求登录，并给出可见说明而不静默降级。私有文件的播放、下载和删除均校验所有权。密钥不进入浏览器。

清空会议会移除所有关联录音，原保留设置仍然锁定。删除会议也会清理关联录音。在原服务上升级时，已有录音会保留。数据库备份不包含录音文件，使用录音+识别时须同时备份私有音频目录。录音中断时请先检查已保存的文字和录音，未上传的音频无法从历史恢复。详见[录音保留与备份](docs/recording-storage.md)。

自助注册关闭，由部署者创建受邀账号。ChatVoice 0.5.x 复用 ChatLogin 0.2.0 的 `ChatVoiceAuth`、既有账号、会话和 CSRF，并挂载 `/user-management`：OWNER/ADMIN 管理目录，普通成员管理本人资料。会议所有权和 Token 权限仍由 ChatVoice 控制，访客草稿等待 IndexedDB 事务提交后才跳转登录。详见[数据保留边界](https://arch.gh.wzhecnu.cn/ChatVoice/recording-storage/)与[用户管理](https://arch.gh.wzhecnu.cn/ChatVoice/user-management/)。

## 开发

```bash
python -m pip install -e ".[web,dev,docs]"
python -m pytest tests -q
mkdocs build --strict
```

前端控制器回归要求 Node.js 22 或更高版本。普通测试不代表真实模型已经可用；真实服务验收单独执行，见[开发与验证](https://arch.gh.wzhecnu.cn/ChatVoice/testing/)。
