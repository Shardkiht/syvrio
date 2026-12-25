# Syvrio 文档索引

本目录用于 `main`。先按目的阅读现行文档，再查 Git 历史定位早期决策。快速启动、Web 演示和当前客户端能力见[项目 README](../README.md)。

## 现行产品与工程规范

| 文档 | 内容 |
| --- | --- |
| [product.md](product.md) | 产品定位、场景、当前能力及验收路线图 |
| [architecture.md](architecture.md) | 统一后端、分层边界、会话调度、SQLite 存储与恢复、联网搜索摘要与部署边界 |
| [web.md](web.md) | Web 操作、API、源码与受管理部署、更新和恢复 |
| [docker.md](docker.md) | Docker 镜像、Compose、数据卷、加密凭据、健康检查、备份与手动升级 |
| [configuration.md](configuration.md) | 3 份静态配置（`service/memory/search.toml`）与主库 `settings` 表分工、模型与凭据库、后台任务、Soul 人设、联网搜索与抓取供应商、旧布局迁移 |
| [testing.md](testing.md) | 测试分层、必跑门禁与本地快速执行指南 |
| [开发约定](../AGENTS.md) | 代码、数据安全、测试、脱敏和提交规则 |
| [配置示例](../config.example.toml) | 本地覆盖示例，完整默认值见 [内置配置](../src/syvrio/backend/infra/config/defaults/) |
| [用户手册](../README.md) · [English](../README.en.md) | 安装、命令和使用方式 |

## 阅读顺序

- **产品或规划**：product（产品需求与路线图）。
- **开发或审查**：架构 → AGENTS → 测试规范 → 配置与搜索 → 源码与测试。
- **升级和部署**：配置与凭据（含旧布局迁移）→ 架构与存储 → Web 指南。
- **复现评测**：[评测指南](../evals/README.md)（本地记忆检索与联网搜索离线质量验证）。
- **查旧决策或历史验证**：Git 历史、原提交或发布记录。
