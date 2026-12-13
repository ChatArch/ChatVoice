# 测试与验收

离线回归、真实模型与页面验收分开记录，不能互相替代。

| 层次 | 覆盖 | 是否调用真实服务 |
| --- | --- | --- |
| Python 单元与路由 | 配置、鉴权、存储、模型边界、备份 | 否，外部边界替身 |
| 无浏览器前端回归 | 实际控制器、事件、取消、晚到结果、资源清理 | 否，设备和网络替身 |
| 真实服务验收 | 模型返回、保存读回、真实音频 | 是 |
| 视觉/设备验收 | 桌面/手机布局、麦克风、试听和下载 | 是，按场景执行 |

## 本地回归

安装开发依赖，并确保 Node.js 可用；前端控制器测试需要 Node。

```bash
python -m pip install -e ".[web,dev,docs]"
python -m pytest tests -q
python scripts/check_ui_contract.py
chatvoice --tree
mkdocs build --strict
python -m build
python -m twine check dist/*
```

测试环境隔离账号和数据库。不要把生产 HOME、数据库路径或真实凭据注入离线测试。新增业务流程应先写失败用例，再实现；替身只放在设备/模型/网络边界，不能另写一套测试业务逻辑。

## 回归重点

- 账号所有权、CSRF、Token scope 和旧记录兼容。
- 录音开始/暂停/恢复/结束及重置时的资源关闭。
- 摘要、纪要修改、Todo 的原文保留、保存、撤销和晚到结果隔离。
- TTS 协议、格式与音色参数。一次性克隆覆盖授权、逐字稿、参考音限制、响应丢失和旧任务清理权限。
- [我的作品](audio-library.md)覆盖默认不留存、明确保存、跨账号隔离、额度、到期与删除。[迁移](migration.md)使用合成数据验证预演、冲突、校验失败与恢复。
- 流式接口必须出现真实完成标记；未结束的 Promise 不算测试通过。
- 多渠道 ASR：离线执行 `python -m pytest tests/test_asr_plan_routing.py -q` 与 `node tests/nonbrowser_asr_settings.cjs`；验证默认/固定选择、二进制帧、音频只发一次、回退、探测权限与限频。公开健康读取不得发起上游请求，静音探测成功不等于语音识别成功。

## 真实服务

源码包含独立验收入口，先读取当前参数：

```bash
python scripts/verify_service.py --help
```

仅在允许使用真实模型时加 `--live`。克隆验收需预先准备 `qa-verify-` 开头的测试账号，用 `CHATVOICE_VERIFY_ACCOUNT` 和 `CHATVOICE_VERIFY_PASSWORD` 提供凭据。一起指定 `--clone-reference`（授权合成样本，3–30 秒 PCM16 WAV）、`--clone-prompt-file`（UTF-8 逐字稿）和 `--clone-consent`。脚本核对 Qwen3-TTS 响应、解码 WAV 并退出账号。输出目录包含合成音频，请妥善管理。

结果区分通过、失败、受阻与未运行；每个样例记录真实响应、可见结果与清理。不要为了通过测试临时改计费策略或使用无关模型。

Agent Plan 实测须另行确认套餐、无超额后付费和多用户使用许可；离线替身的 GREEN 不能证明当前套餐可用。固定通道失败与自动回退均需检查可见文字是否重复、上传是否留下半成品。

上线后检查版本与新进程、数据库、ASR 预热、文本与音频返回；通过实际公网入口验证，不以本地端口替代。声音复刻需取得可解码的 WAV，试听并核对内容与音色。状态查询只反映配置与近期调用情况。

[部署](deployment.md) · [故障排查](troubleshooting.md)
