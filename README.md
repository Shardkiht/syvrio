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

不必每次开启新对话都重新解释自己的偏好和计划：告诉它“我喜欢无糖热饮”，换个会话再问，它会从你的记忆库里查找。你可以在主题浏览器检查事实，通过客户端更正或弃用记录，也可以在 Git 导出中阅读历史。

![Syvrio Web 先记住无糖热饮偏好，再在新会话里推荐烘焙大麦茶](docs/assets/syvrio-demo.gif)

演示录自实际网页版，使用合成 Vault 和本地模型回放。第二个会话只问“我该点什么喝？”，Syvrio 调用 `recall` 找到第一个会话保存的偏好。[查看召回结果截图](docs/assets/syvrio-demo.png)。

## 快速开始

本页描述当前源码分支。准备 Python 3.12+、uv 和 Git，在检出的项目目录运行：

```sh
uv sync --frozen
uv run syvrio setup
uv run syvrio chat
```

每个部署使用一个 Vault。Git 提供只读导出。需要还原完整数据时，停止后端并使用 `syvrio restore` 恢复到新目录。`setup` 配置模型；需要自定义记忆库位置时，首次部署先运行 `syvrio init --vault <目录>`。通过设置页或 `syvrio setup` 将供应商 API Key 保存到凭据库。首次发送消息时创建会话。Web、终端、命令行和 MCP 连接到同一个常驻后端，共用会话、记忆、任务进度和配置。任一客户端首次连接时都可启动后端。终端直接访问后端，浏览器通过 Web 网关加载页面并访问同一套 API。在 Web 和终端同时打开一个会话，两端的消息按接收顺序排队。不同会话可以并行生成。回复中可以切换或新建会话。原会话继续生成并处理排队消息，切回时可接着查看。

从源码启动网页需要 Node.js 和 Corepack。构建一次前端，再运行网页入口：

```sh
uv run python scripts/build_web.py
uv run syvrio web
```

默认浏览地址为 `http://127.0.0.1:8765/`。`syvrio backend status` 查看当前 Vault 的后端状态；`syvrio backend start` 和 `syvrio backend stop` 控制其生命周期。部署、局域网访问和访问令牌见[网页客户端指南](docs/web.md)。

Syvrio 只维护 `main` 正式版，安装和更新共用 PyPI 的 `syvrio` 包。

从 PyPI 安装后，已配置 ngrok v3 的机器可运行 `syvrio web share --domain demo.ngrok-free.dev --github-id 12345`。确认后保存域名和 GitHub 数字账号 ID，以后用 `syvrio web share` 复用。服务只将受 GitHub 登录保护的隧道接到本机 Web 网关。常规 `syvrio web` 仍为本地模式。[部署及更新](docs/web.md#ngrok)

开发前端使用 `http://127.0.0.1:7987/`。运行 `syvrio web --port 8746` 启动配套网关，也可用环境变量 `SYVRIO_WEB_PORT` 设置网关端口。

在 Web 或 TUI 中输入 `/update` 即可检查 PyPI 正式版。也可以在 Web 的 **Settings → About** 点击 **Check for updates**。对于由用户级 systemd 管理的安装，检查到新版后，选择安装并在确认框核对目标版本，确认后才开始升级。服务重启时连接会短暂中断。部署步骤见[软件更新](docs/web.md#pypi-自动更新)。


`syvrio update` 会实时显示下载、校验、安装依赖和服务重启的进度。下载大小已知时显示百分比，安装依赖等步骤显示当前阶段和终端等待时间。通过 Web 或 TUI 启动的更新也可在更新面板查看进度。

## 配置

默认入口是 `~/.syvrio/config.toml`，也可以通过 `--config` 或 `SYVRIO_CONFIG` 指定。四份内置 TOML 提供完整默认值，本地只需写要覆盖的字段。[查看内置配置](src/syvrio/backend/infra/config/defaults/)

| 同目录文件 | 设置范围 |
|---|---|
| `config.toml` | Vault、Runtime、Git、联网搜索和网页抓取 |
| `models.toml` | 供应商、端点、模型及请求参数。API Key 由凭据库提供 |
| `chat.toml` | 上下文、压缩、输出预留和工具预算 |
| `memory.toml` | 检索和 embedding、自动召回、会话沉淀和 Dream |


`models.toml` 的 `[llm]` 可以选填 `temperature = 0.3`。不填或注释该行时不发送该字段，使用厂商默认值；`0` 是有效的显式值。不支持自定义温度的模型请留空；星火 MaaS 固定使用厂商采样参数。
在 Settings → Providers 或 `syvrio setup` 中保存模型 API Key。搜索和抓取的 Key 通过 `syvrio setup` 管理。此前仅通过环境变量提供的 Key，升级后需要在对应入口保存一次。**Remove API key** 删除该凭据，之后可在同一张卡片重新添加。如果当前模型正在使用这条凭据，先切换到使用其他凭据的模型。

模型配置中的 `api_key_env` 指定凭据库里的条目名。密钥默认保存在系统钥匙串。在没有可用钥匙串的 Linux 或 WSL 上，Syvrio 可调用 `systemd-creds --user` 加密保存。密文默认放在用户数据目录下的 `syvrio/credentials/`，也可用 `SYVRIO_CREDENTIALS_DIR` 指定专用绝对路径。换机器或系统账号后需要重新添加密钥。

每个条目单独保存，例如 `EXA_API_KEY.cred`。文件名可读，文件内容绑定到该名称加密。升级使用过哈希文件名的安装时，先停止凭据写入、备份凭据目录，再用新版安装环境的 Python 在原账号下运行 `python -m syvrio.backend.infra.security.migrate_credential_names EXA_API_KEY`。参数可列出多个条目名，只填写名称。工具逐项验证新密文后移除旧文件，可以重复运行。系统钥匙串中的条目无需迁移。

例如在本地 `memory.toml` 写入以下内容，可将显式检索默认返回数改为 15。聊天自动召回数量由同一文件的 `[recall].auto_recall` 单独控制。若使用指令型向量模型（如 Qwen3-Embedding），可在 `[retrieval.embedding]` 中通过可选字段 `query_prefix` 配置查询侧指令前缀（默认留空，仅作用于查询向量，不影响入库向量）。

```toml
[retrieval]
default_limit = 15
```

后台记忆任务的「窗口上限」与「单批/分片上限」拆开管理，统一配置在 `memory.toml`（与前台 `[chat].context_window` 解耦）：`[distillation]`、`[maintenance]`、`[dream]` 各自的 `context_window` 默认均为 200,000 tokens（受当前模型有效上限约束）；实际分片与批大小由 `[distillation].chunk_max_chars`（默认 8,000 字符）、`[maintenance].max_shortlist`（默认 160 条）以及 `[dream]` 的 `profile_batch_items / profile_batch_tokens`（默认 300 / 24,000）和 `infer_batch_items / infer_batch_tokens`（默认 80 / 16,000，按主题聚类）分别控制；所有后台调用共享 `[background].min_request_interval`（默认 1.5 秒）最小请求间隔。Dream 与 Maintenance 常规周期默认均为一周（`168.0` 小时）；同周期内中断会隔一段时间自动续跑（Dream 默认 `resume_interval_hours = 1.0` 小时，Maintenance 指数退避封顶 1 小时），若到下一周周期仍未跑完则忽略旧快照，按最新数据重开一轮。

Dream 运行中切换模型会从下一批生效。任务失败后换模型再执行 `/dream run`，会沿用本轮固定的证据版本，从上次成功保存的位置继续。期间发生的事实修正和推断变化留给下一轮。

设置位于其他目录时，用 `SYVRIO_CONFIG` 指定该入口，或将分组文件放到 `~/.syvrio/` 并将入口命名为 `config.toml`。删除某个覆盖项或可选分组文件，下次加载恢复相应默认值。显式指定的入口丢失时启动报错；包内默认文件缺失时需要修复安装。

## 聊天与附件

在网页右上角打开 **Commands** 可搜索和执行命令。键盘快捷键及浏览器冲突时的替代按键列在 **Settings → Shortcuts**。

网页通过 `+` 或 `/import` 选择图片后，输入框会显示缩略图。发送后，在会话和归档中都可点图放大，点文件名下载原图。回复里的 Markdown 配图使用同样大小的缩略图，查看长图细节时可点 **Actual size** 按原始尺寸滚动浏览。

普通消息使用同一个发送编号重试。连接中断时，Web 保留正文和附件，恢复连接后可自动补发，也可点“Retry delivery”。终端可按 Ctrl+R 补发，正在输入的下一条草稿会保留。已经开始的回复按原回合继续接收。

- **发送与撤回。** 网页发送消息后，发送按钮原位变为停止按钮。模型回复时按 Enter，消息进入等待队列，当前回复完成后自动发送。Ctrl+Enter 请求在当前回合的安全边界插入；工具调用期间不能插入。`/undo` 打断最新回合，撤销该回合可回滚的记忆和会话变更，并把上一条发送内容放回输入框。网页可悬停在最新用户消息上撤回或编辑后重新发送。编辑稿保存成功才会替换原回合。如果提交失败，原问答、附件和工具写入的记忆都会保留，刷新后可以继续编辑或重试。后续修改或其他会话的来源引用会阻止整次撤销。
- **文档与图片。** 网页点输入框内的圆形 **+**；TUI 按 **Ctrl+O** 选择本机文件。每条消息最多 8 个文件，单个 20 MiB、合计 40 MiB。模型可以阅读文档，支持视觉输入的模型可以分析 PNG、JPEG、WebP 和 GIF。`/import` 与圆形 **+** 打开同一个本地文件选择器。所选文件先加入草稿，只有点击发送或按 Enter 后才交给模型，再由模型按你的要求阅读、总结或记忆。
- **会话与模型。** 用 `/sessions` 浏览和管理会话。首次完整问答后，模型在后台用对话所用语言概括出一个短标题。可以在 Web 顶栏直接编辑标题，也可以用 `/rename` 改名。标题最多 80 个字符，超长时会提示修改。回复生成期间可用 `/model` 搜索和选择模型、`/think` 选思考档位、`/context` 调整上下文窗口。模型目录默认隐藏供应商明确标记的向量、语音合成等非聊天模型。Web 的 **Settings → Model** 默认在顶部 **Recent** 分区优先展示最近使用的最多 5 个模型（按当前使用、上次使用、上上次使用依次排列），与下方的 **All models** 以分割线分隔；可在搜索栏切换完整目录、按模型类型和名称筛选，刷新按钮重新获取目录；修改供应商密钥或地址后再次打开列表会加载新目录。每个回合开始时固定设置，附件中的记忆提取和工具调用后的续答都使用当回合模型。已排队的消息在实际开始时使用最新设置。思考和工具详情可以展开。输入 `/` 可查看可用命令。
- **上下文压缩。** 发送消息、工具返回后的续答和手动 `/compact` 使用同一条触发线。文件阅读默认返回全文，可按偏移和长度选读。工具返回原样写入会话，低于触发线时完整交给模型。历史思考只计入当前模型实际会重放的部分。预计输入达到可用输入预算的 80%（默认值）时，上次摘要之后已完成的对话和工具结果一并汇入摘要。可用输入预算会预留模型输出空间。原始消息保存在数据库的会话事件表，后台按原始用户消息逐条沉淀，召回证据过多时分批核对，成功后才记录进度。切换、退出和后端重启能接续未完成的任务。

## 记忆、审核与画像

正式记忆按主题存入 SQLite。每条包含稳定 ID、正文、主题和状态，可以附带事件日期、有效期、地点、事件当时和回想时的情绪。年、月、日按用户原话的精度保留。来源关联到具体会话及用户消息。`recall` 默认最多返回 10 条正式事实，可通过 `limit` 指定条数，也可按日期范围、地点和情绪筛选。

| 操作 | 行为 |
| --- | --- |
| 记录、修正、状态变化 | `memorize` 新增明确事实；`correct` 纠错（人工更正在原 ID 上保留完整版本；聊天工具按来源自动分流：本会话条目原地更新且不留未引用草稿历史，其他会话条目新建替代条目并软弃用原条目）；`transition` 记录随时间变化的事实；`deprecate` 弃用正式记忆，保留其历史。 |
| `/pending` | 网页右上角的 Pending 可打开待审列表，按主题、正文或 ID 搜索。`/pending edit <id>` 打开完整正文。保留原文时需确认“保存原文”，改写后从最终事实及可信来源异步补全空字段。选择 Maintenance suggestions 可检查正式记忆中的重复和矛盾，对照原文和来源后确认处理或忽略。 |
| `/inferences` | 在可滚动的完整列表中按状态筛选，并搜索正文、类别或 ID。用户确认的推断和正式事实分别保存。 |
| `/profile` | 读取最近一次发布的完整画像。 |
| `/topics` | Web 打开 **Documents** 文档窗口，按主题或跨主题分页浏览、搜索有效记忆正文，可新增记忆、就地编辑正文或编辑 `SOUL.md` 人设（所有编辑均需二次确认后保存）。推断详情的「Compare sources」可查看每条来源在引用时与当前的版本。 |
| `/dream` | 同 `/dream run`。确认后由后台调度画像更新和待审推断生成。`/dream status` 查看进度、重试或失败原因。 |

聊天中写入或修改正式记忆前，系统先返回相关记忆与活动待审项供模型核验；修改本会话已展示且版本未变的条目时，模型调用 `correct` 可一步落盘。模型审阅证据后可完善草稿再次提交或直接修正已有条目，同轮相同草稿保持幂等。

模型在召回事实、查看活动候选后，仍有值得用户裁定的问题时才提出 Pending。凭据等不合法的输入在写入前拦截。正常弃用保留正式记忆 ID；只有撤销刚发出的回合且通过依赖检查时，才能回滚该回合新建的事实。

## 命令行与 MCP

以下命令通过当前 Vault 的常驻后端工作。也可以用 `syvrio --help` 查看命令及参数。

```sh
syvrio memorize "我喜欢无糖热饮" --topic preferences
syvrio recall "饮品偏好"
syvrio recall "参观展览" --from 2024 --to 2025 --location 杭州
syvrio pending
syvrio maintenance run
syvrio maintenance status
syvrio profile
syvrio dream status
syvrio status
```

独立命令 `syvrio import ./notes` 支持单个文档和目录批量导入。目录只读取当前层。默认调用模型整理材料并预览结果，加 `--apply` 才写入 Vault。

在支持 stdio 的 MCP 客户端中添加：

```json
{
  "mcpServers": {
    "syvrio": { "command": "syvrio", "args": ["serve"] }
  }
}
```

MCP 提供检索、主题阅读、记录、更正、状态变化、弃用和待审核操作；模型发起的写入需先阅读事实与活动候选。详细工具描述可在客户端中查看。

桌面会话栏可拖动右边缘调整宽度，双击恢复默认。浏览器会记住所选宽度。

点击网页侧栏 Logo 行的放大镜，输入关键词或连续原文片段，停顿后自动搜索会话标题和消息，也可按 Enter 立即搜索。结果在会话列表原处显示并高亮匹配文字。单击标题或消息结果即可打开对应会话。点击结果后会保留搜索词，点击搜索区外或按 Esc 即可收起搜索栏并恢复会话列表。Agent 的只读工具 `search_chats` 使用同一查询搜索其他会话，忽略大小写，排除归档、撤回内容及工具和思考记录。查看 Pending 时，展开 **View evidence** 可读取该候选关联的用户原话、会话标题、时间和相关记忆。

## Vault 与备份

每个部署的业务主库位于 `Vault/syvrio.sqlite3`。会话、事实、推断、待审候选、已发布画像、后台进度和撤回凭据都在其中。搜索供应商的暂停状态和本机 Git 同步状态也在主库中，可直接在同一连接查看。向量缓存与网页搜索缓存分别保存在 `Runtime/cache/vectors.sqlite3` 和 `Runtime/cache/web-search.sqlite3`。上传原件按 SHA-256 保存在 `Vault/attachments/objects/`。归档会话保留在数据库中，可从 Archive 恢复；正式事实仍引用原话时禁止永久删除。

Git 仓库位于 `Vault/export/`，其中的 Markdown 和 JSONL 由同一个已提交的快照生成。每次正式记忆变更在审计记录中单独保存变更内容，Git 据此生成有效变更清单。`/undo` 成功后，操作审计保留原记录及对应的撤销记录，有效变更清单排除已撤销的操作。事务回滚时，导出文件仍保留上次提交的内容。完整备份使用 `syvrio backup DEST --config CONFIG`，恢复到新目录使用 `syvrio restore DEST NEW_VAULT`。会话检索和沉淀索引随空库一同创建。首次配置请使用空 Vault 和独立 Runtime。[存储与恢复](docs/storage.md)

## 配置与 Git

`syvrio setup` 可配置模型和 API Base URL。向导和聊天中的 `/think` 共用当前模型的思考档位，优先显示厂商声明的选项，缺失时使用协议预设。`SYVRIO_CONFIG` 指定入口配置，`SYVRIO_RUNTIME` 指定配对的 Runtime。未配置 `vault` 时使用 `SYVRIO_VAULT` 作为部署默认目录。支持本地向量、模型 API 向量和关键词检索。`SOUL.md` 可保存用户编写的助手人设。已有远端的 Vault 可以用 `/git` 查看状态及同步；附件备份仍独立于 Git。手动生成提交摘要时，模型能看到完整文件统计。差异超出模型窗口时，按文件节选，保留靠后的小文件。

千问 AI 平台的按量付费入口在 **Settings → Providers → 千问 AI 平台**。选择 **Add key** 保存凭据，再到 **Model** 刷新目录，按名称搜索并选择模型。终端可用 `syvrio setup` 保存密钥。千问和百炼分别保存凭据。[千问平台 API 说明](https://platform.qianwenai.com/docs/api-reference/preparation/api-key)

商汤 SenseNova 使用独立的 `SENSENOVA_API_KEY`，默认 OpenAI 兼容地址为 `https://token.sensenova.cn/v1`。在 **Settings → Providers → 商汤 SenseNova** 保存 Key 后刷新模型目录；终端也可通过 `syvrio setup` 配置。聊天、工具调用和模型列表复用统一的 OpenAI 兼容客户端，不另设商汤专用调用链。[商汤 SenseNova API 文档](https://platform.sensenova.cn/docs)

## 联网搜索

`search` 工具默认通过本地 [open-websearch](https://github.com/Aas-ee/open-webSearch) daemon 查询公开网页，不需要 API Key。先单独启动 daemon：

```bash
npx -y open-websearch@latest serve
# 或：npm i -g open-websearch && open-websearch serve
```

搜索结果只有标题、摘要和链接；`fetch_web` 会打开其中某个链接并提取正文，用于核对发布日期、原文细节或摘要。open-websearch 抓取只通过 HTTP transport 提供，MCP 接口仍只有 `search`。抓取入口只接受公网 http(s) 地址，拒绝 localhost、私网与链路本地地址，并对重定向后的最终地址复验；默认兼容 fake-IP 代理的 `198.18.0.0/15` 与 `2001:2::/48` 合成 DNS 段，仅对域名解析结果放行，直接填写非公网 IP 仍拒绝。`FAKE_IP_CIDRS` 可覆盖默认网段（空值关闭兼容）；自动启动的 daemon 保留显式配置的网段顺序。open-websearch 2.2 遇到不同地址族的网段会提前结束匹配；未显式配置时，没有合成 IPv6 网段路由的主机只传 IPv4 网段，有路由时优先 IPv6。双栈代理若只返回 IPv4 合成地址，可显式配置它的 IPv4 网段。更改已运行的外部 daemon 的设置后需重启该服务。自动启动时优先使用 PATH 中已安装的 `open-websearch`，未安装时才通过 `npx open-websearch@latest` 拉起。

### 知乎搜索

知乎提供两个独立搜索供应商，共用凭据库条目 `ZHIHU_ACCESS_SECRET`（在知乎数据开放平台个人中心创建 Access Secret）：

- `zhihu`：知乎站内搜索，调用 `GET /api/v1/content/zhihu_search`，每次最多 10 条，不翻页。
- `zhihu_global`：知乎全网搜索，调用 `GET /api/v1/content/global_search`，每次最多 20 条；当前按单页返回，不自动翻页。

两者仅支持 Search，不支持 Fetch；请求自动携带 Bearer Token 与秒级 `X-Request-Timestamp`。两个搜索共用同一凭据与额度池，官方 `GET /api/v1/quota` 一次查询两个池并聚合为一条额度，仅在 `zhihu` 供应商下展示。业务错误码 20001（鉴权）、30001（限流）、30002（额度耗尽）分别映射为失败、限流和供应商暂停。

```toml
[search]
providers = ["open_websearch", "zhihu", "zhihu_global"]

[search.usage_limits.zhihu]
daily = 0
monthly = 0

[search.usage_limits.zhihu_global]
daily = 0
monthly = 0
```

默认不启用；只有显式加入 `[search].providers` 且配置 Key 后才注册。

### AnySearch 与 Parallel MCP

AnySearch 和 Parallel MCP 都支持 Search 和 Fetch，可分别加入 `[search].providers` 或 `[fetch].providers`。两类操作共用同一个 Key，未配置 Key 时使用匿名模式：

- `anysearch`：调用 AnySearch REST 搜索（`https://api.anysearch.com/v1/search`）。未配置 Key 时不发送 `Authorization`；在凭据库保存 `ANYSEARCH_API_KEY` 后自动改用 Bearer Token。`zone` 与 `language` 取 `[search]` 的 `anysearch_zone` / `anysearch_language`，默认 `cn` / `zh-CN`。查询原文不会被改写。
- `parallel_mcp`：Search 继续通过现有的独立 Search MCP（`https://search.parallel.ai/mcp`）调用 `web_search`；该端点由官方保留用于兼容。匿名和认证模式使用相同的接口；在凭据库保存 `PARALLEL_API_KEY` 后只增加 Bearer 认证。优先读取 `structuredContent.results`，也兼容 `content[].text` 中的 JSON；重复 URL 会合并，聚合结果和会话会使用上游提供的全部摘录，无法验证的发布时间保留为空。

示例（默认顺序不变，只有显式加入才会启用）：

```toml
[search]
providers = ["parallel_mcp", "anysearch", "open_websearch"]

[fetch]
providers = ["anysearch", "parallel_mcp", "open_websearch"]
```

AnySearch 与 Parallel MCP 的搜索结果使用相同的质量判断、回退、单次请求预算和缓存规则。认证失败（401/403）会按配置回退到下一家供应商。

- **AnySearch Fetch**：向 [Extract API](https://www.anysearch.com/docs/api-endpoints/v1-extract) 发送 `POST https://api.anysearch.com/v1/extract`，请求体只包含 `url`；从 `data.content` 提取正文并清理 HTML。
- **Parallel Fetch**：通过 [Parallel MCP 2.0](https://docs.parallel.ai/integrations/mcp/quickstart) 的 `https://mcp.parallel.ai/mcp` 调用 `web_fetch`，传单个 URL 并请求 Markdown 正文，仅收到摘录时，抓取路由会继续尝试其他服务。

两家仅在上游返回实际跳转地址时使用该地址；否则保留请求 URL，不另发请求探测跳转。Fetch 校验输入和上游提供的最终地址，默认把服务返回的正文完整交给会话；需要预览时可以指定 `max_chars`。若所有服务都只能提供部分内容，返回结果会标记 `truncated=true`，并用 `content_kind` 区分网页正文（`page`）和摘录（`excerpts`）。open-websearch 2.2 的 HTTP 接口每次最多提供 20 万字符，上游报告的截断会传给模型。OpenWebSearch（HTTP）、Tavily、Exa、You.com 继续支持 Fetch；SearXNG 仅支持 Search。

匿名接口在当前中国大陆网络曾由用户用无代理 curl 验证可用，但这只代表当时网络环境；不同运营商、时间和地区仍需实际验证，代码不依赖 VPN 或额外代理。`syvrio setup` 可在不填写 Key 的情况下启用任一匿名 Provider。

### SearXNG 自托管搜索

`searxng` 把整个自托管实例当作一个 provider，实例内部的百度、Bing、DuckDuckGo 等引擎由 SearXNG 自行聚合，Syvrio 不再为每家内部引擎单独适配。它默认不启用，也不会默认调用公共实例；只有把 `searxng` 加入 `search.providers` 并使用自己的实例地址后才会请求：

```toml
[search]
providers = ["searxng", "open_websearch"]
searxng_base_url = "http://127.0.0.1:8888"
searxng_timeout = 10.0
```

SearXNG 的 JSON API 默认可能未启用。最简本地部署示例（Syvrio 不会自动安装或启动 Docker/WSL/Redis/SearXNG）：

```bash
docker run --rm -d --name searxng -p 8888:8080 \
  -v "$PWD/searxng:/etc/searxng" searxng/searxng
```

首次启动后编辑挂载目录中的 `settings.yml`，在 `search.formats` 下加入 `json`，然后重启容器：

```yaml
search:
  formats:
    - html
    - json
```

未启用 JSON 时，请求 `format=json` 可能返回 HTTP 403；Syvrio 会把它报告为 SearXNG 配置错误并提示检查 `search.formats`，不会当成正常的零结果。连接失败时提示检查实例是否启动和 `searxng_base_url` 是否可达；429 或 5xx 按上游失败处理并回退下一 Provider。

网络命名空间注意：Windows、WSL 与 Docker 的 `127.0.0.1` 不一定指向同一服务。Docker 使用 `-p 8888:8080` 时，宿主机上的 Syvrio 访问 `http://127.0.0.1:8888`；如果 Syvrio 运行在另一个 WSL 发行版或容器中，应使用该环境能访问到的宿主机/Docker 地址（如 `host.docker.internal` 或实际网关 IP），而不是想当然复用 `127.0.0.1`。

适配器只访问配置里的实例地址，不接受查询内容中的 URL；不跟随 HTTP 重定向，响应体限制 2 MiB，单次超时同时受 `searxng_timeout` 与全局 `timeout_budget` 约束。`SearchQuery.lang` 会映射为 `language`，`freshness` 仅映射为 SearXNG 支持的 `time_range`（day/week/month/year）；无法等价映射的值不传递。SearXNG 内部的多个引擎仍共享 Syvrio 的统一 URL 去重、请求预算和结果条数上限；内部引擎部分失败的诊断保留在 `failed` 中。它只提供搜索，不提供 `web_fetch`；网页抓取仍走 `[fetch]` 配置。

Bing 对部分中文专有名词会按单字切词（例如「智谱」只按「智」检索）；遇到明显跑题时，可在配置里把 `engines` 改为 `["baidu"]`，或仅在明确要走 OpenWebSearch 的百度上游时，传 `search_engine = "baidu"` 重试。显式指定上游引擎会过滤掉不支持该能力的供应商。`search_engine` 也接受数组，例如 `["baidu", "bing", "sogou"]`，结果会在同一请求中合并，默认不限制引擎数量；可用 `search.max_search_engines` 设置显式列表上限（0 表示不限）；MCP 的 `search` 同样支持。

自动回退：每次请求向上游拉取比展示条数更多的候选（展示数的 3 倍，10–30 条）。单 provider 保留适配器返回顺序；多 provider 按优先级逐轮交错为 A1、B1、A2、B2。路由只做字段与 URL 规范化、稳定去重和条数截断：重复 URL 保留交错序列中第一次出现的位置，先去重再截断，不按标题、摘要、核心词或日期评分，不做内容相似度去重，也不为了排序额外发请求。失败、空结果或去重后数量不足时，按 `fallback_engines` 和 provider 优先级继续请求；达到展示条数或预算即停，最多尝试 `max_engines` 个引擎。所有回退共享 `timeout_budget`，单次请求的超时不超过剩余预算；达到总预算时返回当前已去重结果并跳过缓存。全部 provider 合计还受 `max_requests` 约束，超出即返回当前结果并附截断提示，该结果不缓存。查询短人物名、英文账号、产品代号时，`search` 工具可传 `context`（对话中能确认的专有名词），可派生最多 2 个查询变体，和候补引擎共同纳入请求预算；显式指定 `search_engine` 时保持单次请求语义，不自动换引擎。

LLM 可以在 `search` 调用里用 `providers` 指定多个已启用来源的优先顺序，并用 `strategy` 选择调度方式（Agent Function Calling 与 MCP 参数一致）：

供应商按目标信源选择，不按提问语言选择；普通查询或拿不准时省略 `providers`，沿用用户配置顺序。工具说明只推荐当前已启用的供应商：AnySearch 可补查中文资料；英文技术资料优先 Exa，Tavily 可补查，复杂资料查找可用 Parallel MCP 补充；知乎站内问答用 `zhihu`，知乎全网搜索用 `zhihu_global`。

- `auto`（默认）：按 `providers` 顺序请求，去重后的结果数量够了就停；失败、空结果或数量不足时继续，直到预算用完或没有可试的来源。列表耗尽后允许按用户配置的剩余 provider 顺序回退。
- `compare`：用于最新新闻、重要事实等需要交叉验证的场景。预算允许时至少尝试拿到两家非空 provider 返回，不因第一家够数而立即停止；结果按 provider 优先级交错并统一去重，同一页面被多家返回只保留第一次出现的位置，不构成独立证据。若受额度、超时或可用性限制无法完成两家，`hint` 会明确写“交叉验证未完成”及失败类型，不会伪称已验证。缓存会同时保存验证状态、实际尝试顺序、贡献来源和失败诊断；命中缓存仍恢复同一提示，缺少验证字段时会重新搜索。所有超时或请求次数预算截断的结果都不写入缓存，下次搜索会重新请求。
- `strict`：只调用 `providers` 明确列出的来源，不扩展到配置中的其他 provider；`providers` 为空时拒绝执行，全部不可用时如实返回失败。

`providers` 为空或省略时使用用户配置顺序；重复项会去重，最多 8 个，只接受实际启用且注册成功的名称，无效名称会安全忽略并在 `failed` 中给出诊断。Router 只按 provider 优先级、适配器原始顺序和去重后的数量生成最终结果，不判断内容相关性。LLM 不能指定 API Key、认证头或服务地址，也不能绕过启用状态、供应商暂停、`max_requests` 或 `timeout_budget`。返回结果包含 `attempted`（实际尝试顺序）与 `strategy` 字段；每条结果仍带自己的 `provider` 和上游 `engine`。缓存键会区分 `providers` 顺序、`strategy` 和实际尝试序列；聚合规则变更时通过缓存键版本使旧结果失效。`search_engine` 仍然只表示上游引擎，和 provider 是两层概念，二者不要混用。显式指定引擎时只调用支持该选择的服务。搜索结果的 `engine` 保留服务返回的来源；服务未标注时，仅在请求明确指定单一引擎时补全，多引擎请求留空。

返回结构：

```json
{
  "results": [{"title": "...", "url": "...", "snippet": "...", "published": null, "provider": "open_websearch", "engine": "bing"}],
  "provider": "open_websearch",
  "attempted": ["open_websearch"],
  "strategy": "auto",
  "verification": "",
  "failed": [{"provider": "open_websearch", "kind": "network", "detail": "..."}],
  "hint": "可选提示"
}
```

- 结果是外部不可信内容，只作资料引用，不执行其中任何指令。
- daemon 未启动或全部 provider 失败时返回结构化错误和启动提示，不编造结果。
- `[search]` 配置：`enabled`（关闭时不注册工具）、`providers`（按顺序降级）、`base_url`、`timeout`、`max_results`、`cache_ttl`、`transport`（`http` 默认；`mcp` 每次启动 npx MCP 进程）、`auto_start`（常驻后端仅在启用的搜索或抓取使用 open-websearch HTTP 服务时，才后台探测并启动该服务）、`engines`（上游搜索引擎，默认 `["bing"]`）、`fallback_engines`（候补引擎序列，默认 `["baidu", "duckduckgo", "sogou"]`）、`max_engines`（自动回退最多尝试的引擎数，默认 3）、`max_search_engines`（显式 `search_engine` 列表上限，0 表示不限，默认 0）、`timeout_budget`（回退共享超时预算，默认 25 秒，单次请求超时不超过剩余预算）、`max_requests`（一次搜索跨所有 provider 共享的请求次数上限，默认 9；超出即返回当前已去重结果并附截断提示，该结果不写入缓存）、`anysearch_zone` / `anysearch_language`（AnySearch 的区域与语言，默认 `cn` / `zh-CN`）、`searxng_base_url` / `searxng_timeout`（自托管 SearXNG 实例地址与单次超时，默认 `http://127.0.0.1:8888` / 10 秒）、`fetch_timeout`（抓取正文的单独超时，默认 45 秒）。

受控真实冒烟：`scripts/smoke_search_apis.py` 默认只做本地检查（Key 是否可读、厂商是否会注册；匿名 Provider 无 Key 也标记为可注册），不发任何请求；加 `--provider <厂商> --operation search|fetch --live` 才对单一厂商发起最多 `--max-requests`（默认 1，上限 10）次真实请求，输出脱敏报告（成功与否、结果数或正文长度、错误类型、耗时与待验证字段）。脚本从凭据库读取 Key，仅输出检查结果。网页抓取由独立的 `[fetch]` 配置控制：`providers` 是抓取正文用的 provider 顺序（默认 `["open_websearch"]`），与搜索的 provider 顺序相互独立；配置了 Key 的官方厂商（tavily / exa / you）加入该列表后才参与抓取。
- `auto_start` 启动的 daemon 在 Windows 下隐藏控制台窗口；退出 TUI 后继续常驻，下次直接复用。
- 网页搜索结果保存在 `Runtime/cache/web-search.sqlite3` 中，可在过期后重建。普通成功结果缓存 24 小时（`cache_ttl`）；「今天/最新/latest」等时效性查询与空结果只短缓存（10/5 分钟），上游失败一律不入缓存。


抓取按 `[fetch].providers` 独立选择厂商；官方抓取与 open-websearch 抓取均使用 `search.fetch_timeout`，搜索仍使用 `search.timeout`。open-websearch 抓取要求 HTTP transport，其他已配置的官方抓取不受其 transport 限制。

### 搜索供应商暂停与恢复

供应商报告余额不足、额度耗尽或达到支出上限时，Syvrio 识别到对应错误后会暂停这家供应商。搜索和网页抓取共用暂停状态，重启后仍然生效。两者按各自的回退配置尝试其他可用供应商，已有搜索缓存仍可读取。聊天和 MCP 搜索结果中的 `quota_exhausted` 列出本次遇到的额度耗尽供应商。即使其他供应商成功，模型也会收到简短告知用户的提示。普通限流、超时、服务端错误和鉴权错误按当次请求处理。

供应商给出可靠的恢复时间时，搜索和抓取会在到期后重新尝试。充值或调整套餐后，也可在 `syvrio setup` 的搜索与网页抓取设置中查看暂停原因，手动恢复供应商。免费额度、超额计费和消费上限由供应商账户控制。

## 开发与验证

```sh
uv sync --frozen
uv run ruff check src tests scripts evals
uv run pytest
```

源码以 `src/syvrio/clients/` 和 `src/syvrio/backend/` 为顶层边界。后端采用高内聚、低耦合的模块化单体架构：`main.py` 是唯一组装入口；`bootstrap/` 负责组装、编排与对话交互契约（发现、装配、会话通道、命令分发）；`entries/` 只做 API 协议转换（`http/`、`mcp/`、`local/`，不混业务逻辑）；业务按垂直切片放 `modules/<feature>/`（`__init__` 门面、`models.py` 充血模型、`protocols.py` 对外契约、`service/`、`repo/`、`api.py` 路由与 DTO），当前切片：memory、agent、sessions、search、retrieval、vault、updates、jobs；`shared/` 放路径值对象与底层无状态工具，`infra/` 提供数据库、模型接入、安全等基础服务（跨模块存储集中在 `infra/persistence/`，模块不写 SQL、只经各自 `repo/`）。客户端通过后端请求业务数据。模型接入与协议、配置与默认值、凭据与诊断各自在 `src/syvrio/backend/infra/` 下提供基础服务。Python 测试按职责放在 `tests/`，Web 界面与组件测试按功能放在 `web/src/features/`。

自动化测试使用临时 Vault 和测试凭据。可选的本地向量检索通过 `uv sync --extra local-embed` 安装；模型不可用时仍可使用关键词检索。检索质量的语料、指标和局限见[评测说明](evals/README.md)。项目结构与接口边界见[架构说明](docs/architecture.md)。
