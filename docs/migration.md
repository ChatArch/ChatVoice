# 跨机迁移

`chatvoice dump` 和 `chatvoice load` 用于迁移账号归属和业务文本。先在两台机器上运行 `chatvoice --tree`，确认顶层存在两个命令。仅有 `chatvoice data dump` 和 `chatvoice data import` 的版本可做单库备份和恢复，那类备份包含认证数据，不能当迁移包使用。

## 导出与预演

源端可以保持在线。使用当前版本已初始化的 ChatVoice 数据库，选择一个未被占用的归档文件名。

```bash
chatvoice dump ~/.chatarch/chatvoice-runtime.tar.gz --json
```

两端安装了可选 Python 包 `zstandard` 时也可用 `.tar.zst`。归档权限为 `0600`，未加密。归档含账号名和私有业务文本，文本中可能有用户自行填写的敏感信息。通过受保护的渠道传输，只导入来自可信来源的文件。SHA-256 用于发现损坏，无法证明来源。

在目标机准备相同或更新版本的 ChatVoice 及 Web 依赖，优先选择空目录。示例假设已把归档传到目标机相同路径。

```bash
chatvoice load ~/.chatarch/chatvoice-runtime.tar.gz --home ~/.chatarch/chatvoice --dry-run --json
```

预演检查版本、路径、成员类型、大小、校验和、SQLite 完整性、表结构、记录数和归属。预演不改目标数据，无须提供新密码。支持 SQLite 反序列化的 Python 在内存中校验，Python 3.10 等缺少此能力的环境需在归档旁创建临时私有目录，校验结束自动清理。确认 `counts`、`excluded`、`overwrite` 和 `authentication` 符合预期。

## 恢复与验证

停止目标服务。按原账号全名为所有者设置新密码，无所有者时须为每个活跃账号设置新密码。通过本地凭据系统提供 8–128 字符的密码环境变量。下例中 `alice` 是所有者，`CHATVOICE_RESTORE_ALICE` 是变量名。不要把密码写进命令行。

```bash
chatvoice load ~/.chatarch/chatvoice-runtime.tar.gz --home ~/.chatarch/chatvoice \
  --password-env alice CHATVOICE_RESTORE_ALICE --json
```

- 可重复传入 `--password-env ACCOUNT ENV`。未指定的账号无法使用原密码登录，需由所有者重置。停用和删除状态保留。重新签发需要的 API Token，单独配置目标机的 ChatEnv 和模型服务。
- 目标已有数据库时仅在确认覆盖后追加 `--backup-existing` 或 `--force`。两者都会保留权限为 `0600` 的旧库，路径见 `backup`。旧库仍含凭据，妥善保管。恢复先在同目录暂存，原子安装后再次校验，校验失败回退。
- 如检测到 SQLite 的 WAL、SHM、journal 文件或已有录音、音色目录内容、作品库，换用全新运行目录。即使强制覆盖也不会合并或重新分配媒体。
- `--home` 显式指定运行目录，数据库为其下的 `data/meetings.sqlite3`。配置自定义数据库路径时，恢复必须提供 `--home`。检查输出的 `service_plan` 和 `next_start`，按目标环境启动单进程服务，再运行 `chatvoice health status --json` 并登录核对会议及对话。命令不会自动启动服务。

## 迁移边界

格式版本 1 包含 `manifest.json` 和 `data/meetings.sqlite3`。源库和归档中的数据库各限 128 MiB。导出通过 SQLite 在线备份 API 获取快照，再按字段白名单重建可移植数据库。

| 数据 | 处理 |
| --- | --- |
| 账号 ID、名称、角色、启用与删除状态 | 保留，按原 ID 关联业务记录 |
| 会议、转写、摘要、Todo、对话、Copilot 资料文本 | 保留。会议恢复为已结束的纯识别记录 |
| 录音、个人音色及其参考音和逐字稿、已保存的合成作品 | 排除。报告会议音频条数、音色目录数和作品库是否存在 |
| 密码及散列、会话、API Token、上传凭据、服务配置和环境文件 | 排除 |

[CLI 树](cli-tree.md) · [配置](configuration.md)
