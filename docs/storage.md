# SQLite 存储与恢复

首次部署使用空 Vault。业务主库为 `Vault/syvrio.sqlite3`。初始化在一个事务内建立表、索引与触发器，并写入应用标识。已有数据库须符合当前结构，服务启动不会自动迁移历史格式；历史文件 Vault 见[导入步骤](#从历史文件-vault-导入)。每个部署使用配对的 Vault 和 Runtime。

## 数据布局

| 内容 | 位置 |
| --- | --- |
| 事实及来源 | `memories` 保存当前正文，`memory_versions` 以 `(memory_id, commit_id)` 保存各次提交的完整版本、来源和时间。`topics` 保存主题路径（外层分类可选）、显示标题与收录说明（`description`，供模型归类参考）。`correct` 沿用 ID，`transition` 用 `supersedes` 关联新旧事实。Context 保存已知精度、地点和感受。 |
| 待审与推断 | `candidates`、`candidate_related`、`inferences`、`inference_sources`。拒绝保留记录，审核推断独立于事实状态。 |
| 会话 | `sessions` 保存会话信息，其中 `pinned_at` 以 UTC 时间戳记录置顶时刻（未置顶或归档后为空串）。`session_events` 一行保存一条消息的正文、可选思考、工具预览和原文长度。历史分页按需读列。稳定消息 ID 用于定位引用；事件顺序、会话历史版本和归档标志入库。 |
| 业务记录 | `audit` 为每次事实变更保存一条操作记录及变更详情。撤销成功后追加一条指向原操作的审计。事实写入时将变更内容存入 `audit.memory_change`。普通操作的同名详情保留在 `details`。`undo_effects` 保存回合撤销依据，`receipts` 用于按提交 ID 确认送达并去重。已保存的用户消息与回执同事务提交，回复独立保存。 |
| 后台与检索 | `jobs` 保存沉淀、Dream、Context 补全与记忆维护的检查点；`profile` 保存已发布画像，`soul` 保存自定义助手人设（从旧版 `Vault/SOUL.md` 升级时首次启动自动导入主库，原文件保留在磁盘便于回滚）。Dream 在排队时将 `revisions` 中 `evidence` 的提交号保存为 `evidence_commit`，两阶段均按该提交号读取事实、主题归档状态和推断版本。每批在短事务内一起提交结果与游标，重启后按同一版本恢复。模型请求发送前扣减预算，已发出但未提交结果的批次恢复时会重试。`revisions` 跟踪索引依赖的数据版本。 |
| 搜索供应商暂停 | 主库的 `provider_pauses` 按 `provider` 保存供应商返回的暂停原因（`reason`）和可选恢复时间（`resume_at`）。搜索和网页抓取都只读检查当前暂停状态，手动恢复时删除该供应商的记录。 |
| 定时备份状态 | 主库的 `backup_state` 记录最近一次快照时间、调度窗口与错误退避状态。恢复到新部署时清空此表。 |
| 可重建缓存 | `Runtime/cache/vectors.sqlite3` 保存按模型、记忆 ID 和输入摘要核验的向量。`Runtime/cache/web-search.sqlite3` 保存有有效期的网页搜索结果。停服后可单独清理其中一个缓存库及其同名 WAL 附属文件，下次使用时会重新生成。 |
| 附件 | `attachments` 每条引用保存会话、消息、文件名、大小、类型和哈希。相同原件共用 `attachments/objects/<前两位>/<sha256>`。发送中的引用计数留在常驻后端内存；发布前将哈希登记到 `file_cleanup`，用于失败和重启后的清理。 |

需要 SQLite 3.38 或更新版本。可运行 `python -c "import sqlite3; print(sqlite3.sqlite_version)"` 核对当前 Python 实际链接的版本。数据库启用外键、WAL 与 FULL 同步。常驻后端保留一个空闲连接，各次读写仍使用独立事务。同一线程和任务内的嵌套写入使用保存点，外层成功后才发布。批准候选、按消息沉淀、发布画像和撤回编辑均需要在提交前核对对象状态。模型推理和向量计算可以在读快照之后进行，迟到结果须复核。归档保留原始数据，正式事实仍引用会话时拦截永久删除。绝对时刻用 UTC，来源消息的本地日期和事实的年、月、日精度独立保存。

`jobs` 按任务类型和目标定位一行，调度状态、重试时间和 Dream 固定的证据提交号各自成列。游标、阶段、中间稿和请求预算等任务专用字段存入同一行的 `checkpoint`。每批完成时，结果、证据版本与进度在同一事务内提交。凡是任务保留了固定证据提交且尚未完成，撤销都要保护该版本可见的记忆。暂停和可重试的失败继续持有保护；完成或放弃并清除任务检查点后释放。

查询 Dream 状态、会话删除预览和写入前的证据审阅使用只读快照。确认写入时重新核对来源与版本。会话写入负责计算所写消息的搜索签名；外部 SQL 修改的正文在签名尚未生成时仍可直接搜索。


## 记忆维护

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

## 定时快照备份

常驻后端在后台按 `config.toml` 的 `[backup]` 配置定期对主库执行在线热备（默认每 `7` 天凌晨 `04:00`，保留最近 `4` 份，关机错过窗口后在下次启动自动补偿）：

- 每份快照写入 `Vault/backups/syvrio-YYYYMMDD-HHMMSS.zip`，内含 SQLite backup API 导出并经过完整性与外键校验的 `syvrio.sqlite3`（覆盖全部记忆、版本历史、会话、画像、推断、待审项与 Soul 人设）以及带 SHA-256 的 `manifest.json`。
- 定时快照**不含**外部附件原件（`Vault/attachments/` 由用户按需自行备份），避免压缩包体积膨胀；超出 `keep` 数量的最旧快照自动清理。
- 可随时通过 Web/TUI 的 `/backup`（查看状态）、`/backup run`（二次确认后立即快照）或终端 `syvrio backup` / `syvrio backup --status` 手动触发与查询。

## 完整备份与还原

`syvrio backup <目录>` 适用于需要连同附件原件一起迁移或归档的场景：结束使用此 Vault 的常驻后端，选择位于 Vault 之外且尚不存在的目标目录。`syvrio restore` 同时支持目录备份与 `.zip` 定时快照：

```sh
syvrio backup --config /srv/syvrio/config/config.toml                      # 在线生成 .zip 主库快照
syvrio backup /backup/syvrio-01 --config /srv/syvrio/config/config.toml    # 离线完整备份（含附件）
syvrio restore /backup/syvrio-01 /srv/syvrio/restored-vault                # 从目录备份还原
syvrio restore Vault/backups/syvrio-20261216-040000.zip /srv/syvrio/restored-vault  # 从 .zip 快照还原
syvrio verify-attachments --vault /srv/syvrio/restored-vault
```

目录备份持有独占租约，使用 SQLite backup API 复制业务主库，与当前及归档会话引用的原件和哈希清单一起发布。恢复检查清单、SHA-256、SQLite 完整性和外键（目录备份还会逐一核验附件长度与哈希），全部通过后才发布目标目录。任务、游标、幂等记录、Soul 与供应商暂停记录随主库恢复；恢复时清空 `backup_state` 与清理队列。使用新的 Runtime 时，向量和网页搜索结果按需重新缓存。部署 TOML、凭据和服务启动设置需要分别管理。用独立 Runtime 启动恢复出的 Vault，后端会重新绑定并协调任务。

## 验证存储与客户端

在已安装项目及测试依赖的源码环境运行以下用例。四端联调用例启动自己的后端、Web 网关和回环假模型，在临时空库中从 CLI 与 MCP 写入，从 Web 与 TUI 发送消息，触发 Dream 并核对重启后的结果。

```sh
python -m pytest -q tests/backend/infra/test_sqlite_transactions.py tests/backend/infra/test_attachment_objects.py tests/backend/infra/test_scheduled_backup.py
python -m pytest -q tests/backend/test_sqlite_clients.py tests/backend/service/test_application_architecture.py
python evals/recall_gold_eval.py --keyword
```

## 从历史文件 Vault 导入

使用与目标程序同版本的 `scripts/import_legacy_vault.py` 迁移历史文件库。通过 PyPI 部署时，从该版本的 PyPI 源码包解压 `scripts/`，用已安装该版本 wheel 的 Python 执行脚本。使用 Git 工作树时，在仓库根目录运行 `uv sync --frozen`。先配置并初始化使用当前表结构的目标 SQLite Vault，再停服导入。下例在副本上预演，参数顺序从最新来源排到最旧来源。

```sh
uv run python scripts/import_legacy_vault.py --source /data/vault-v2 /data/runtime-v2 --source /data/old-vault /data/old-runtime --target /data/sqlite-vault --timezone Asia/Shanghai
```

预演通过后，停止目标常驻后端，在同一命令末尾加 `--apply --backup-dir /backup/syvrio-imports`。完成后用原配置重启。Windows 使用相同参数，路径替换为本机目录。没有配套 Runtime 时填 `-`，指定时区用于解释缺少偏移量的历史时间。用 `--archive-only VAULT RUNTIME` 保留旧备份的文件，避免把快照中的旧状态恢复为当前业务状态。

- 会话按事件顺序写入，保留 ID、撤销、归档、摘要、工具结果和可找到的本地思考记录。相同会话只合并前缀一致的日志，分叉会中止。记忆、推断和候选按 ID 归并，以优先来源为准。多个来源的原文在档案里都可查阅。
- 正式记忆及推断的来源经过外键核验。附件逐个核对 SHA-256，在目标 Vault 的标准对象目录保存一份原件，消息中的文件名和引用分别入库。目标里已有的画像与 SOUL 优先保留。
- 每次正式运行生成一个私有备份目录。`before/` 是可用 `syvrio restore` 还原的导入前备份。`legacy-source.sqlite3` 保存原始文件，可关联 `sources`、`files`、`objects` 按来源、路径和 SHA-256 查阅。`report.json` 记录实际写入数量和缺失的思考附件。旧运行锁、Git 对象库和上传暂存目录不属于业务数据。Runtime 仅采集思考附件和已发布画像。
- 正式导入在一个业务事务内提交。重复运行同一输入时通过审计回执跳过已导入对象。后续同一 ID 的源记录发生变化时会报告冲突，避免覆盖 SQLite 中继续使用的数据。已结束的旧调度任务和文件版凭据不在新后端重放。
