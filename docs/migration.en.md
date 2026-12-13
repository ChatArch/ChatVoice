# Moving to another machine

Use `chatvoice dump` and `chatvoice load` to move account ownership and text records. Check `chatvoice --tree` on both machines for the two top-level commands. Older builds with only `chatvoice data dump` and `chatvoice data import` support single-database backups. Those backups contain authentication data and use a different format.

## Export and preview

The source service can stay online. Use a ChatVoice database initialized by the current version and choose a new archive name.

```bash
chatvoice dump ~/.chatarch/chatvoice-runtime.tar.gz --json
```

Use `.tar.zst` if the optional Python package `zstandard` is installed on both machines. The archive has mode `0600` and is unencrypted. Account names and private text can contain sensitive information. Transfer it over a protected channel and import only trusted archives. SHA-256 detects corruption and does not authenticate the sender.

Install the same or a newer ChatVoice version with the web extra on the destination. Prefer a fresh directory. This example assumes the archive was transferred to the same path.

```bash
chatvoice load ~/.chatarch/chatvoice-runtime.tar.gz --home ~/.chatarch/chatvoice --dry-run --json
```

The preview checks versions, paths, member types, sizes, checksums, SQLite integrity, schema, row counts and ownership. It leaves the destination unchanged and requires no new passwords. Python builds with SQLite deserialization check in memory. Others, including Python 3.10, use a private temporary directory beside the archive and clean it up after validation. Review `counts`, `excluded`, `overwrite` and `authentication`.

## Restore and verify

Stop the destination service. Provide a new password for the owner using the exact account name. If there is no owner, supply one for each active account. Supply passwords of 8–128 characters through environment variables from your local credential system. In this example `alice` is the owner and `CHATVOICE_RESTORE_ALICE` names an environment variable. Keep passwords out of command arguments.

```bash
chatvoice load ~/.chatarch/chatvoice-runtime.tar.gz --home ~/.chatarch/chatvoice \
  --password-env alice CHATVOICE_RESTORE_ALICE --json
```

- Repeat `--password-env ACCOUNT ENV` as needed. Accounts without new passwords cannot log in until the owner resets them. Disabled and deleted accounts retain their status. Reissue required API tokens and configure ChatEnv and model services separately on the destination.
- To confirm replacement of an existing database, append `--backup-existing` or `--force`. Both preserve a mode-`0600` copy of the old database at the reported `backup` path. Protect it because it still contains credentials. Restore stages in the same directory, installs atomically, rechecks integrity and rolls back on failed verification.
- Use a fresh runtime home if SQLite WAL, SHM or journal files, recordings, voice directory contents or a generated audio library are present. Forced replacement never merges or reassigns media.
- Explicit `--home` selects `data/meetings.sqlite3` under that directory. It is required on restore if custom database path variables are set. Review `service_plan` and `next_start`, launch one service worker, run `chatvoice health status --json`, then log in and verify meetings and conversations. The command leaves startup to the operator.

## What moves

Format version 1 contains `manifest.json` and `data/meetings.sqlite3`. The source and portable databases are each limited to 128 MiB. Export takes a snapshot via SQLite’s online backup API, then rebuilds the portable database from an explicit list of fields.

| Data | Handling |
| --- | --- |
| Account IDs, names, roles, enabled and deleted states | Preserved. Records remain linked to their original IDs |
| Meetings, transcripts, summaries, Todo, conversations and Copilot material text | Preserved. Meetings become finished recognition-only records |
| Recordings, personal voice samples and transcripts, saved speech output | Excluded. The report counts meeting audio assets and voice directories and flags the presence of an output library |
| Passwords and hashes, sessions, API tokens, upload credentials, service configuration and environment files | Excluded |

[CLI tree](cli-tree.md) · [Configuration](configuration.md)
