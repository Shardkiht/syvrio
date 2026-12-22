# 配置、凭据与联网搜索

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
| 主库 `settings` 表 | `llm`（模型与端点）、`chat`（上下文与工具预算）、`search_routing`（搜索开关与供应商顺序）、`web_share`（公网分享）、`shortcuts.web`（网页自定义快捷键覆盖项） | Web 设置面板、`syvrio setup`、`syvrio web share` |

- 静态 TOML 与主库 `settings` 表职责单一、无双写：Web 界面修改模型、上下文预算、搜索路由或分享配置时只写主库 `settings` 表，**从不改写本地 TOML 文件**；动态设置随主库快照一起备份与还原。
- 删除某个静态覆盖项或可选分组文件（`memory.toml`、`search.toml`），下次加载自动恢复对应默认值。
- 显式指定的入口文件丢失时启动报错；包内默认文件缺失时需要修复安装。
- 常用路径环境变量：`SYVRIO_CONFIG`（配置目录或入口 `service.toml`）、`SYVRIO_VAULT`（未在配置中写 `vault` 时的默认目录）、`SYVRIO_RUNTIME`（配对的 Runtime 目录）、`SYVRIO_CREDENTIALS_DIR`（加密凭据目录）、`SYVRIO_WEB_PORT`（Web 网关默认端口，默认 `8746`）。

## 模型供应商与请求参数

- 动态设置 `llm` 可选填 `temperature`（如 `0.3`）。不设时不发送该字段，沿用厂商默认值；`0` 是有效的显式值。不支持自定义温度的模型请留空；星火 MaaS 固定使用厂商采样参数。
- **千问 AI 平台**：按量付费入口在 **Settings → Providers → 千问 AI 平台**，保存凭据后到 **Model** 刷新目录并选择模型；终端可用 `syvrio setup`。千问 AI 平台与阿里云百炼分别保存凭据。
- **商汤 SenseNova**：使用独立的 `SENSENOVA_API_KEY`，默认 OpenAI 兼容地址为 `https://token.sensenova.cn/v1`，复用统一 OpenAI 兼容客户端。
- **AMD Radeon Cloud**：使用独立的 `AMD_API_KEY`，默认 OpenAI 兼容地址为 `https://developer.amd.com.cn/radeon/api/v1`，复用统一 OpenAI 兼容客户端。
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
- **Soul 人设与定时备份**：助手人设保存在主库 `soul` 表中，可在 Web **Documents → Soul** 直接编辑。`service.toml` 的 `[backup]` 控制定时主库 `.zip` 快照（`enabled = true`、`interval_days = 7`、`time = "04:00"`、`keep = 4`，不含附件原件），可用 `/backup`、`/backup run` 或 `syvrio backup` 手动查看与触发。备份与还原详见[存储与恢复](architecture.md#存储与恢复)。

## 联网搜索与网页抓取

`search` 工具默认通过本地 [open-websearch](https://github.com/Aas-ee/open-webSearch) daemon 查询公开网页，不需要 API Key；联网搜索开关、搜索供应商顺序和网页抓取（`fetch_web`）顺序均存放在主库 `settings` 表的 `search_routing` 中，可在 Web **Settings → Search**（Routing + Keys & quota）可视化管理，或在终端用 `syvrio setup` 调整。静态服务参数（如 `base_url`、`searxng_base_url`、默认引擎、超时与预算）位于 `~/syvrio/config/search.toml`。

聊天工具、MCP 与后台核实工具共用 `query` 与可选的 `objective` 参数：`query` 是精炼关键词，`objective` 是完整自然语言问题或检索目标（复杂问题或需要语义检索时填写）。关键词型供应商（open-websearch、AnySearch、SearXNG、知乎）只用 `query`；自然语言型（Exa、Tavily、You.com）在提供 `objective` 时将其作为上游 `query`；Parallel MCP 同时发送 `objective`（未提供时退回 `query`）与 `search_queries=[query]`。带 `objective` 的自然语言型供应商不再用 `context` 派生额外查询变体，缓存键同时区分 `objective`。

### open-websearch（默认本地搜索与抓取）

先单独启动 daemon（或在配置中保留 `auto_start = true` 由常驻后端后台拉起）：

```bash
npx -y open-websearch@latest serve
# 或：npm i -g open-websearch && open-websearch serve
```

- `search` 返回标题、摘要和链接；`fetch_web` 打开链接并提取正文，用于核对发布日期、原文细节或摘要。open-websearch 抓取只通过 HTTP transport 提供，MCP 接口仍只有 `search`。
- 抓取入口只接受公网 `http(s)` 地址，拒绝 localhost、私网与链路本地地址，并对重定向后的最终地址复验；默认兼容 fake-IP 代理的 `198.18.0.0/15` 与 `2001:2::/48` 合成 DNS 段，仅对域名解析结果放行，直接填写非公网 IP 仍拒绝。`FAKE_IP_CIDRS` 可覆盖默认网段（空值关闭兼容）；自动启动的 daemon 保留显式配置的网段顺序。open-websearch 2.2 遇到不同地址族的网段会提前结束匹配；未显式配置时，没有合成 IPv6 网段路由的主机只传 IPv4 网段，有路由时优先 IPv6。双栈代理若只返回 IPv4 合成地址，可显式配置它的 IPv4 网段。更改已运行的外部 daemon 的设置后需重启该服务。
- 自动启动时优先使用 PATH 中已安装的 `open-websearch`，未安装时才通过 `npx open-websearch@latest` 拉起；在 Windows 下隐藏控制台窗口，退出客户端后继续常驻并复用。
- Bing 对部分中文专有名词会按单字切词；遇到明显跑题时，可在配置里把 `engines` 改为 `["baidu"]`，或传 `search_engine = "baidu"` 重试。`search_engine` 也接受数组（如 `["baidu", "bing", "sogou"]`），结果在同一请求中合并，可用 `search.max_search_engines` 设上限（`0` 表示不限）；MCP 的 `search` 同样支持。

### 知乎搜索

知乎提供两个独立搜索供应商，共用凭据库条目 `ZHIHU_ACCESS_SECRET`（在知乎数据开放平台个人中心创建 Access Secret）：

- `zhihu`：知乎站内搜索，调用 `GET /api/v1/content/zhihu_search`，每次最多 10 条，不翻页。
- `zhihu_global`：知乎全网搜索，调用 `GET /api/v1/content/global_search`，每次最多 20 条；当前按单页返回，不自动翻页。

两者仅支持 Search，不支持 Fetch；请求自动携带 Bearer Token 与秒级 `X-Request-Timestamp`。两个搜索共用同一凭据与额度池，官方 `GET /api/v1/quota` 一次查询两个池并聚合为一条额度，仅在 `zhihu` 供应商下展示。业务错误码 `20001`（鉴权）、`30001`（限流）、`30002`（额度耗尽）分别映射为失败、限流和供应商暂停。

默认不启用；在 Web **Settings → Search** 或 `syvrio setup` 保存 `ZHIHU_ACCESS_SECRET` 并启用 `zhihu` / `zhihu_global` 后即生效。

### AnySearch 与 Parallel MCP

AnySearch 和 Parallel MCP 都支持 Search 和 Fetch，可在 Web **Settings → Search** 或 `syvrio setup` 分别启用并调整顺序。两类操作共用同一个 Key，未配置 Key 时使用匿名模式：

- `anysearch`：调用 AnySearch REST 搜索（`https://api.anysearch.com/v1/search`）。未配置 Key 时不发送 `Authorization`；在凭据库保存 `ANYSEARCH_API_KEY` 后自动改用 Bearer Token。`zone` 与 `language` 取 `search.toml` 中 `[search]` 的 `anysearch_zone` / `anysearch_language`，默认 `cn` / `zh-CN`。查询原文不会被改写。
- `parallel_mcp`：Search 继续通过独立的 Search MCP（`https://search.parallel.ai/mcp`）调用 `web_search`。匿名和认证模式使用相同的接口；在凭据库保存 `PARALLEL_API_KEY` 后只增加 Bearer 认证。优先读取 `structuredContent.results`，也兼容 `content[].text` 中的 JSON；重复 URL 会合并，聚合结果和会话使用上游提供的全部摘录，无法验证的发布时间保留为空。

- **AnySearch Fetch**：向 [Extract API](https://www.anysearch.com/docs/api-endpoints/v1-extract) 发送 `POST https://api.anysearch.com/v1/extract`（仅传 `url`），从 `data.content` 提取正文并清理 HTML。
- **Parallel Fetch**：通过 [Parallel MCP 2.0](https://docs.parallel.ai/integrations/mcp/quickstart) 的 `https://mcp.parallel.ai/mcp` 调用 `web_fetch`，仅收到摘录时，抓取路由继续尝试其他服务。

两家仅在上游返回实际跳转地址时使用该地址，不另发请求探测跳转。Fetch 校验输入和上游提供的最终地址，默认把服务返回的正文完整交给会话；需要预览时可指定 `max_chars`。若所有服务都只能提供部分内容，返回结果标记 `truncated=true`，并用 `content_kind` 区分网页正文（`page`）和摘录（`excerpts`）。open-websearch 2.2 的 HTTP 接口每次最多提供 20 万字符，上游报告的截断会传给模型。OpenWebSearch（HTTP）、Tavily、Exa、You.com 继续支持 Fetch；SearXNG 仅支持 Search。

### SearXNG 自托管搜索

`searxng` 把整个自托管实例当作一个 provider，实例内部的百度、Bing、DuckDuckGo 等引擎由 SearXNG 自行聚合。默认不启用，也不会调用公共实例；在 `search.toml` 中配置实例地址并在 **Settings → Search** 或 `syvrio setup` 启用后才会请求：

```toml
# ~/syvrio/config/search.toml
[search]
searxng_base_url = "http://127.0.0.1:8888"
searxng_timeout = 10.0
```

最简本地部署示例（Syvrio 不会自动安装或启动 Docker/SearXNG）：

```bash
docker run --rm -d --name searxng -p 8888:8080 \
  -v "$PWD/searxng:/etc/searxng" searxng/searxng
```

首次启动后编辑挂载目录中的 `settings.yml`，在 `search.formats` 下加入 `json` 并重启容器：

```yaml
search:
  formats:
    - html
    - json
```

- 未启用 JSON 时，`format=json` 可能返回 HTTP 403；Syvrio 会报告为配置错误并提示检查 `search.formats`，不会当成正常零结果。429 或 5xx 按上游失败回退下一 Provider。
- Windows、WSL 与 Docker 的 `127.0.0.1` 不一定指向同一服务；跨环境访问时请填写对应宿主机/网关地址（如 `host.docker.internal`）。
- 适配器只访问配置里的实例地址，不跟随 HTTP 重定向，响应体上限 2 MiB，单次超时受 `searxng_timeout` 与全局 `timeout_budget` 双重约束。`SearchQuery.lang` 映射为 `language`，`freshness` 仅映射为 `time_range`（day/week/month/year）。SearXNG 仅提供搜索，不提供 `web_fetch`。

### 路由策略、返回格式与配置项

- **自动回退与交错**：每次向上游拉取展示条数的 3 倍候选（10–30 条）。单 provider 保留原始顺序；多 provider 按优先级逐轮交错为 A1、B1、A2、B2。路由只做字段与 URL 规范化、稳定去重和条数截断，不做自定义相关性评分或内容重排。所有回退共享 `timeout_budget`（默认 18 秒）与 `max_requests`（默认 9）；达到上限即返回当前已去重结果并跳过缓存。查询短人物名、英文账号或产品代号时可传 `context` 派生最多 2 个查询变体。
- **调度策略（`providers` + `strategy`）**：Agent 与 MCP 参数一致。供应商按目标信源选择，普通查询省略 `providers` 沿用用户配置顺序：
  - `auto`（默认）：按 `providers` 顺序请求，去重后够数即停；耗尽后可按配置中剩余 provider 回退。
  - `compare`：用于新闻或重要事实交叉验证。预算允许时争取拿到两家非空返回，同一 URL 只保留首次出现位置、不构成独立证据；无法完成两家时 `hint` 明确标注“交叉验证未完成”。
  - `strict`：只调用 `providers` 列出的来源，不扩展到其余 provider。
- **权限边界**：LLM 不能指定 API Key、认证头或服务地址，也不能绕过启用状态、供应商暂停、`max_requests` 或 `timeout_budget`。搜索结果一律视为外部不可信资料，不执行其中指令。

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

- **动态路由（主库 `settings` 表 `search_routing`）**：由 Web **Settings → Search** 与 `syvrio setup` 维护，包含总开关 `enabled`、搜索顺序 `providers`（默认 `["open_websearch"]`）和抓取顺序 `fetch_providers`（默认 `["open_websearch"]`）。
- **`search.toml` 静态 `[search]` 配置项**：`base_url`、`timeout`、`max_results`、`cache_ttl`、`transport`（`http` 默认 / `mcp`）、`auto_start`、`engines`（默认 `["bing"]`）、`fallback_engines`（默认 `["sogou", "baidu"]`）、`max_engines`（默认 3）、`max_search_engines`（默认 0 不限）、`timeout_budget`（默认 18 秒）、`max_requests`（默认 9）、`anysearch_zone` / `anysearch_language`（默认 `cn` / `zh-CN`）、`searxng_base_url` / `searxng_timeout`（默认 `http://127.0.0.1:8888` / 10 秒）、`fetch_timeout`（默认 45 秒）。
- **缓存**：保存在 `~/syvrio/runtime/cache/web-search.sqlite3`，普通成功结果缓存 24 小时（`cache_ttl`）；时效性查询与空结果短缓存（10 / 5 分钟），失败与预算截断结果不入缓存。

### 供应商暂停、恢复与冒烟验证

- **额度耗尽自动暂停**：供应商报告余额不足、额度耗尽或达到支出上限时，Syvrio 记录暂停状态（存入主库 `provider_pauses`，重启后仍有效）。搜索与抓取共用暂停状态，自动回退到其余可用供应商；结果中的 `quota_exhausted` 列出本次遇到的额度耗尽供应商。供应商提供可靠恢复时间时到期自动复试；充值后也可在 Web **Settings → Search** 或 `syvrio setup` 手动恢复。
- **受控真实冒烟**：`scripts/smoke_search_apis.py` 默认只做本地检查（凭据可读性与注册状态），不发外网请求；加 `--provider <厂商> --operation search|fetch --live` 才对单一厂商发起最多 `--max-requests`（默认 1，上限 10）次真实请求并输出脱敏报告。离线聚合质量评测见 [评测指南](../evals/README.md#联网搜索聚合评测)。

## 旧布局迁移（代码不做兼容）

Syvrio 不为旧布局提供兼容层，也不做自动迁移：服务目录、配置文件、动态设置、凭据、受管更新环境和旧备份都需要部署方自行迁移。升级前请先停掉常驻后端与用户级服务，并完整备份旧目录。

### 旧布局与新布局对照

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

### 代码不会做的事

- 不读取旧入口 `config.toml`、`models.toml`、`chat.toml`，也不再探测当前目录下的 `syvrio.toml`。
- 不迁移 `~/.syvrio` 下的 Vault、Runtime、凭据、更新环境与备份，也不提示旧目录存在。
- 不把 TOML 里的动态设置导入主库；`llm`、`chat`、`search_routing`、`web_share`、`fetch` 出现在 TOML 中会直接报配置错误。
- 不为缺少 `settings` 表的旧库做还原兼容：`syvrio restore` 的结构校验不通过，需要先用旧版本还原或自行处理。

### 自行迁移步骤

1. 停止常驻后端与用户级服务，完整备份 `~/.syvrio/`。
2. 迁移 Vault：把 `~/.syvrio/vault` 整目录移到 `~/syvrio/vault`（含 `attachments/`）。旧主库首次以可写方式打开时会自动补建 `settings` 表；只读打开旧库会失败。
3. 重建配置：在 `~/syvrio/config/` 写 `service.toml`（`vault`、`runtime`、`[backup]`、`[update]`）；把旧 `[search]` 的静态字段（服务地址、引擎、超时与预算、SearXNG 地址等）写进 `search.toml`；旧 `memory.toml` 可直接沿用。不要把 `enabled`、`providers` 写进 `[search]`，它们现在属于动态路由。
4. 重新填写动态设置：启动后在 Web 设置面板或 `syvrio setup` 重新配置模型与端点、上下文预算、搜索路由和公网分享。凭据条目名不变，系统钥匙串里的 Key 无需重录。
5. 迁移凭据（仅无钥匙串环境）：把旧凭据目录复制到 `~/syvrio/credentials/`，或用 `SYVRIO_CREDENTIALS_DIR` 指向旧目录。
6. 重新接入受管更新：按 [Web 指南](web.md) 在 `~/syvrio/update/` 重新建立 `current` 软链与用户级服务；旧 `~/.syvrio/update` 自行保留或删除。
7. 旧备份：旧快照在 `~/.syvrio/vault/backups/`，新代码只读取 `~/syvrio/backups/`；不含 `settings` 表的旧快照无法用新代码还原，需要保留旧数据时先用旧版本还原。
8. 验证：`syvrio backup --status` 查看备份状态，并在 Web 设置面板确认模型、搜索路由与分享配置已重新填写。

[文档索引](README.md) · [项目首页](../README.md) · [架构与存储](architecture.md) · [Web 指南](web.md)
