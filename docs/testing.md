# 测试规范与快速执行指南

本文件说明 Syvrio 的测试分层、提交与合并前的必跑要求，以及本地迭代时如何安全地提速执行。CI 的完整门禁定义见 [`.github/workflows/test.yml`](../.github/workflows/test.yml)。

## 测试规范

### 基本原则

- **数据隔离**：自动化测试一律使用临时 Vault、临时 Runtime 与测试凭据，不得读写正在使用的开发库或生产 Vault。
- **确定性与离线优先**：单元测试与接口测试通过假模型、回环服务或桩对象验证行为，不依赖真实外网或在线模型额度；涉及真实模型与搜索 API 的端到端验证仅在需要时手动运行 `scripts/smoke_live_chat.py` 或 `scripts/smoke_search_apis.py`。
- **禁止静默跳过必验项**：无法运行某项检查（如缺少依赖或环境受限）时须明确说明，不得把未执行当作通过。
- **跨平台中性**：测试中的路径、换行与权限断言应兼容 Linux 与 Windows（CI 同时覆盖 Debian 与 Windows）。

### 必跑门禁

1. **修改任何代码（后端、前端或 MCP）后，提交前必跑架构测试**：
   ```sh
   uv run --frozen pytest -q tests/backend/service/test_application_architecture.py
   ```
   架构测试是独立验收项，不得用功能测试替代。
2. **修改异常处理、错误码或边界接口后，必跑错误契约与诊断测试**：
   ```sh
   uv run --frozen pytest -q tests/backend/test_error_contract.py tests/backend/infra/test_diagnostics.py
   ```
3. **修改 `web/` 源码后，必须重新构建并同步包内静态资源**：
   ```sh
   uv run python scripts/build_web.py
   uv run python scripts/build_web.py --check
   ```
   `syvrio web` 与发版 wheel 均读取 `src/syvrio/clients/web/static`（该目录由 Git 忽略，不在版本库中保存），仅运行 `vite build` 不会更新包内静态目录。
4. **Python 代码风格与静态检查**：
   ```sh
   uv run --frozen ruff format --check src tests scripts evals
   uv run --frozen ruff check src tests scripts evals
   ```
5. **前端类型、Lint 与单测**：
   ```sh
   cd web
   corepack pnpm typecheck
   corepack pnpm lint
   corepack pnpm test
   ```
6. **推送（任意分支）与合入 `main`（PR）前的完整验证**：
   - 运行 Python 全量测试与风格检查、前端全量类型检查 / Lint / 单测，以及 `scripts/build_web.py --check`。
   - 涉及打包配置或静态资源管线改动时，额外执行 `uv build --clear` 与 `scripts/check_distributions.py`（见 `.github/workflows/test.yml`）。

## 快速跑测试

本地反复迭代时，按“先定向、再全量”的节奏执行，并省去重复的包管理器检查开销，可以把反馈时间从数分钟压到几秒至数十秒。

### 1. 跳过包管理器的重复启动开销

- **Python（依赖未变动时）**：`uv run` 每次启动都会检查环境同步状态。在已通过 `uv sync --frozen` 同步好的开发环境中，直接调用虚拟环境里的可执行文件即可：
  ```sh
  # Linux / macOS
  .venv/bin/ruff check src tests scripts evals
  .venv/bin/pytest -q

  # Windows (PowerShell)
  .venv\Scripts\ruff.exe check src tests scripts evals
  .venv\Scripts\pytest.exe -q
  ```
- **前端（`web/node_modules` 已就绪时）**：`corepack pnpm <script>` 在部分环境下会重复做 lockfile 供应链校验并访问网络，导致单次调用额外耗时数十秒。本地迭代时在 `web/` 目录直接调用本地二进制（零联网开销）：
  ```sh
  cd web
  ./node_modules/.bin/tsc --noEmit
  ./node_modules/.bin/eslint . --max-warnings 0
  ./node_modules/.bin/vitest run
  ```
  > 依赖变更（修改 `pyproject.toml`、`uv.lock`、`web/package.json`、`web/pnpm-lock.yaml`）或首次拉取环境时，仍应运行 `uv sync --frozen` 与 `corepack pnpm install --frozen-lockfile`。

### 2. 定向运行与失败快停

- **按文件或关键字精准运行 Python 用例**：
  ```sh
  # 只跑目标文件，遇首个失败立即停止
  .venv/bin/pytest -q -x tests/backend/test_web_api.py

  # 按用例名筛选
  .venv/bin/pytest -q -k "pin_and_unpin" tests/backend/test_web_api.py

  # 只重跑上次失败的用例（--ff 先跑失败项再跑其余）
  .venv/bin/pytest -q --lf
  ```
- **按 `pyproject.toml` 定义的 marker 分域运行**：
  可用 marker 包括 `agent`、`memory`、`retrieval`、`web`、`search`、`ui`、`cli`、`config`、`mcp`，例如：
  ```sh
  .venv/bin/pytest -q -m "web or search"
  ```
- **定向运行前端单测**：
  ```sh
  cd web
  # 只跑指定测试文件
  ./node_modules/.bin/vitest run src/features/chat/useChat.test.ts src/features/sessions/Sidebar.test.tsx

  # 按用例名称过滤
  ./node_modules/.bin/vitest run src/features/settings/SearchSection.test.tsx -t "hidden"
  ```

### 3. 前后端并行跑

前端 Vitest（jsdom 内存环境、多 worker 并行）与后端 Pytest（独立临时目录与 SQLite）互不共享端口和状态，本地可以直接在两个终端或后台任务中**同时执行**，进一步压缩端到端等待时间。

### 4. 文件系统与环境建议

- **WSL 下放在 Linux 原生目录**：Pytest 会频繁创建临时 SQLite 数据库与目录。将源码仓库和 `.venv` 放在 Linux 原生文件系统（而非 `/mnt/c/...`）可大幅降低 I/O 延迟。
- **保留缓存目录**：`.cache/pytest`、`.cache/ruff`、`.cache/uv` 和 `web/node_modules` 能避免重复编译、重算和重新下载，日常不要随意清理。

## 常用回归入口

按改动范围选取；跨客户端与落盘并发改动再补跑以下用例，真实厂商联调另行记录。

```sh
uv run --frozen pytest -q tests/backend/service/test_application_conversation.py tests/backend/test_resident_clients.py tests/backend/test_web_api.py tests/backend/service/agent/test_agent.py
uv run --frozen pytest -q tests/backend/service/memory/test_background_memory.py tests/backend/service/memory/test_reflection.py
uv run --frozen pytest -q tests/backend/service/memory/test_store.py tests/backend/service/memory/test_queue.py tests/backend/service/memory/test_service.py
uv run python -m evals.memory_eval
uv run python -m evals.recall_gold_eval
uv run python -m evals.conversation_recall_eval --method hybrid
uv run python -m evals.retrieval_eval --keyword
cd web
corepack pnpm lint
corepack pnpm test
corepack pnpm build
```

跨客户端回归覆盖本机 TCP 通信、队列顺序、断线重放、TUI 输入恢复和 Vault 后端所有权。涉及并发或落盘的改动，还需核对失败后文件、游标、审计与跨会话来源引用。开发环境的手动和自动化验收共用该环境运行中的后端、Vault 和 Runtime。

## 推荐的验证节奏

| 阶段 | 建议执行的检查 |
| --- | --- |
| 编码与调试中 | 直接调用 `.venv/bin/pytest -q -x <目标文件>` / `./node_modules/.bin/vitest run <目标文件>` |
| 准备提交（每个独立 commit） | `ruff format --check`、`ruff check`、`test_application_architecture.py`、受影响模块测试；改动前端时加跑 `tsc --noEmit`、`eslint --max-warnings 0`、对应单测 |
| 推送（任意分支）/ 合入 `main` 前 | Python 全量 `pytest -q` + 前端全量 `tsc --noEmit` / `eslint --max-warnings 0` / `vitest run` + `scripts/build_web.py --check` |
| 检索/模型效果核验（按需） | 离线评测见 [evals/README.md](../evals/README.md)；真实链路冒烟按需运行 `scripts/smoke_live_chat.py`、`scripts/smoke_search_apis.py` |
