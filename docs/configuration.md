# 配置与凭据指南

所有服务文件默认统一收拢在 `~/syvrio/` 下，静态配置文件集中放在 `~/syvrio/config/`，入口文件为 `service.toml`（可通过 `--config` 或环境变量 `SYVRIO_CONFIG` 指定配置目录或入口文件）：

```text
~/syvrio/
├── config/       # 静态部署配置：service.toml、memory.toml、search.toml
├── vault/        # 主库 syvrio.sqlite3（含动态 settings 表）与附件（核心业务数据）
├── runtime/      # cache/、state/、locks/、logs/（可删重建）
├── update/       # 受管更新器：current、versions/、job.json 与锁
├── backups/      # 定时 .zip 主库快照（默认 vault 放此目录；非默认名称 Vault 隔离在 backups/<vault-name>/）
└── credentials/  # Linux/WSL 无系统钥匙串时的加密凭据
```

三份内置 TOML 提供完整静态默认值，本地只需写入要覆盖的字段，完整默认值见 [src/syvrio/backend/infra/config/defaults/](../src/syvrio/backend/infra/config/defaults/)，覆盖示例见 [config.example.toml](../config.example.toml)。

## 静态文件与数据库动态设置分工

| 存放位置 | 设置范围 | 修改方式 |
| --- | --- | --- |
| `service.toml` | Vault、Runtime、定时备份 `[backup]`、受管更新 `[update]` | 手工编辑或 `syvrio init` |
| `memory.toml` | 检索与 embedding、自动召回、会话沉淀、记忆维护和 Dream | 手工编辑 |
| `search.toml` | 本地搜索服务地址、SearXNG 地址、默认引擎、超时与预算 | 手工编辑或 `syvrio setup` |
| 主库 `settings` 表 | `llm`（模型与端点）、`chat`（上下文与工具预算）、`search_routing`（搜索开关与供应商顺序）、`web_share`（公网分享） | Web 设置面板、`syvrio setup`、`syvrio web share` |

- 静态 TOML 与主库 `settings` 表职责单一、无双写：Web 界面修改模型、上下文预算、搜索路由或分享配置时只写主库 `settings` 表，**从不改写本地 TOML 文件**；动态设置随主库快照一起备份与还原。
- 删除某个静态覆盖项或可选分组文件（`memory.toml`、`search.toml`），下次加载自动恢复对应默认值。
- 显式指定的入口文件丢失时启动报错；包内默认文件缺失时需要修复安装。
- 常用路径环境变量：`SYVRIO_CONFIG`（配置目录或入口 `service.toml`）、`SYVRIO_VAULT`（未在配置中写 `vault` 时的默认目录）、`SYVRIO_RUNTIME`（配对的 Runtime 目录）、`SYVRIO_CREDENTIALS_DIR`（加密凭据目录）、`SYVRIO_WEB_PORT`（Web 网关默认端口，默认 `8746`）。

## 模型供应商与请求参数

- 动态设置 `llm` 可选填 `temperature`（如 `0.3`）。不设时不发送该字段，沿用厂商默认值；`0` 是有效的显式值。不支持自定义温度的模型请留空；星火 MaaS 固定使用厂商采样参数。
- **千问 AI 平台**：按量付费入口在 **Settings → Providers → 千问 AI 平台**，保存凭据后到 **Model** 刷新目录并选择模型；终端可用 `syvrio setup`。千问 AI 平台与阿里云百炼分别保存凭据。
- **商汤 SenseNova**：使用独立的 `SENSENOVA_API_KEY`，默认 OpenAI 兼容地址为 `https://token.sensenova.cn/v1`，复用统一 OpenAI 兼容客户端。
- 思考档位（`/think`）优先读取模型目录为当前模型公布的档位，缺失时使用协议预设。

## 凭据管理

- 在 Web 的 **Settings → Providers**（模型）、**Settings → Search → Keys & quota**（搜索）或终端 `syvrio setup` 中保存与删除 API Key。**Remove API key** 删除凭据后可在同一卡片重新添加；若当前模型正在使用该凭据，需先切换到其他模型。
- 模型配置中的 `api_key_env` 与搜索模块中的 `credential_name` 均指**凭据库条目名**（不读环境变量）。此前仅通过环境变量提供的 Key，需在对应入口保存一次。
- 密钥默认保存在系统钥匙串（Keyring）。在没有可用钥匙串的 Linux 或 WSL 上，Syvrio 调用 `systemd-creds --user` 加密保存，密文默认位于 `~/syvrio/credentials/`（也可用 `SYVRIO_CREDENTIALS_DIR` 指定绝对路径），每个条目单独保存为可读文件名（如 `EXA_API_KEY.cred`）并与条目名绑定。换机器或系统账号后需要重新添加密钥。

## 检索、后台任务与人设

- **检索与向量**：在 `memory.toml` 的 `[retrieval]` 设置 `default_limit` 可调整显式 `recall` 默认返回数；聊天自动召回数量由 `[recall].auto_recall` 单独控制。若使用指令型向量模型（如 Qwen3-Embedding），可在 `[retrieval.embedding]` 设置可选的 `query_prefix`（仅作用于查询向量，不影响入库向量）。安装本地向量检索使用 `uv sync --extra local-embed`。
- **后台窗口与批大小（与前台 `chat.context_window` 解耦）**：
  - `[distillation]`、`[maintenance]`、`[dream]` 各自的 `context_window` 默认均为 `200,000` tokens（受当前模型有效上限约束）；
  - 实际分片与批大小由 `[distillation].chunk_max_chars`（默认 `8,000` 字符）、`[maintenance].max_shortlist`（默认 `160` 条），以及 `[dream]` 的 `profile_batch_items / profile_batch_tokens`（默认 `300 / 24,000`）和 `infer_batch_items / infer_batch_tokens`（默认 `80 / 16,000`，按主题聚类）分别控制；
  - 所有后台调用共享 `[background].min_request_interval`（默认 `1.5` 秒）最小请求间隔；
  - Dream（`dream_auto_interval_hours`）与 Maintenance（`interval_hours`）常规周期默认均为一周（`168.0` 小时）；同周期内中断会自动续跑（Dream 默认 `resume_interval_hours = 1.0` 小时，Maintenance 指数退避封顶 1 小时），到达下一周期仍未完成则放弃旧快照、按最新数据重开一轮。
  - Dream 运行中切换模型从下一批生效；失败后换模型再执行 `/dream run` 会沿用本轮固定证据版本继续。
- **Soul 人设与定时备份**：助手人设保存在主库 `soul` 表中，可在 Web **Documents → Soul** 直接编辑。`service.toml` 的 `[backup]` 控制定时主库 `.zip` 快照（`enabled = true`、`interval_days = 7`、`time = "04:00"`、`keep = 4`，不含附件原件），可用 `/backup`、`/backup run` 或 `syvrio backup` 手动查看与触发。备份与还原详见[存储与恢复](storage.md)。

[文档索引](README.md) · [项目首页](../README.md) · [联网搜索](search.md) · [存储与恢复](storage.md)
