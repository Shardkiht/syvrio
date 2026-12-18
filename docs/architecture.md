# Syvrio 统一后端架构

本页描述当前 `main` 的客户端、常驻后端与 SQLite 存储。后端采用**高内聚、低耦合的模块化单体**架构：业务按垂直切片内聚在 `backend/modules/<feature>/`，跨模块只通过门面与协议低耦合协作。

## 分层与运行入口

Web、TUI、CLI 和 MCP 共用一个持有 Vault 的常驻后端。首个客户端通过 `backend/bootstrap/lifecycle/endpoint.py` 发现或启动后端，后续客户端复用同一进程。`syvrio backend run` 和自动启动都进入 `backend/bootstrap/lifecycle/server.py`，由它打开本地监听并装配共享 API；顶层对象的创建与注入收敛在 `backend/bootstrap/application/assembly.py`，`backend/entries/http/entry.py` 是薄入口。Web 网关提供页面资源、转发 API 请求和事件流。终端和 MCP 直接连接后端。多个客户端可以同时打开同一会话。

一个部署固定一个 Vault 和配对的 Runtime，所有客户端通过入口配置发现后端。后端负责加载分组配置和恢复未完成的配置事务。CLI 的 `syvrio import` 读取用户选定的本机文件，经认证通道上传内容。后端校验整个上传后执行解析、分块、预览或写入，并逐文件返回失败情况。MCP 写入、复核、召回与搜索也通过该通道。离线初始化与附件核验由本机后端维护入口持有 Vault 租约执行。目标 Vault 已在运行时，由该常驻后端核验附件。

| 位置 | 职责 |
| --- | --- |
| `web/`、`clients/web/` | React 页面、静态资源、浏览器 Host/Origin 校验、API 与事件流转发 |
| `clients/cli.py`、`clients/tui/resident.py` | Typer 命令与 Textual 界面 |
| `backend/bootstrap/application/assembly.py` | 进程装配根与常驻通道宿主：创建常驻通道的顶层对象（服务、存储、模型、运行时、后台任务、命令分发等）并完成依赖注入，承载 `ResidentChannel` 的启停与共享状态 |
| `backend/entries/http/entry.py` | 薄入口：解析 `--config`、启动诊断，调用 `create_api` 与 `serve_resident` |
| `backend/bootstrap/` | 组装与编排层，内部分四层：`lifecycle/`（启动、设置向导、诊断、维护；进程租约与常驻端点发现在 `infra/system/lease.py`）；`conversation/`（会话目录与编排、交互/事件模型：`directory.py`、`conversation.py`、`models.py`、`scheduling.py`、`turns.py`）；`commands/`（命令分发 `commands.py` 与 Dream 命令处理 `reflection.py`）；`application/`（应用服务组合 `composition.py`、常驻操作 `resident.py`、所有者协议 `owner.py`） |
| `backend/entries/` | API 协议转换层，绝不承载业务逻辑：`http/` 共享 HTTP 路由、请求与响应类型、SSE 编码、本机管理接口鉴权；`mcp/` FastMCP 工具注册与写入适配；`local/` 本地 CLI/MCP 协议适配与常驻客户端 |
| `backend/modules/<feature>/` | 业务垂直切片：`__init__` 门面（模块间与入口层只走门面根，业务门面不导出 `.repo.*`）、`models.py` 充血模型、`protocols.py` 对外契约、`service/` 业务服务、`repo/` 存储实现、`api.py` HTTP 路由与 DTO。当前切片：memory、agent、sessions、search、retrieval、vault、updates、jobs；agent 的模型循环与工具调用在 `modules/agent/service/`，记忆裁决、后台沉淀与 SQL 存取在 `modules/memory/{service,background,repo}/`，会话读写契约、只读查询入口与存储分别在 `modules/sessions/{protocols,service,repo}/`，搜索与抓取路由、供应商及缓存/暂停存储分别在 `modules/search/{service,repo}/`，检索融合在 `modules/retrieval/repo/`，Vault 人设与定时快照备份在 `modules/vault/`（后台调度器在 `modules/jobs/`），更新流程在 `modules/updates/` |
| `backend/shared/` | 依赖图的底：路径值对象（`paths.py` 的 `SyvrioPaths`）、错误基类与文案、UTC 时间函数、token 估算、命令目录（`command_catalog.py`）、HTTP 公共契约（`http_contracts.py`）等无状态工具；降级遥测通过钩子由 `infra/observability` 接线 |
| `backend/infra/persistence/` | SQLite 连接与事务、会话索引、上传附件、完整备份、文件锁；记忆子域的 SQL 存取已随切片移入 `modules/memory/repo/` |
| `backend/infra/llm/`、`backend/infra/config/` | 模型协议（`infra/llm/protocols.py`）、模型与设置数据类（`infra/llm/models.py`）与接入，`SettingsManager` 管理供应商、模型与运行时设置；配置层加载 `defaults/` 内的三份静态默认 TOML（`service/memory/search.toml`），并合并主库 `settings` 表中的动态设置（`llm`/`chat`/`search_routing`/`web_share`） |
| `backend/infra/security/`、`backend/infra/system/`、`backend/infra/observability/` | 凭据保护；系统命令、hosts 映射、进程租约与常驻端点发现；诊断与耗时记录 |

依赖单向：`entries → modules（门面根）+ bootstrap`；`bootstrap → modules + infra + shared`（`backend/bootstrap/application/assembly.py` 是装配根）；模块之间只走 `modules.<m>` 门面根（深层导入仅限 `bootstrap` 与装配根），模块内可用 `infra` 与 `shared`；`infra → shared`；`shared` 是叶子。tests 与 evals 允许直接走模块深层路径。`backend/bootstrap/application/assembly.py` 是唯一构造具体 `SessionStore` 的装配点（并注入 `BackgroundMemory`），其余一律走模块门面导出的 `SessionGateway` 契约。协议（`Protocol`）与实现或消费者同住：`modules/<m>/protocols.py`、`infra/llm/protocols.py`、`bootstrap/application/owner.py`；公开数据模型归入各层 `models.py` / `api.py` / `contracts.py`，业务编排与入口路由文件不得定义公开数据类（`_` 私有内部结构与 `infra`/`bootstrap`/`repo` 运行态对象随所属层存放）。业务编排与落盘解耦——模块不得 import `sqlite3` 或数据库连接，SQL 只准写在 `infra/persistence` 与各模块 `repo/`，后台任务用 `transaction()` 声明跨存储操作的工作单元边界；所有模块门面 `_EXPORTS` 均受符号可解析与防 `.repo.*` 泄漏守卫钉住。`SyvrioPaths` 是纯路径值对象（`shared/paths.py`），磁盘布局校验与绑定函数在 `infra/persistence/paths.py`；基类 `ResidentChannel`、`SessionQuery` 分别依赖装配根或模块存储，留在装配根（`backend/bootstrap/application/assembly.py`）或对应模块 `repo/`。

## 会话调度

1. 客户端提交消息时，`ConversationDirectory` 将它绑定到该会话已有的实例。两个客户端进入同一会话会取得同一调度器，不同会话可以并行生成。最后一个视图离开时，有活动回合或等待队列的实例继续运行。视图切回该会话会重新绑定到它。
2. `ConversationScheduler` 在同一把会话锁下决定立即开始、排队或拒绝。`ConversationUseCases` 管理等待队列的入队、移除、取出和撤销后的暂停状态。移除最后一条等待消息时，它同时解除暂停，调度器负责结束被移除的回合。模型、思考和上下文设置在每轮实际开始时固定。
3. `AgentRuntime` 保存用户输入并执行模型和工具。应用层给事件编号，客户端用回合 ID 和最后读到的序号重连。断开订阅后仍继续生成。已保存的用户消息与送达回执在同一事务提交，回复独立保存；使用相同提交 ID 重试已确认的消息不会重复写入。
4. 取消只对指定的活动回合生效。编辑重发先预留该会话，让原回合收尾并保存替代消息，然后继续原队列。启动或落盘失败时保留原记录。结束活动回合和启动下一条由同一调度器完成。
5. 归档前，应用层在会话锁和 Vault 写锁内检查目标会话是否有写入、排队或正在运行的后台任务。只读客户端可释放绑定，归档状态保存在主库，归档会话不参加会话检索或后台处理。

## 存储和时间

应用和 Agent 通过工作单元声明一致读或原子写。会话存储负责回执预留和历史分页，历史版本与正文在同一快照内取得。撤销由记忆层裁决冲突，底层恢复整批记录和来源关系。模型设置直接接收配置，网络工具按搜索和抓取配置装配。

会话事件、记忆、来源、画像和后台任务存入同一个 SQLite 业务主库。向量与网页搜索缓存分别存入 Runtime 中可重建的数据库，不参与业务写事务。写回模型结果前核对必要的输入版本。绝对时间采用 UTC，事件日期保留证据中的日历精度。存储布局、事务和备份步骤见[存储与恢复](storage.md)。

Dream 和记忆维护分别从固定的已提交证据版本读取，同轮不混读后续修改；模型调用在事务外执行。Dream 生成画像和待审推断，维护扫描正式事实的重复与矛盾，只写建议，由用户确认后才修改事实。Git 单向导出已提交的阅读视图；完整还原走 SQLite 备份。

## 联网搜索

聊天与 MCP 共用请求解析和路由。未传 `providers` 时使用用户配置顺序；工具指引只按目标信源推荐当前已启用的供应商，普通查询或拿不准时省略该参数。路由只做字段与 URL 规范化、稳定去重和数量截断，不做自定义相关性评分或内容重排。单 provider 保留适配器顺序，多 provider 按优先级逐轮交错；重复 URL 保留第一次出现的位置。普通搜索在失败、空结果或去重后数量不足时继续回退，够数或预算耗尽即停。`compare` 在预算内争取两家非空返回，同一 URL 不作为独立证据。抓取正文使用独立的供应商顺序。参数见 [联网搜索与抓取](search.md)，离线检验方法见 [评测指南](../evals/README.md#联网搜索聚合评测)。

## 锁与资源生命周期

- 常驻进程同时持有 Vault 身份锁和 Runtime 实例锁。客户端可并发连接。进程停止时先关闭会话入口并等待写入和后台任务收尾，最后释放所有权。
- SQLite 串行化写事务，读者在 WAL 上持有一致快照。Git 操作单独串行化。模型、向量计算和网络推送在数据库事务之外运行。
- LiteLLM 请求使用当前显式配置的模型；旧的自动候补路径已移除。流式完成、取消和错误时释放本次请求拥有的连接。外部共享客户端由其所有者管理。
- 供应商 API Key 统一从凭据库读取，模型发现缓存按供应商、端点和凭据隔离。思考回传仅在同一受支持模型路由与协议范围内发生，Runtime 推理附件不进入 Vault Git 或沉淀输入。
- Web 默认为 loopback。Host/Origin 检查阻止跨站请求，远程访问的认证与网络边界见 [Web 指南](web.md)。

## 构建、更新与发布

- Debian 13 执行 Ruff、Python 测试、前端构建和测试、分发包内容检查。Vite 资源须注入 sdist 和 wheel。发布工作流从 `main` 校验正式版本号 `X.Y.Z`。
- `syvrio update` 从 PyPI 按频道筛选 wheel，验证摘要，准备版本目录并请求用户 systemd 切换。停止旧服务前完成隔离安装和旧实例健康检查；切换、启动或新版健康检查失败时按实际链接目标恢复旧实例，并复查旧版健康。发布和部署各自验收。
- 日常维护统一在 `main` 进行。发布 PyPI 需单独触发发布工作流。

[索引](README.md) · [产品需求与路线图](product.md) · [Web 指南](web.md)
