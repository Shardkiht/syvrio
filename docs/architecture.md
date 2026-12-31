# Syvrio 统一后端架构

本页描述当前 `main` 的客户端、常驻后端与 SQLite 存储。后端采用**高内聚、低耦合的模块化单体**架构：业务按垂直切片内聚在 `backend/modules/<feature>/`，跨模块只通过门面与协议低耦合协作。

## 分层与运行入口

Web、TUI、CLI 和 MCP 共用一个持有 Vault 的常驻后端。首个客户端通过 `backend/infra/system/endpoint.py`（对外经 `backend/entries/local/client.py` 封装）发现或启动后端，后续客户端复用同一进程。`syvrio backend run` 和自动启动都进入 `backend/composition/server.py`，由它打开本地监听并装配共享 API；顶层对象的创建与注入收敛在 `backend/composition/assembly.py`，`backend/composition/entry.py` 是进程入口。Web 网关提供页面资源、转发 API 请求和事件流。终端和 MCP 直接连接后端。多个客户端可以同时打开同一会话。

一个部署固定一个 Vault 和配对的 Runtime，所有客户端通过入口配置发现后端。后端负责加载分组配置和恢复未完成的配置事务。CLI 的 `syvrio import` 读取用户选定的本机文件，经认证通道上传内容。后端校验整个上传后执行解析、分块、预览或写入，并逐文件返回失败情况。MCP 写入、复核、召回与搜索也通过该通道。离线初始化与附件核验由本机后端维护入口持有 Vault 租约执行。目标 Vault 已在运行时，由该常驻后端核验附件。

| 位置 | 职责 |
| --- | --- |
| `web/`、`clients/web/` | React 页面、静态资源、浏览器 Host/Origin 校验、API 与事件流转发 |
| `cli/` | 顶层命令行总入口与离线运维启动器：`commands.py`（主命令装配与诊断启停）、`admin.py`（`backend`/`serve`/`init`/`restore`/`verify-attachments`/`update`/`web`）、`setup.py`（首次配置向导） |
| `clients/` | 纯客户端层（只依赖 `backend/entries/`）：`commands.py`（走本地协议的 CLI 业务子命令）、`tui/`（Textual 终端界面）、`web/`（本地网关与静态资源） |
| `backend/composition/` | 纯图外装配根与进程生命周期（不含业务逻辑）：`assembly.py`（创建常驻通道顶层对象、注入依赖并承载 `ResidentChannel` 启停与共享状态）、`entry.py`（进程入口与 `create_api_channel`）、`server.py`（本地监听与租约）、`service.py`（`ApplicationService` 容器） |
| `backend/entries/` | API 协议转换层（只依赖 `modules` 门面）：`http/` 共享 HTTP 路由、组合式 `APIChannel`、请求与响应类型、SSE 编码、本机管理接口鉴权；`commands/` 斜杠命令目录（`catalog.py`、`web_commands.py`）、命令分发（`dispatcher.py`）与 Dream 命令处理（`reflection.py`）；`mcp/` FastMCP 工具注册与写入适配；`local/` 本地 CLI/MCP 同步客户端（`client.py`）、RPC 分发（`dispatcher.py`）与共享契约（`contracts.py`） |
| `backend/modules/<feature>/` | 5 个业务垂直切片（`__init__` 门面根、领域 `models.py`、`protocols.py`、`api.py`，按需配 `service/` 或 `service.py`、`repo/`；`modules/contracts.py` 向 `entries/` 统一暴露公共错误与契约）：`chat`（多轮编排/调度/目录/回合流 + 单轮推理与工具调用）、`sessions`（会话账本、历史窗口、附件与回执）、`memory`（事实/待审/推断/画像/Soul + 内部 `retrieval/` 混合检索 + 后台沉淀/Dream/维护，后台任务在启用联网搜索时可按需调用只读 `web_search` 核实时效与真伪）、`search`（联网搜索与抓取路由、供应商适配与配额）、`system`（Vault 离线维护与初始化、在线/定时热备、受管自更新、首次配置与分享设置） |
| `backend/infra/base/` | 依赖图的底（纯叶子，不引用其他 backend 模块）：路径值对象（`paths.py` 的 `SyvrioPaths`）、错误基类与文案、UTC 时间函数、token 估算、HTTP 公共契约（`http_contracts.py`） |
| `backend/infra/jobs/` | 通用后台任务底座：SQLite `jobs` 表检查点存储（`store.py`）、守护周期调度器（`PeriodicTask`）与更新/关机准入闸门（`ResidentActivity`） |
| `backend/infra/persistence/` | SQLite 连接与事务、会话索引、上传附件、完整备份、文件锁；记忆子域的 SQL 存取随切片在 `modules/memory/repo/` |
| `backend/infra/llm/`、`backend/infra/config/` | 模型协议（`infra/llm/protocols.py`）、通用结构化后台调用（`infra/llm/structured.py`）、模型与设置数据类与接入，`SettingsManager` 管理供应商、模型与运行时设置；配置层加载 `defaults/` 内的三份静态默认 TOML（`service/memory/search.toml`），并合并主库 `settings` 表中的动态设置（`llm`/`chat`/`search_routing`/`web_share`） |
| `backend/infra/security/`、`backend/infra/system/`、`backend/infra/observability/` | 凭据保护；系统命令、hosts 映射、进程租约、常驻端点发现（`endpoint.py`）与客户端诊断启动（`diagnostics.py`）；日志诊断与耗时记录 |

严格单向相邻分层（含 `TYPE_CHECKING`）：`clients → backend/entries → backend/modules（门面根）→ backend/infra → backend/infra/base`（`infra/base` 为纯叶子）；`cli` 与 `backend/composition` 位于图外，是唯一可跨层 new 与接线的启动/装配点，其余任何层不得引用 `composition`。模块之间只走 `modules.<m>` 门面根（深层导入仅限 `composition/`）。tests 与 evals 允许直接走模块深层路径。`backend/composition/assembly.py` 是唯一构造具体 `SessionStore` 的装配点（并注入 `BackgroundMemory`），其余一律走模块门面导出的 `SessionGateway` 契约。协议（`Protocol`）与实现或消费者同住：`modules/<m>/protocols.py`、`infra/llm/protocols.py`；公开数据模型归入各层 `models.py` / `api.py` / `contracts.py`，业务编排与入口路由文件不得定义公开数据类（`_` 私有内部结构与 `infra`/`composition`/`repo` 运行态对象随所属层存放）。业务编排与落盘解耦——模块不得 import `sqlite3` 或数据库连接，SQL 只准写在 `infra/persistence` 与各模块 `repo/`，后台任务用 `transaction()` 声明跨存储操作的工作单元边界；所有模块门面 `_EXPORTS` 均受符号可解析与防 `.repo.*` 泄漏守卫钉住。`SyvrioPaths` 是纯路径值对象（`infra/base/paths.py`），磁盘布局校验与绑定函数在 `infra/persistence/paths.py`；基类 `ResidentChannel`、`SessionQuery` 分别依赖装配根或模块存储，留在装配根（`backend/composition/assembly.py`）或对应模块 `repo/`。

## 会话调度

1. 客户端提交消息时，`ConversationDirectory` 将它绑定到该会话已有的实例。两个客户端进入同一会话会取得同一调度器，不同会话可以并行生成。最后一个视图离开时，有活动回合或等待队列的实例继续运行。视图切回该会话会重新绑定到它。
2. `ConversationScheduler` 在同一把会话锁下决定立即开始、排队或拒绝。`ConversationUseCases` 管理等待队列的入队、移除、取出和撤销后的暂停状态。移除最后一条等待消息时，它同时解除暂停，调度器负责结束被移除的回合。模型、思考和上下文设置在每轮实际开始时固定。
3. `AgentRuntime` 保存用户输入并执行模型和工具。应用层给事件编号，客户端用回合 ID 和最后读到的序号重连。断开订阅后仍继续生成。已保存的用户消息与送达回执在同一事务提交，回复独立保存；使用相同提交 ID 重试已确认的消息不会重复写入。
4. 取消只对指定的活动回合生效。编辑重发先预留该会话，让原回合收尾并保存替代消息，然后继续原队列。启动或落盘失败时保留原记录。结束活动回合和启动下一条由同一调度器完成。
5. 归档前，应用层在会话锁和 Vault 写锁内检查目标会话是否有写入、排队或正在运行的后台任务。只读客户端可释放绑定，归档状态保存在主库，归档会话不参加会话检索或后台处理。

## 存储与恢复

应用和 Agent 通过工作单元声明一致读或原子写。会话存储负责回执预留和历史分页，历史版本与正文在同一快照内取得。撤销由记忆层裁决冲突，底层恢复整批记录和来源关系。模型设置直接接收配置，网络工具按搜索和抓取配置装配。

会话事件、记忆、来源、画像和后台任务存入同一个 SQLite 业务主库。向量与网页搜索缓存分别存入 Runtime 中可重建的数据库，不参与业务写事务。写回模型结果前核对必要的输入版本。绝对时间采用 UTC，事件日期保留证据中的日历精度。
Dream 和记忆维护分别从固定的已提交证据版本读取，同轮不混读后续修改；模型调用在事务外执行。Dream 生成画像和待审推断，维护扫描正式事实的重复与矛盾，只写建议，由用户确认后才修改事实。完整还原走 SQLite 备份。

首次部署使用空 Vault。业务主库为 `Vault/syvrio.sqlite3`。初始化在一个事务内建立表、索引与触发器，并写入应用标识。已有数据库须符合当前表结构；服务启动仅幂等清理旧版记忆写入触发器、更新主题归档触发器并补齐 `topics` 版本行，不迁移历史表结构。每个部署使用配对的 Vault 和 Runtime。

### 数据布局

| 内容 | 位置 |
| --- | --- |
| 事实及来源 | `memories` 保存当前正文，`memory_versions` 以 `(memory_id, commit_id)` 保存各次提交的完整版本、来源和时间。`topics` 保存主题路径（外层分类可选）、显示标题与收录说明（`description`，供模型归类参考）。`correct` 沿用 ID，`transition` 用 `supersedes` 关联新旧事实。Context 保存已知精度、地点和感受。 |
| 待审与推断 | `candidates`、`candidate_related`、`inferences`、`inference_sources`。拒绝保留记录，审核推断独立于事实状态。 |
| 会话 | `sessions` 保存会话信息，其中 `pinned_at` 以 UTC 时间戳记录置顶时刻（未置顶或归档后为空串）。`session_events` 一行保存一条消息的正文、可选思考、工具预览和原文长度。历史分页按需读列。稳定消息 ID 用于定位引用；事件顺序、会话历史版本和归档标志入库。 |
| 业务记录 | `audit` 为每次事实变更保存一条操作记录及变更详情。撤销成功后追加一条指向原操作的审计。事实写入时将变更内容存入 `audit.memory_change`。普通操作的同名详情保留在 `details`。`undo_effects` 保存回合撤销依据，`receipts` 用于按提交 ID 确认送达并去重。已保存的用户消息与回执同事务提交，回复独立保存。 |
| 后台与检索 | `jobs` 保存沉淀、Dream、Context 补全与记忆维护的检查点；`profile` 保存已发布画像，`soul` 保存自定义助手人设。Dream 在排队时将 `revisions` 中 `evidence` 的提交号保存为 `evidence_commit`，两阶段均按该提交号读取事实、主题归档状态和推断版本。每批在短事务内一起提交结果与游标，重启后按同一版本恢复。模型请求发送前扣减预算，已发出但未提交结果的批次恢复时会重试。`revisions` 跟踪索引依赖的数据版本。 |
| 搜索供应商暂停 | 主库的 `provider_pauses` 按 `provider` 保存供应商返回的暂停原因（`reason`）和可选恢复时间（`resume_at`）。搜索和网页抓取都只读检查当前暂停状态，手动恢复时删除该供应商的记录。 |
| 定时备份状态 | 主库的 `backup_state` 记录最近一次快照时间、调度窗口与错误退避状态。恢复到新部署时清空此表。 |
| 可重建缓存 | `Runtime/cache/vectors.sqlite3` 保存按模型、记忆 ID 和输入摘要核验的向量。`Runtime/cache/web-search.sqlite3` 保存有有效期的网页搜索结果。`Runtime/cache/documents.sqlite3` 保存按原件 SHA-256、扩展名和解析版本核验的文档抽取文本（已脱敏）。停服后可单独清理其中一个缓存库及其同名 WAL 附属文件，下次使用时会重新生成。 |
| 附件 | `attachments` 每条引用保存会话、消息、文件名、大小、类型和哈希。相同原件共用 `attachments/objects/<前两位>/<sha256>`。发送中的引用计数留在常驻后端内存；发布前将哈希登记到 `file_cleanup`，用于失败和重启后的清理。上传的文档附件在暂存校验后立即抽取文本并写入 `documents` 缓存，`read_file` 与 `import_file` 直接复用；无法读取的文档在发送前返回上传错误并清理暂存。 |

需要 SQLite 3.38 或更新版本。可运行 `python -c "import sqlite3; print(sqlite3.sqlite_version)"` 核对当前 Python 实际链接的版本。数据库关闭物理外键（使用逻辑外键，连接执行 `PRAGMA foreign_keys=OFF`；引用完整性与级联清理在仓储事务内显式维护），启用 WAL 与 FULL 同步。常驻后端保留一个空闲连接，各次读写仍使用独立事务。同一线程和任务内的嵌套写入使用保存点，外层成功后才发布。批准候选、按消息沉淀、发布画像和撤回编辑均需要在提交前核对对象状态。模型推理和向量计算可以在读快照之后进行，迟到结果须复核。归档保留原始数据，正式事实仍引用会话时拦截永久删除。绝对时刻用 UTC，来源消息的本地日期和事实的年、月、日精度独立保存。

`jobs` 按任务类型和目标定位一行，调度状态、重试时间和 Dream 固定的证据提交号各自成列。游标、阶段、中间稿和请求预算等任务专用字段存入同一行的 `checkpoint`。每批完成时，结果、证据版本与进度在同一事务内提交。凡是任务保留了固定证据提交且尚未完成，撤销都要保护该版本可见的记忆。暂停和可重试的失败继续持有保护；完成或放弃并清除任务检查点后释放。

查询 Dream 状态、会话删除预览和写入前的证据审阅使用只读快照。确认写入时重新核对来源与版本。会话写入负责计算所写消息的搜索签名；外部 SQL 修改的正文在签名尚未生成时仍可直接搜索。

### 记忆维护

记忆维护使用与 Dream 相同的证据提交号和事实可见性规则。两项任务各自持有检查点。
维护任务按原始 `audit.seq` 前进，包括撤销记录。每个发生变更的活跃事实从固定版本检索至多四个候选。
候选按分词内容从倒排索引限量取样，再按共享词的稀有度筛选，最多交由 BM25 排序 128 条。
时间预筛只排除明确不重叠的有效期；事件日期随原文交给模型判断。
比较期间不持有数据库事务。发布建议时复核版本，将建议与游标一起提交。比较中的事实已变化时，
在同一事务登记重检，余下批次仍读取原切点。轮次完成后立即使用新切点重检。
模型或写入失败时保留切点，调度器从已提交游标重试。

`maintenance_suggestions` 按两个事实的 ID 和修订号唯一保存建议和审核状态。
普通候选、召回和推断均不读取此表。审核事务重新校验双方版本。保留一条会弃用另一条；
状态变化会把已存在的两条事实连接起来，保留各自来源，并记录用户给定的生效边界。
忽略仅针对这一对版本。完整数据库备份与定时快照均包含维护检查点和建议。

### 定时快照备份

常驻后端在后台按 `service.toml` 的 `[backup]` 配置定期对主库执行在线热备（默认每 `7` 天凌晨 `04:00`，保留最近 `4` 份，关机错过窗口后在下次启动自动补偿）：

- 每份快照写入与 `vault/` 同级的 `backups/syvrio-YYYYMMDD-HHMMSS.zip`（默认 `~/syvrio/backups/`；同父目录下非默认名称的 Vault 如 `vault-v2` 自动隔离在 `backups/<vault-name>/`），内含 SQLite backup API 导出并经过完整性与外键校验的 `syvrio.sqlite3`（覆盖全部记忆、版本历史、会话、画像、推断、待审项、Soul 人设与动态设置 `settings`）以及带 SHA-256 的 `manifest.json`。
- 定时快照**不含**外部附件原件（`Vault/attachments/` 由用户按需自行备份），避免压缩包体积膨胀；超出 `keep` 数量的最旧快照自动清理。
- 可随时通过 Web/TUI 的 `/backup`（查看状态）、`/backup run`（二次确认后立即快照）或终端 `syvrio backup` / `syvrio backup --status` 手动触发与查询。

### 完整备份与还原

`syvrio backup <目录>` 适用于需要连同附件原件一起迁移或归档的场景：结束使用此 Vault 的常驻后端，选择位于 Vault 之外且尚不存在的目标目录。`syvrio restore` 同时支持目录备份与 `.zip` 定时快照：

```sh
syvrio backup --config /srv/syvrio/config/service.toml                      # 在线生成 .zip 主库快照
syvrio backup /backup/syvrio-01 --config /srv/syvrio/config/service.toml    # 离线完整备份（含附件）
syvrio restore /backup/syvrio-01 /srv/syvrio/restored-vault                # 从目录备份还原
syvrio restore ~/syvrio/backups/syvrio-20261216-040000.zip /srv/syvrio/restored-vault  # 从 .zip 快照还原
syvrio verify-attachments --vault /srv/syvrio/restored-vault
```

目录备份持有独占租约，使用 SQLite backup API 复制业务主库，与当前及归档会话引用的原件和哈希清单一起发布。恢复检查清单、SHA-256、SQLite 完整性和外键（目录备份还会逐一核验附件长度与哈希），全部通过后才发布目标目录。任务、游标、幂等记录、Soul 与供应商暂停记录随主库恢复；恢复时清空 `backup_state` 与清理队列。使用新的 Runtime 时，向量和网页搜索结果按需重新缓存。部署 TOML、凭据和服务启动设置需要分别管理。用独立 Runtime 启动恢复出的 Vault，后端会重新绑定并协调任务。

### 验证存储与客户端

在已安装项目及测试依赖的源码环境运行以下用例。四端联调用例启动自己的后端、Web 网关和回环假模型，在临时空库中从 CLI 与 MCP 写入，从 Web 与 TUI 发送消息，触发 Dream 并核对重启后的结果。

```sh
python -m pytest -q tests/backend/infra/test_sqlite_transactions.py tests/backend/infra/test_attachment_objects.py tests/backend/infra/test_scheduled_backup.py
python -m pytest -q tests/backend/test_sqlite_clients.py tests/backend/service/test_application_architecture.py
python evals/recall_gold_eval.py --keyword
```

## 联网搜索

聊天与 MCP 共用请求解析和路由。未传 `providers` 时使用用户配置顺序；工具指引只按目标信源推荐当前已启用的供应商，普通查询或拿不准时省略该参数。路由按供应商输入风格透传 `query` 与可选 `objective`，自然语言型供应商已有 `objective` 时不再展开上下文变体。路由只做字段与 URL 规范化、稳定去重和数量截断，不做自定义相关性评分或内容重排。单 provider 保留适配器顺序，多 provider 按优先级逐轮交错；重复 URL 保留第一次出现的位置。普通搜索在失败、空结果或去重后数量不足时继续回退，够数或预算耗尽即停。`compare` 在预算内争取两家非空返回，同一 URL 不作为独立证据。抓取正文使用独立的供应商顺序。参数见[配置与联网搜索](configuration.md#联网搜索与网页抓取)，离线检验方法见 [评测指南](../evals/README.md#联网搜索聚合评测)。

## 锁与资源生命周期

- 常驻进程同时持有 Vault 身份锁和 Runtime 实例锁。客户端可并发连接。进程停止时先关闭会话入口并等待写入和后台任务收尾，最后释放所有权。
- SQLite 串行化写事务，读者在 WAL 上持有一致快照。模型、向量计算和网络推送在数据库事务之外运行。
- LiteLLM 请求使用当前显式配置的模型；旧的自动候补路径已移除。流式完成、取消和错误时释放本次请求拥有的连接。外部共享客户端由其所有者管理。
- 供应商 API Key 统一从凭据库读取，模型发现缓存按供应商、端点和凭据隔离。思考回传仅在同一受支持模型路由与协议范围内发生，Runtime 推理附件不进入 Vault 或沉淀输入。
- Web 默认为 loopback。Host/Origin 检查阻止跨站请求，远程访问的认证与网络边界见 [Web 指南](web.md)。

## 构建、更新与发布

- Debian 13 执行 Ruff、Python 测试、前端构建和测试、分发包内容检查。Vite 资源须注入 sdist 和 wheel。发布工作流从 `main` 校验正式版本号 `X.Y.Z`。
- `syvrio update` 从 PyPI 按频道筛选 wheel，验证摘要，准备版本目录并请求用户 systemd 切换。停止旧服务前完成隔离安装和旧实例健康检查；切换、启动或新版健康检查失败时按实际链接目标恢复旧实例，并复查旧版健康。发布和部署各自验收。
- 日常维护统一在 `main` 进行。发布 PyPI 需单独触发发布工作流。

[索引](README.md) · [产品需求与路线图](product.md) · [配置与凭据](configuration.md) · [Web 指南](web.md)
