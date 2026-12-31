<div align="center">

<img src="web/public/syvrio.svg" alt="Syvrio logo" width="112" />

# Syvrio

**透明、可治理的个人 AI 记忆与对话系统。**

把你说过的和 AI 猜的分开；区分「记错了」与「后来变了」；撤回对话连带回滚记忆；后台巡检绝不静默篡改。

[![test](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml/badge.svg)](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/syvrio)](https://pypi.org/project/syvrio/)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

**中文** | [English](README.en.md)

</div>

大多数 AI 记忆功能是一个黑盒：模型在后台悄悄写入一堆扁平记录，记错了找不到源头、新旧偏好互相覆盖、撤回消息却擦不掉脏数据、后台整理越跑越乱。Syvrio 把**版本控制、事务一致性与人工审阅闸门**带进个人 AI 记忆与对话——AI 记了什么、凭哪句话推出来的、改过几次、花了多少 Token，全程对你透明且由你拍板。

![Syvrio Web 先记住无糖热饮偏好，再在新会话里推荐烘焙大麦茶](docs/assets/syvrio-demo.gif)

演示录自实际网页版，使用合成 Vault 和本地模型回放。第二个会话只问“我该点什么喝？”，Syvrio 调用 `recall` 找到第一个会话保存的偏好。[查看召回结果截图](docs/assets/syvrio-demo.png)。

## 为什么和常见 AI 记忆项目不一样

| 痛点 | 常见 AI 记忆 / 聊天工具 | Syvrio 的设计 |
| --- | --- | --- |
| **黑盒写入、真假混杂** | 说过的话和模型猜的偏好混在同一张表里，猜错直接污染长期记忆 | **四层物理隔离**（正式事实 / 待审候选 / 模型推断 / 个人画像）；后台蒸馏、Dream 与矛盾巡检只写建议进 **Inbox**，绝不静默修改正式记忆 |
| **记错与变化混为一谈** | 新事实直接覆写旧事实，历史一笔抹掉；模糊时间常被强行补成假日期 | 区分 **`correct`（记错了）** 与 **`transition`（后来变了）**：前者原 ID 修订并保留版本历史，后者用 `supersedes` 串起双向演进链，保留当时成立的旧事实、原始日期精度与地点/情绪上下文 |
| **聊天与记忆两张皮** | 撤回或编辑一条消息只改聊天界面，已经落库的脏记忆永远留着 | **`/undo` 与原地编辑重发连带回滚记忆变更**（经 `undo_effects` 与审计日志裁决冲突），且自动感知正在运行的后台快照 |
| **后台整理边读边改** | 定时全库扫一遍直接覆盖，并发聊天易冲突、报错就丢进度 | **Dream** 与 **Maintenance** 各自锁定固定 `evidence_commit` 只读快照、按批次断点续跑；审批落盘前再跑一次乐观锁版本复核 |
| **割裂与脆弱的对话体验** | 刷新就断流、重试重复发消息、工具执行期间无法补充、多端互锁 | 单一常驻后端驱动 **Web / TUI / CLI / MCP**：多会话并发、断线续流与幂等回执、生成或执行工具中途 `Ctrl+Enter` 无缝插话 |

## 核心特色

- **全链路透明化、可管理**
  - **记忆治理**：Web 顶栏 **Documents** 支持混合语义检索、单条记忆详情、完整 `memory_versions` 版本历史、双向 `supersedes` 演进链、逐句原会话溯源（已归档会话也可只读预览与跳转）、内联上下文（时间/地点/情绪）编辑与手动弃用；**Inbox** 统一审阅待审事实、推断与重复/矛盾维护建议。
  - **开销透明**：全链路记录聊天、上下文压缩及各项后台任务的 LLM Token 消耗，可在 **Settings → Usage** 按总计、供应商、模型与调用来源查看今日 / 本月 / 全部用量；联网搜索的路由优先级、配额、暂停状态与失败回退同样透明可见。
- **区分「记错了」与「后来变了」**
  - `correct` 在原记忆 ID 上修正错误并保留每次提交快照；`transition` 建立状态迁移演进链，保留“过去确实成立的旧事实”及生效区间；`deprecate` 停用不再参与召回的记录。
  - 日期严格保留原话的年 / 月 / 日精度，不伪造未提及的日期；每条推断都绑定生成时引用的事实提交号，事实更新后仍可对照复核。
- **事务级可控对话与不断裂交互**
  - 不同会话可并行流式生成，同一会话按队列顺序执行；发送带幂等回执，断线不等于取消，刷新页面或切换终端按序号续读同一轮回复。
  - 模型生成或批量执行工具期间，按 `Ctrl+Enter` 可直接插话补充，等当前工具批次落盘后自动接进下一轮请求；支持上下文水球监控与自动压缩、`/undo` 连带回滚、原地编辑重发及最多 8 个本地附件（文档解析与图片预览）。
- **诚实的多源联网搜索路由**
  - 默认接入本地 `open-websearch`，同时支持知乎、AnySearch、Parallel MCP、自托管 SearXNG、Tavily、Exa 与 You.com，按供应商风格自动适配自然语言与关键词查询。
  - 不做黑盒相关性重排，支持优先级回退、交错聚合与 **`compare` 双源交叉验证**（相同 URL 不算独立证据），空结果、额度耗尽与未完成交叉验证据实呈现，外部网页资料明确隔离于系统指令。
- **单常驻后端与零锁死数据主权**
  - Web、TUI、CLI 与 MCP 共用唯一持有独占租约的常驻后端，不互相锁库；支持 Soul 自定义人设。
  - 核心真相（记忆、版本链、会话、画像、动态设置）收敛在 `syvrio.sqlite3` 与按 SHA-256 去重的附件对象库，向量索引、搜索缓存与文档解析放在独立可重建缓存中；支持定时在线 `.zip` 热备（带 SHA-256 清单、SQLite 完整性与引用一致性校验）、`syvrio backup` / `syvrio restore` 本机与 Docker 无痛搬机，以及单会话与 Documents 的一键可读 Markdown 导出。

## 快速开始

### 方式一：本地运行（源码 / PyPI）

准备 Python 3.12+、uv 和 Git，在检出的项目目录运行：

```sh
uv sync --frozen
uv run syvrio setup
uv run syvrio chat
```

启动私有网页客户端（从源码运行需 Node.js 和 Corepack；PyPI 安装已内置前端资源，可直接运行 `syvrio web`）：

```sh
uv run python scripts/build_web.py
uv run syvrio web
```

- 默认访问 `http://127.0.0.1:8746/`（可通过 `SYVRIO_WEB_PORT` 修改端口；前后端开发联调使用 Vite `http://127.0.0.1:7987/`）。
- Web、TUI、CLI 与 MCP 共用同一个常驻后端，用 `syvrio backend status|start|stop` 管理生命周期。
- 远程临时公网访问可用 `syvrio web share --domain <域名> --github-id <数字ID>`（基于 ngrok v3 + GitHub 身份校验，并在 **Settings → Remote** 提供三区延迟测速与蓝绿热切线路优选）；Tailscale、systemd 与自动更新见 [Web 客户端指南](docs/web.md)。

### 方式二：Docker 一键部署

```sh
docker compose -f docker/compose.yml up -d --build
```

首次启动无须手写配置文件，打开 Web 界面按引导配置供应商与模型即可；数据卷、AES-GCM 加密凭据、时区（`TZ`）与手动升级说明见 [Docker 部署](docs/docker.md)。

### MCP 接入（与其他 AI 客户端共享同一记忆库）

在支持 stdio 的 MCP 客户端中添加：

```json
{
  "mcpServers": {
    "syvrio": { "command": "syvrio", "args": ["serve"] }
  }
}
```

MCP 暴露检索、主题阅读、记忆写入/修正/弃用、待审处理与联网搜索等工具，与 Web / 终端共用同一常驻后端与 Vault。

## 配置与常用命令

<details>
<summary>查看配置文件分工、CLI 常用命令与会话内斜杠命令</summary>

静态部署配置默认位于 `~/syvrio/config/`（入口为 `service.toml`，可用 `--config` 或 `SYVRIO_CONFIG` 指定目录或文件）；模型、对话预算、搜索路由与分享等动态设置统一保存在主库 `settings` 表中，完整说明见 [配置与凭据指南](docs/configuration.md)：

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
syvrio import ./notes                            # 预览整理结果，加 --apply 写入
syvrio pending                                   # 查看待审项
syvrio maintenance status                        # 记忆维护状态（run 触发扫描）
syvrio dream status                              # Dream 画像与推断状态
syvrio export documents --scope all -o docs.md   # 导出记忆与画像为可读 Markdown
syvrio export session <id> -o chat.md            # 导出单条会话为可读 Markdown
syvrio backup                                    # 在线生成主库 .zip 快照（加 DEST 做含附件完整备份）
syvrio update                                    # 检查并升级 PyPI 正式版
```

常用会话内斜杠命令：`/new`、`/sessions`、`/rename`、`/model`、`/think`、`/context`、`/compact`、`/undo`、`/import`、`/topics`、`/pending`、`/inferences`、`/profile`、`/dream`、`/backup`、`/update`、`/help`。

</details>

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [产品需求与路线图](docs/product.md) | 产品定位、用户场景、核心能力验收口径与路线图 |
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
