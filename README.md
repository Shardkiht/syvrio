<div align="center">

<img src="web/public/syvrio.svg" alt="Syvrio logo" width="112" />

# Syvrio

**让下一次对话，仍然记得你。**

将日常对话中的事实、偏好和计划存入本地 SQLite 记忆库，可审阅、可追溯、可回滚。支持终端对话、私有网页客户端与 MCP。

[![test](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml/badge.svg)](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/syvrio)](https://pypi.org/project/syvrio/)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

**中文** | [English](README.en.md)

</div>

不必每次开启新对话都重新解释自己的偏好和计划：告诉它“我喜欢无糖热饮”，换个会话再问，它会从你的记忆库里查找。你可以在主题浏览器检查事实，通过客户端更正或弃用记录。

![Syvrio Web 先记住无糖热饮偏好，再在新会话里推荐烘焙大麦茶](docs/assets/syvrio-demo.gif)

演示录自实际网页版，使用合成 Vault 和本地模型回放。第二个会话只问“我该点什么喝？”，Syvrio 调用 `recall` 找到第一个会话保存的偏好。[查看召回结果截图](docs/assets/syvrio-demo.png)。

## 快速开始

准备 Python 3.12+、uv 和 Git，在检出的项目目录运行：

```sh
uv sync --frozen
uv run syvrio setup
uv run syvrio chat
```

启动网页客户端（从源码运行需 Node.js 和 Corepack；PyPI 安装已内置静态资源，直接运行 `syvrio web`）：

```sh
uv run python scripts/build_web.py
uv run syvrio web
```

- 默认访问 `http://127.0.0.1:8746/`（可通过 `SYVRIO_WEB_PORT` 修改端口；前后端开发联调使用 Vite `http://127.0.0.1:7987/`）。
- Web、TUI、CLI 和 MCP 共用同一个常驻后端；用 `syvrio backend status|start|stop` 管理生命周期。
- 远程公网临时分享可用 `syvrio web share --domain <域名> --github-id <数字ID>`（基于 ngrok v3 + GitHub 登录校验）；Tailscale 与 systemd 部署、自动更新见 [Web 客户端指南](docs/web.md)。
- 可选 Docker 部署使用 `docker compose -f docker/compose.yml up -d --build`，随后在 Web 中配置供应商与模型；数据、加密凭据和手动升级说明见 [Docker 部署](docs/docker.md)。

## 核心能力

- **跨会话记忆与审阅**：正式记忆按主题存入本地 SQLite，保留来源会话、版本历史与原始日期精度；支持 `memorize`、`recall`、`correct`、`transition`、`deprecate`。Web 顶栏 **Documents** 浏览主题、全部记忆、画像、推断与 Soul 人设，**Inbox** 统一审阅待审事实（Facts）、推断（Inferences）与维护建议（Suggestions），后台任务支持沉淀、Dream 画像更新与重复/矛盾维护扫描。
- **多端并发与可控会话**：不同会话可并行生成，同一会话按队列顺序执行；支持侧栏搜索、置顶常用会话、归档与二次确认永久删除、上下文水球监控与自动压缩、`/undo` 回滚最近回合及原地编辑重发。
- **附件与联网搜索**：每条消息最多 8 个文件（单个 20 MiB、合计 40 MiB），支持文档解析（可选 extra `documents`）与图片预览。联网搜索默认接入本地 `open-websearch`，也支持知乎站内/全网、AnySearch、Parallel MCP、SearXNG 自托管及 Tavily / Exa / You.com，详见 [配置与联网搜索](docs/configuration.md#联网搜索与网页抓取)。
- **本地优先与安全存储**：业务主库位于 `~/syvrio/vault/syvrio.sqlite3`（含记忆、会话、画像、推断、Soul 人设与动态设置 `settings`），附件原件按 SHA-256 去重保存，可重建缓存位于 `~/syvrio/runtime/cache/`；API Key 统一存放在系统凭据库（无 keyring 的 Linux/WSL 使用 `systemd-creds` 加密存入 `~/syvrio/credentials/`）。支持 `~/syvrio/backups/` 定时 `.zip` 主库快照与 `syvrio backup` / `syvrio restore` 备份还原，详见 [架构与存储](docs/architecture.md#存储与恢复)。

## 配置与常用命令

静态部署配置默认位于 `~/syvrio/config/`（入口为 `service.toml`，可用 `--config` 或 `SYVRIO_CONFIG` 指定目录或文件，本地只需写覆盖项）；模型、对话预算、搜索路由与分享等动态设置统一保存在主库 `settings` 表中，完整说明见 [配置与凭据指南](docs/configuration.md)：

| 位置 | 覆盖范围 |
| --- | --- |
| `service.toml` | Vault、Runtime、定时备份 `[backup]` 与受管更新 `[update]` |
| `memory.toml` | 检索与 embedding、自动召回、沉淀、维护与 Dream |
| `search.toml` | 联网搜索本地服务地址、引擎、超时与预算等静态参数 |
| 主库 `settings` 表 | 模型与端点（`llm`）、对话上下文与工具预算（`chat`）、搜索开关与路由顺序（`search_routing`）、分享（`web_share`） |

常用 CLI 命令（完整列表见 `syvrio --help`）：

```sh
syvrio memorize "我喜欢无糖热饮" --topic preferences
syvrio recall "饮品偏好"
syvrio import ./notes          # 预览整理结果，加 --apply 写入
syvrio pending                 # 查看待审项
syvrio maintenance status      # 记忆维护状态（run 触发扫描）
syvrio dream status            # Dream 画像与推断状态
syvrio backup                  # 在线生成主库 .zip 快照（加 DEST 可做含附件离线完整备份）
syvrio update                  # 检查并升级 PyPI 正式版
```

常用会话内斜杠命令：`/new`、`/sessions`、`/rename`、`/model`、`/think`、`/context`、`/compact`、`/undo`、`/import`、`/topics`、`/pending`、`/inferences`、`/profile`、`/dream`、`/backup`、`/update`、`/help`。

### MCP 接入

在支持 stdio 的 MCP 客户端中添加：

```json
{
  "mcpServers": {
    "syvrio": { "command": "syvrio", "args": ["serve"] }
  }
}
```

MCP 提供检索、主题阅读、记忆写入/修正/弃用、待审处理与联网搜索等工具，与常驻后端共用同一 Vault。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [Web 客户端指南](docs/web.md) | Web 交互、REST/SSE API、快捷键、Tailscale / ngrok 部署与自动更新 |
| [Docker 部署](docs/docker.md) | 镜像、Compose、命名卷、加密凭据、健康检查、备份与手动升级 |
| [配置、搜索与凭据](docs/configuration.md) | 配置文件分工、供应商与凭据库、联网搜索与抓取、后台任务、定时备份与 Soul 人设、旧布局迁移 |
| [统一后端架构与存储](docs/architecture.md) | 模块化单体分层、依赖边界、会话调度、SQLite 布局与备份恢复、资源生命周期 |
| [测试规范与快速执行](docs/testing.md) | 测试分层、必跑门禁与本地提速执行指南 |
| [离线评测指南](evals/README.md) | 本地记忆检索与联网搜索聚合质量评测 |

## 开发与验证

```sh
uv sync --frozen                 # 本地向量检索可加 --extra local-embed
uv run ruff check src tests scripts evals
uv run pytest
```

完整开发约定与提交规范见 [AGENTS.md](AGENTS.md)，全部文档入口见 [docs/README.md](docs/README.md)。
