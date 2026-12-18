# 开发交接

## 运行开发分支

`main` 使用 SQLite 持久化。功能与修复从 `main` 建立短期分支，经 PR 和 CI 合入。

验证读写边界可运行 `tests/backend/service/test_read_views.py`、`tests/backend/infra/test_chat_search.py` 和 `tests/backend/infra/test_scheduled_backup.py`。依赖测试还会检查模型循环、命令和 HTTP 视图是否直接依赖数据库。回执位于 `backend/modules/sessions/repo/receipts.py`，用户消息和送达确认在同一事务提交，回复独立写入。撤销持久化位于 `backend/modules/memory/repo/undo_store.py`。

业务读写统一经后端。查会话、召回记忆、查看候选和更改设置时，先看 `backend/entries/http/`（路由与 DTO）与 `backend/modules/`（各业务切片）；离线初始化、诊断启动和附件核验在 `backend/bootstrap/`。会话存储契约与实现在 `backend/modules/sessions/repo/`，SQLite 连接与事务在 `backend/infra/persistence/`，检索在 `backend/modules/retrieval/`，模型适配在 `backend/infra/llm/`，搜索在 `backend/modules/search/`，后台记忆任务在 `backend/modules/memory/background/`。依赖边界测试在 `tests/backend/service/test_application_architecture.py`。Web 组件与对应的交互测试同放在 `web/src/features/` 下。

斜杠命令目录归应用层，TUI 读取后端公开的客户端契约，Web 读取命令 API。聊天与 MCP 共用搜索模块的请求解析，供应商选择和策略校验归搜索路由。常驻服务按实际启用的搜索和抓取供应商预热 open-websearch。搜索与抓取共用供应商暂停状态。普通请求只读此状态，识别到供应商额度耗尽时记录暂停原因。常驻后端把本次遇到或跳过的额度耗尽供应商写入 Runtime/logs/backend.log 的 search.quota_exhausted 事件。聊天与 MCP 的 `correct` 共用记忆服务的修正预览。预览核对目标和预期版本，合并并校验修改；正式提交在写事务内再次核对。状态演化在召回复核前也会检查目标仍然有效。

聊天的记忆写入门禁绑定当前用户消息。写入工具首次调用返回相关记忆与待审项（`review_required`），不再额外暴露 `resolve_memory_proposals` 与 `proposal_id`；模型审阅证据后可结合证据完善草稿并再次调用写入工具，或直接对已召回的目标条目调用 `correct` 一步合并。证据过期时重新展示，同轮相同草稿保持幂等。MCP 与文件导入沿用各自的复核协议。

Web 顶层窗口由 `useDialogNavigation` 管理，命令面板先展示，再按当前会话读取数据。关闭面板或打开另一窗口后，旧请求不能重新打开窗口。归档详情取消永久删除后恢复原条目和按钮焦点。会话标题在共享存储入口校验，顶栏与 `/rename` 都会保留超长输入供修改。

网页草稿、会话附件和 Markdown 图片共用查看器。已保存附件由会话和消息 ID 定位，归档预览同时带 `archived=true`。下载从 SQLite 读取有效引用，在事务外复制和校验内容寻址原件，再用已校验的副本提供 HTTP Range。尺寸与交互规范见 `docs/web.md`。

浏览会话时先绑定会话 ID，按游标读取历史，工具详情按记录 ID 读取。发送消息时再加载运行所需的完整会话。上下文用量只统计最近摘要和其后的有效消息，已提交的会话版本及模型计量条件相同时可复用结果。长对话分词在进程内共用至多四个工作线程。

向量与网页搜索结果独立存放在 `Runtime/cache/vectors.sqlite3` 和 `Runtime/cache/web-search.sqlite3`。新数据库直接创建当前表和索引，主库存储搜索供应商暂停、Soul 人设与定时备份状态。完整目录备份包含主库与被引用的附件原件；定时 `.zip` 快照仅包含主库与校验清单（不含附件原件），写入与 `vault/` 同级的 `backups/`（默认 `~/syvrio/backups/`）。恢复时保留供应商暂停，并清空 `backup_state` 与清理队列。聊天记录追加、分页和沉淀进度只访问主库。思考和工具预览随消息行保存，分页按需读取正文。附件只保留消息引用表；上传占用按哈希在进程内计数。

沉淀任务按下一条有效用户消息推进。Dream 固定的证据提交号在 `jobs.evidence_commit`，阶段、预算与游标在同一行的 `checkpoint`，重启时一起恢复。现有记忆的更正、上下文补全和状态变更统一经 `MemoryStore.save_revision` 写入；模型仍通过 `correct` 纠错、`deprecate` 弃用。事实变更与撤销共用 `audit`，撤销行通过 `reverts` 引用原操作。撤销通过证据版本存储检查未完成任务持有的读视图，使用与历史读取相同的可见性规则。

日常客户端从部署配置发现同一个物理 Vault 的常驻后端。后端绑定 Runtime 并取得独占租约，接收请求前按持久化清理队列回收未被引用的附件并清理暂存目录。领域存储的写入通过 `backend/infra/persistence/database.py` 协调。`backend/modules/vault/backup.py` 与 `backend/modules/jobs/scheduler.py` 负责定期和手动 `.zip` 快照；`backend/infra/persistence/backup.py` 处理完整目录备份以及目录/`.zip` 还原。首次使用请配置空目录，详见[存储与恢复](storage.md)。

永久删除归档会话时，同一事务核对事实来源、消费关联候选并排队清理原件。后端在提交后回收无引用文件，重启后重试未完成的清理。附件核验覆盖活动会话和归档会话。

在仓库根目录运行 `uv sync --frozen`。Web、TUI、CLI 和 MCP 使用同一套应用服务。各客户端使用同一份开发配置时，可以看到相同的会话、正式记忆和审核结果。首次连接会按配置发现或启动本机常驻后端。Web 网关另行监听浏览器使用的地址。

```sh
uv run syvrio web
```

在另一个终端启动前端。

```sh
cd web
corepack pnpm install --frozen-lockfile
corepack pnpm dev
```

Vite 开发网页的浏览器标签使用黄色 DEV 图标；正式构建保留 Syvrio 图标。本地只运行一套 SQLite 开发部署。浏览器固定访问 `http://127.0.0.1:7987/`，Vite 通过回环地址的 8746 端口将 API 请求转给同一部署的 Web 网关。开发与生产共用默认网关端口 `8746`，分别使用独立的 Vault、Runtime 和配置。上传原件按 SHA-256 在会话间共享，消息保存各自的文件名和引用，最后一个会话引用删除后释放原件。数据保存于 Vault 的 `attachments/`；定时 `.zip` 快照不打包附件，完整搬机时使用 `syvrio backup <目录>` 或直接复制整个 Vault 以保留上传原件。

本地配置按入口、模型、聊天和记忆分组。所有客户端加载内置 TOML 后按字段应用本地覆盖。在线修改模型、上下文预算或 Web 分享设置统一经过 `backend.infra.config.update_config`，由它在写盘后更新运行配置及增量保存基线。模型重载由设置用例决定。配置格式、示例和缺失文件行为见 [配置与凭据指南](configuration.md)。

共享入口 `syvrio web share` 随 wheel 分发，复用同一个本机 Web 网关。ngrok v3 使用 GitHub 登录后的账号数字 ID 校验，设置保存在入口 TOML 的 `[web_share]`，ngrok 自己管理令牌。普通 Web 启动不会创建隧道。

## 客户端行为

Web 顶栏的 Read documents 统一打开主题目录、全部记忆、Profile、Inferences 与 Soul；`/profile` 与 `/inferences` 直达对应页面。Inbox 统一收纳待审事实（Facts）、推断（Inferences）与维护建议（Suggestions），并支持游标分页。

Web 的主题浏览器按游标从 `/api/memories` 查询有效记忆。主题筛选与正文搜索分别在目录和条目视图中操作。手动新增和更正复用记忆服务；推断来源仅在展开时读取，以保存的证据提交号对照当前版本。

终端发送与导航按界面版本串行处理。导航先完成时，将等待发送的原文和附件恢复到原会话；原会话已有其他草稿时通过 Ctrl+R 单独重试。后端历史响应通过 `tool_content_truncated` 标记工具预览，Web 和 TUI 在展开时按记录 ID 读取完整结果。重新打开归档工具结果时使用相同的归档标志，已撤销的记录无法查阅。

Dream 状态包含暂停原因、当前能否手动运行及操作提示。状态面板读取该回执；修改时间窗、请求预算或调度策略时也应检查手动操作是否仍适用。

应用层的 `ConversationDirectory` 管理客户端到会话的绑定，`ConversationUseCases` 保存活动回合和队列，`ConversationScheduler` 统一处理提交、取消、撤销、编辑重发和启动下一条。排查两端顺序不一致时，先比对会话 ID、回合 ID 和等待队列。

自动启动和手动运行都进入 `backend/bootstrap/lifecycle/server.py`。它持有本地监听和 Vault 所有权，委托 `backend/bootstrap/application/assembly.py` 的 `ResidentChannel` 管理会话及后台资源。`backend/entries/http/` 定义共享 HTTP 路由和 SSE 编码，业务端点分别由 `backend/modules/*/api.py` 注册。`clients/web/gateway.py` 提供网页、转发 API，网页健康检查中的 `static_ready` 表示网关本机的静态资源已就绪。

- 模型、当前供应商的 Base URL、思考档位和上下文窗口可在生成中修改。Web 与终端共用设置，每个会话在回合开始时固定一份。附件提取和工具续请求沿用原设置，排队消息和其他会话的新回合在实际开始时取最新设置。TUI 和 Web 的模型选择使用完整的后端目录。
- 模型、向量、搜索和抓取的 API Key 统一经后端从凭据库读写。Web 和 TUI 根据后端的 `can_remove_key` 展示删除入口。`remove_key` 删除指定凭据，设置页继续显示供应商。当前模型正在使用的凭据受保护，包括自定义模型与其他供应商共用的条目。Linux 无钥匙串后端时，共享凭据层用 `systemd-creds --user` 将值加密至独立的 `<条目名>.cred` 文件。旧密文按 README 的离线步骤重新绑定名称。已有钥匙串锁定时会提示保存失败。搜索与抓取在同一次工具注册内共用凭据读取，模型目录在每次查询内复用已解析的值；下一次操作会重新读取，以便换钥立即生效。
- 上下文默认 200,000 tokens、下限为 50,000 tokens。旧配置低于下限时按 50,000 读取，高于下限时保留原值。对话和后台任务按模型输入能力取实际预算。预算计入当前模型实际重放的历史、当轮输入、图片、工具定义及工具返回。附件 read_file 默认返回全文，可指定 offset 和 length。后台沉淀按自己的模型窗口估算完整请求，证据超限时先提炼候选，再分批核对重复和冲突。网页抓取默认返回供应商提供的完整正文，`max_chars` 仅用于显式预览。工具原始返回完整写入会话；回合内的续请求和收尾使用同一会话压缩阈值，压缩发生在整批工具完成后。压缩摘要也按当轮预算分段。模型无法完成摘要时，已生成的部分与本地节选一起保存，原始消息仍可从会话历史读取。
- 首次完整问答会触发后台短标题任务。标题请求不启用思考（按供应商声明档位取最省的一档），输出上限 256 tokens；其他后台任务不传 `fast`，行为不变。侧栏在标题生成后自动刷新。打开旧会话仅供阅读，用户继续聊天时才为未命名会话补标题。会话没有正式标题时，侧栏先用本标签页已加载的首条用户消息（最多 15 个字符）作临时标题；该预览只来自前端缓存，重启后未打开过的历史会话仍显示占位标题，正式标题和手动重命名始终优先。
- 普通发送在后台的会话队列中等待，当前回合结束后发送下一条。生成中，Web 输入框的发送按钮原位变为停止按钮。有草稿时可选排队，纯文本还可用 Ctrl+Enter 请求在安全边界插入。执行中的工具先完成。重新连接时按回合事件的位置续读。
- 在同一网页或终端里切换、新建会话时，原回合和队列留在原会话。Web 点击会话后立即高亮目标并显示其草稿，已有本标签页缓存时先显示正文。切换请求携带已知历史版本，后台从同一快照返回版本和按需更新的正文。首次打开时显示加载状态，归档阅读和独立刷新仍使用历史接口。发送等目标绑定确认，旧回合的回执和事件仍归原会话。切换响应丢失时，网页从后台查询本标签页当前绑定的会话，恢复后再开放发送。网页按会话保留本标签页里尚未发送的文字和附件。
- Web 编辑重发时在一个请求里提交原消息 ID、替代正文和附件。新回合启动并保存附件后，在同一事务中撤回原回合、恢复其工具写入并保存替代消息。原回复若还在生成，会先停止并保存已收到的部分。启动或保存失败时，原问答、附件和记忆仍可读取，网页按会话保留可修改的草稿。撤销会检查最后一回合、被修改文件的版本和其他会话增加的引用。
- Web 和 TUI 的 `/import` 打开本机的多文件选择器。Web 的圆形加号共用同一个选择器，文档和图片先加入草稿，发送后再由模型结合用户要求阅读或提炼记忆。仅发送图片或其他附件时，正文可以且保持为空，不注入“分析附件”等默认提示；无附件的空消息仍会被拒绝。聊天命令由共享命令目录提供。独立的 `syvrio import` 可以在终端批量整理已有资料。Web 模型面板一次加载可见目录，未输入搜索词或类型筛选时在顶部 **Recent** 分区优先展示最近使用的最多 5 个模型（按当前使用 → 上次使用 → 上上次使用排序，由主库 `settings` 表的 `llm.recent_models` 与 `SettingsManager.model_choices()` 的 `recent` 标记驱动），与下方 **All models** 以分割线分隔；输入关键词直接筛选，右侧按钮重新拉取。供应商密钥或地址保存成功后使目录失效，已取消请求的响应不能覆盖新目录。设置与主题浏览弹窗共用 680 × 656 像素外框，屏幕空间不足时缩小。切换页签时外框和顶部导航保持原位，长内容在页签内滚动。窄屏导航分为两行。
- 设置向导和聊天通过 `llm.client.reasoning_values` 获取档位与顺序。向导用本次输入的凭据读取同一份模型目录，优先采用厂商声明，缺失时使用协议预设。auto 优先列出。会话记录的思考附件可在 Runtime 中保存，单个附件损坏不会阻止会话正文加载。
- 模型结束时只返回思考内容、没有最终正文，客户端会显示失败原因，已收到的思考仍可在会话里查看。中间回合只返回工具调用时，继续执行工具并等待最终回答。
- 回复失败时，会话保存本回合已经收到的内容和脱敏错误，刷新后可查看。刷新恰逢回合结束会从磁盘读取历史。会话默认归档。只读视图可立即释放；目标会话的写入、队列和后台任务会阻止归档。会话归档由 `sessions.archived` 标记，拒绝的候选由 `candidates.state` 保存。检索和后台调度排除归档内容。
- 终端编辑待审记忆或推断后通过常驻后端保存。编辑推断后选中新建的已确认记录，保留原记录及其来源。`/profile` 展示完整的已发布画像，重新生成使用 `/dream`。

搜索适配器保留厂商实际返回的全部摘要。路由不做自定义相关性评分或内容重排：单 provider 保持适配器顺序，多 provider 按优先级逐轮交错，URL 规范化后稳定去重再截断；普通搜索按去重后的数量决定停止或回退，compare 仍争取两家非空返回。指定引擎时由路由选择支持该引擎操作的服务，多引擎结果只记录可确定的来源。抓取结果通过 `content_kind` 和 `truncated` 区分正文、摘录与截断。排查全文抓取时应同时检查后备服务是否被尝试。

## 记忆写入与审核

Web 顶栏的 Pending 和 `/pending` 共用右侧审核面板。待审与推断先打开面板，从本标签页的缓存或加载状态过渡到最新列表。网页的推断列表与审核回执只读推断记录；终端查看来源时通过同一用例请求来源正文。`/pending edit <id>` 在 Web 与 TUI 中打开原文，保留原文需显式确认。

Web Pending 内的 Maintenance suggestions 支持手动扫描、分页和二次确认。常驻后台默认每 24 小时检查一次；首次启动从下一周期开始，也可用 `syvrio maintenance run` 立即排队。`syvrio maintenance status` 显示原始审计游标。检测与审核的一致性约定见[存储文档](storage.md#记忆维护)。

普通聊天提交携带稳定的 `submission_id`，活动回合和等待队列从首次可见时就带有该编号。后台先在 SQLite 预留请求指纹；保存用户消息和确认持久回执在同一事务提交，回复独立保存。内存记录淘汰后，已确认的投递可从历史恢复；其余返回 `delivery_unknown`，供客户端保留草稿并提示用户核对。Web 在等待回执时保留消息，TUI 可用 Ctrl+R 补发。断线后通过原回合的事件序号续读。

聊天写入正式事实或创建候选前，Runtime 调用统一的 `recall`，把结构化事实交给模型复核。创建候选时额外读取活动候选清单。操作、对象、内容、事实版本或对话上下文发生变化后，会重新提供依据。一次模型请求中的两个工具调用不能替代模型重新决定。

正式记忆的来源通过真实会话和用户消息关联。按 ID 查原话使用 `read_memory_source`。普通检索和主题读取只返回事实、主题、状态和可选上下文。一次召回从同一份正式记忆快照完成精确字段匹配、关键词与向量搜索、原问句与改写问句的融合和结果过滤。召回期间提交的更正从下次读取可见。事实的有效期可使用年、月、日精度；事件时与回想时的情绪独立保存。

在同一 SQLite 读事务内，审计模块根据原始审计序号、补偿事件和版本覆盖情况返回变更 ID；快照按这些 ID 刷新，保留主题与行序，共享未修改的页及 ID 索引桶。主题可见性变化、覆盖不足或大批变更时，存储层选择全量重建。

人工显式 `correct` 在同一 ID 上追加完整版本并原子更新当前事实，未提供的字段保留原值；聊天工具 `correct` 由后端按来源分流：修改本会话条目时执行纯原地更新并清理未引用的草稿历史（本会话清单已展示且版本未变时一步直通落盘），修改其他会话条目时在同一事务内新建替代条目并软弃用原条目。`transition` 保留过去真实成立的事实，`deprecate` 软弃用。模块内部系统提示词分别收口在 `backend/modules/agent/service/prompts.py` 与 `backend/modules/memory/prompts.py`，内置指令统一使用中文，JSON 字段和枚举值保留协议原文。候选上的关联 ID 供审核参考。直接确认保留其上下文，改写后确认先保存最终正文，随后由后台任务补充有依据的空字段。普通记忆变更与审计、变化记录同组落盘。删除会话时会检查正式来源引用，并在确认框展示将一并清理的活动候选。

常驻后台负责编排会话沉淀、Dream 以及待审改写后的上下文补充。沉淀游标与相应写入一同提交。Dream 生成画像和有正式来源的新推断；人工编辑推断保留旧正文。原始会话、正式事实、推断与待审候选的格式和路径见 [Vault 规范](storage.md)。

Dream 的画像和推断共用 `memory.toml` 的 `[dream].context_window`，默认 200,000 tokens。后台按每次请求的实际内容估算输入，计入画像草稿或已有推断并预留输出。只有超过有效窗口才拆分，从已提交的证据位置继续。

每个 Dream 请求在规划时固定模型和窗口，成功后同时提交结果和证据游标。切换模型从下个请求生效，保留当前阶段、画像草稿和游标，按新窗口划分剩余证据。本轮证据取自启动时的提交，期间事实与推断的变化由下一轮读取。

只维护 main，PyPI 手动发布工作流只接受该分支的正式版本 X.Y.Z。升版时只改 `src/syvrio/__init__.py` 中的 `__version__`。Hatchling 从这里生成 wheel 和源码包的版本信息，`uv sync --frozen` 会刷新开发环境的包信息。历史分支和已有分发包保留。

Web 和 TUI 的 `/update` 共用常驻后端的版本检查、安装确认和任务状态接口。两端输入指令都会检查新版，手动打开 Web 设置的 About 时由用户点击检查。安装须另行确认目标版本。后台通过独立的 systemd 用户任务复用 CLI 的 PyPI 更新器，端到端验证需区分开发源码环境与受管理的安装。

更新阶段和下载字节数由 `backend/modules/updates/installer.py` 在实际操作处上报。CLI 将阶段写入标准错误。Web 和 TUI 发起的更新由独立任务把最新进度原子写入 `job.json`，两端通过 `/api/update/status` 读取。任务完成或失败后，状态文件保存最终结果。Web 以当前页面构建时的包版本与后端运行版本判断是否需要刷新。打开 About 时，只在本次面板跟进的更新完成后显示成功消息。

后台任务的目标约定见 [项目规范](../AGENTS.md#后台任务的不可变读视图)。Dream 整轮共用启动时的输入，结果和游标原子提交。已确认推断保留其地位与原始来源版本。定时备份通过 SQLite backup API 在线热备一致快照并校验完整性和外键，写入临时文件后再原子替换到与 `vault/` 同级的 `backups/`（默认 `~/syvrio/backups/`；非默认名称 Vault 隔离在 `backups/<vault-name>/`）。

## 回归入口

```sh
uv run pytest tests/backend/service/test_application_conversation.py tests/backend/test_resident_clients.py tests/backend/test_web_api.py tests/backend/service/agent/test_agent.py
uv run pytest tests/backend/service/memory/test_background_memory.py tests/backend/service/memory/test_reflection.py
uv run pytest tests/backend/service/memory/test_store.py tests/backend/service/memory/test_queue.py tests/backend/service/memory/test_service.py
uv run python -m evals.memory_eval
uv run python -m evals.recall_gold_eval
uv run python -m evals.conversation_recall_eval --method hybrid
uv run python -m evals.retrieval_eval --keyword
cd web
corepack pnpm lint
corepack pnpm test
corepack pnpm build
```

跨客户端回归覆盖本机 TCP 通信、队列顺序、断线重放、TUI 输入恢复和 Vault 后端所有权。涉及并发或落盘的改动，还需核对失败后文件、游标、审计与跨会话来源引用。开发环境的手动和自动化验收共用该环境运行中的后端、Vault 和 Runtime。带标记的测试问答保存在用户可浏览的会话历史中，验收时提供可搜索的标题或标记。CI 回归使用临时目录与合成数据。真实厂商联调应明确记录厂商、平台和实测范围。
