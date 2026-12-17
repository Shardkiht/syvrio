# 升级与迁移（代码不做兼容）

Syvrio 不为旧布局提供兼容层，也不做自动迁移：服务目录、配置文件、动态设置、凭据、受管更新环境和旧备份都需要部署方自行迁移。升级前请先停掉常驻后端与用户级服务，并完整备份旧目录。

## 旧布局与新布局对照

| 内容 | 旧布局 | 新布局 |
| --- | --- | --- |
| 服务根目录 | `~/.syvrio/` | `~/syvrio/` |
| 配置入口 | `~/.syvrio/config.toml`（当前目录存在 `syvrio.toml` 时优先） | `~/syvrio/config/service.toml`（不再探测当前目录） |
| 分组配置 | `models.toml`（`[llm]`）、`chat.toml`（`[chat]`）、`memory.toml` | `memory.toml`（字段不变，可直接沿用）、`search.toml`（`[search]` 静态字段） |
| 动态设置 | 写在 TOML：`[llm]`、`[chat]`、`[search]` 的 `enabled` 与 `providers`、`[fetch]`、`[web_share]` | 主库 `settings` 表：`llm`、`chat`、`search_routing`、`web_share`；`fetch` 也只接受库内配置 |
| 定时快照 | `Vault/backups/syvrio-YYYYMMDD-HHMMSS.zip` | 与 `vault/` 同级的 `backups/`（默认 `~/syvrio/backups/`；非默认名称 Vault 隔离在 `backups/<vault-name>/`） |
| 受管更新 | `~/.syvrio/update/` | `~/syvrio/update/` |
| 无钥匙串时的凭据 | 用户数据目录下的 `syvrio/credentials/` | `~/syvrio/credentials/`（或 `SYVRIO_CREDENTIALS_DIR`） |
| systemd unit | `~/.config/systemd/user/syvrio-web.service` | 位置不变，`ExecStart` 需指向 `%h/syvrio/update/current` |

## 代码不会做的事

- 不读取旧入口 `config.toml`、`models.toml`、`chat.toml`，也不再探测当前目录下的 `syvrio.toml`。
- 不迁移 `~/.syvrio` 下的 Vault、Runtime、凭据、更新环境与备份，也不提示旧目录存在。
- 不把 TOML 里的动态设置导入主库；`llm`、`chat`、`search_routing`、`web_share`、`fetch` 出现在 TOML 中会直接报配置错误。
- 不为缺少 `settings` 表的旧库做还原兼容：`syvrio restore` 的结构校验不通过，需要先用旧版本还原或自行处理。

## 自行迁移步骤

1. 停止常驻后端与用户级服务，完整备份 `~/.syvrio/`。
2. 迁移 Vault：把 `~/.syvrio/vault` 整目录移到 `~/syvrio/vault`（含 `attachments/`、`export/`）。旧主库首次以可写方式打开时会自动补建 `settings` 表；只读打开旧库会失败。
3. 重建配置：在 `~/syvrio/config/` 写 `service.toml`（`vault`、`runtime`、`[backup]`、`[update]`）；把旧 `[search]` 的静态字段（服务地址、引擎、超时与预算、SearXNG 地址等）写进 `search.toml`；旧 `memory.toml` 可直接沿用。不要把 `enabled`、`providers` 写进 `[search]`，它们现在属于动态路由。
4. 重新填写动态设置：启动后在 Web 设置面板或 `syvrio setup` 重新配置模型与端点、上下文预算、搜索路由和公网分享。凭据条目名不变，系统钥匙串里的 Key 无需重录。
5. 迁移凭据（仅无钥匙串环境）：把旧凭据目录复制到 `~/syvrio/credentials/`，或用 `SYVRIO_CREDENTIALS_DIR` 指向旧目录。
6. 重新接入受管更新：按 [Web 指南](web.md) 在 `~/syvrio/update/` 重新建立 `current` 软链与用户级服务；旧 `~/.syvrio/update` 自行保留或删除。
7. 旧备份：旧快照在 `~/.syvrio/vault/backups/`，新代码只读取 `~/syvrio/backups/`；不含 `settings` 表的旧快照无法用新代码还原，需要保留旧数据时先用旧版本还原。
8. 验证：`syvrio backup --status` 查看备份状态，并在 Web 设置面板确认模型、搜索路由与分享配置已重新填写。

[文档索引](README.md) · [配置与凭据](configuration.md) · [存储与恢复](storage.md) · [Web 指南](web.md)
