# 联网搜索与网页抓取

`search` 工具默认通过本地 [open-websearch](https://github.com/Aas-ee/open-webSearch) daemon 查询公开网页，不需要 API Key；网页抓取（`fetch_web`）由独立的 `[fetch]` 配置控制。Web 可在 **Settings → Search**（Routing + Keys & quota）可视化管理顺序、密钥与额度，终端可用 `syvrio setup`。

## open-websearch（默认本地搜索与抓取）

先单独启动 daemon（或在配置中保留 `auto_start = true` 由常驻后端后台拉起）：

```bash
npx -y open-websearch@latest serve
# 或：npm i -g open-websearch && open-websearch serve
```

- `search` 返回标题、摘要和链接；`fetch_web` 打开链接并提取正文，用于核对发布日期、原文细节或摘要。open-websearch 抓取只通过 HTTP transport 提供，MCP 接口仍只有 `search`。
- 抓取入口只接受公网 `http(s)` 地址，拒绝 localhost、私网与链路本地地址，并对重定向后的最终地址复验；默认兼容 fake-IP 代理的 `198.18.0.0/15` 与 `2001:2::/48` 合成 DNS 段，仅对域名解析结果放行，直接填写非公网 IP 仍拒绝。`FAKE_IP_CIDRS` 可覆盖默认网段（空值关闭兼容）；自动启动的 daemon 保留显式配置的网段顺序。open-websearch 2.2 遇到不同地址族的网段会提前结束匹配；未显式配置时，没有合成 IPv6 网段路由的主机只传 IPv4 网段，有路由时优先 IPv6。双栈代理若只返回 IPv4 合成地址，可显式配置它的 IPv4 网段。更改已运行的外部 daemon 的设置后需重启该服务。
- 自动启动时优先使用 PATH 中已安装的 `open-websearch`，未安装时才通过 `npx open-websearch@latest` 拉起；在 Windows 下隐藏控制台窗口，退出客户端后继续常驻并复用。
- Bing 对部分中文专有名词会按单字切词；遇到明显跑题时，可在配置里把 `engines` 改为 `["baidu"]`，或传 `search_engine = "baidu"` 重试。`search_engine` 也接受数组（如 `["baidu", "bing", "sogou"]`），结果在同一请求中合并，可用 `search.max_search_engines` 设上限（`0` 表示不限）；MCP 的 `search` 同样支持。

## 知乎搜索

知乎提供两个独立搜索供应商，共用凭据库条目 `ZHIHU_ACCESS_SECRET`（在知乎数据开放平台个人中心创建 Access Secret）：

- `zhihu`：知乎站内搜索，调用 `GET /api/v1/content/zhihu_search`，每次最多 10 条，不翻页。
- `zhihu_global`：知乎全网搜索，调用 `GET /api/v1/content/global_search`，每次最多 20 条；当前按单页返回，不自动翻页。

两者仅支持 Search，不支持 Fetch；请求自动携带 Bearer Token 与秒级 `X-Request-Timestamp`。两个搜索共用同一凭据与额度池，官方 `GET /api/v1/quota` 一次查询两个池并聚合为一条额度，仅在 `zhihu` 供应商下展示。业务错误码 `20001`（鉴权）、`30001`（限流）、`30002`（额度耗尽）分别映射为失败、限流和供应商暂停。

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

## AnySearch 与 Parallel MCP

AnySearch 和 Parallel MCP 都支持 Search 和 Fetch，可分别加入 `[search].providers` 或 `[fetch].providers`。两类操作共用同一个 Key，未配置 Key 时使用匿名模式：

- `anysearch`：调用 AnySearch REST 搜索（`https://api.anysearch.com/v1/search`）。未配置 Key 时不发送 `Authorization`；在凭据库保存 `ANYSEARCH_API_KEY` 后自动改用 Bearer Token。`zone` 与 `language` 取 `[search]` 的 `anysearch_zone` / `anysearch_language`，默认 `cn` / `zh-CN`。查询原文不会被改写。
- `parallel_mcp`：Search 继续通过独立的 Search MCP（`https://search.parallel.ai/mcp`）调用 `web_search`。匿名和认证模式使用相同的接口；在凭据库保存 `PARALLEL_API_KEY` 后只增加 Bearer 认证。优先读取 `structuredContent.results`，也兼容 `content[].text` 中的 JSON；重复 URL 会合并，聚合结果和会话使用上游提供的全部摘录，无法验证的发布时间保留为空。

```toml
[search]
providers = ["parallel_mcp", "anysearch", "open_websearch"]

[fetch]
providers = ["anysearch", "parallel_mcp", "open_websearch"]
```

- **AnySearch Fetch**：向 [Extract API](https://www.anysearch.com/docs/api-endpoints/v1-extract) 发送 `POST https://api.anysearch.com/v1/extract`（仅传 `url`），从 `data.content` 提取正文并清理 HTML。
- **Parallel Fetch**：通过 [Parallel MCP 2.0](https://docs.parallel.ai/integrations/mcp/quickstart) 的 `https://mcp.parallel.ai/mcp` 调用 `web_fetch`，仅收到摘录时，抓取路由继续尝试其他服务。

两家仅在上游返回实际跳转地址时使用该地址，不另发请求探测跳转。Fetch 校验输入和上游提供的最终地址，默认把服务返回的正文完整交给会话；需要预览时可指定 `max_chars`。若所有服务都只能提供部分内容，返回结果标记 `truncated=true`，并用 `content_kind` 区分网页正文（`page`）和摘录（`excerpts`）。open-websearch 2.2 的 HTTP 接口每次最多提供 20 万字符，上游报告的截断会传给模型。OpenWebSearch（HTTP）、Tavily、Exa、You.com 继续支持 Fetch；SearXNG 仅支持 Search。

## SearXNG 自托管搜索

`searxng` 把整个自托管实例当作一个 provider，实例内部的百度、Bing、DuckDuckGo 等引擎由 SearXNG 自行聚合。默认不启用，也不会调用公共实例；只有显式加入 `search.providers` 并配置自己的实例地址后才会请求：

```toml
[search]
providers = ["searxng", "open_websearch"]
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

## 路由策略、返回格式与配置项

- **自动回退与交错**：每次向上游拉取展示条数的 3 倍候选（10–30 条）。单 provider 保留原始顺序；多 provider 按优先级逐轮交错为 A1、B1、A2、B2。路由只做字段与 URL 规范化、稳定去重和条数截断，不做自定义相关性评分或内容重排。所有回退共享 `timeout_budget`（默认 25 秒）与 `max_requests`（默认 9）；达到上限即返回当前已去重结果并跳过缓存。查询短人物名、英文账号或产品代号时可传 `context` 派生最多 2 个查询变体。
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

- **`[search]` 主要配置项**：`enabled`、`providers`、`base_url`、`timeout`、`max_results`、`cache_ttl`、`transport`（`http` 默认 / `mcp`）、`auto_start`、`engines`（默认 `["bing"]`）、`fallback_engines`（默认 `["baidu", "duckduckgo", "sogou"]`）、`max_engines`（默认 3）、`max_search_engines`（默认 0 不限）、`timeout_budget`（默认 25 秒）、`max_requests`（默认 9）、`anysearch_zone` / `anysearch_language`（默认 `cn` / `zh-CN`）、`searxng_base_url` / `searxng_timeout`（默认 `http://127.0.0.1:8888` / 10 秒）、`fetch_timeout`（默认 45 秒）。
- **`[fetch]` 配置**：`providers` 控制抓取正文顺序（默认 `["open_websearch"]`），与 `[search].providers` 独立；配置了 Key 的官方厂商（tavily / exa / you）加入该列表后参与抓取。
- **缓存**：保存在 `Runtime/cache/web-search.sqlite3`，普通成功结果缓存 24 小时（`cache_ttl`）；时效性查询与空结果短缓存（10 / 5 分钟），失败与预算截断结果不入缓存。

## 供应商暂停、恢复与冒烟验证

- **额度耗尽自动暂停**：供应商报告余额不足、额度耗尽或达到支出上限时，Syvrio 记录暂停状态（存入主库 `provider_pauses`，重启后仍有效）。搜索与抓取共用暂停状态，自动回退到其余可用供应商；结果中的 `quota_exhausted` 列出本次遇到的额度耗尽供应商。供应商提供可靠恢复时间时到期自动复试；充值后也可在 Web **Settings → Search** 或 `syvrio setup` 手动恢复。
- **受控真实冒烟**：`scripts/smoke_search_apis.py` 默认只做本地检查（凭据可读性与注册状态），不发外网请求；加 `--provider <厂商> --operation search|fetch --live` 才对单一厂商发起最多 `--max-requests`（默认 1，上限 10）次真实请求并输出脱敏报告。离线聚合质量评测见 [评测指南](../evals/README.md#联网搜索聚合评测)。

[文档索引](README.md) · [项目首页](../README.md) · [配置指南](configuration.md)
