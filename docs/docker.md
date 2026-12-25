# Docker 部署

`docker/` 目录集中提供多阶段 `Dockerfile`、`compose.yml` 和入口脚本；根目录 `.dockerignore` 用于仓库根构建上下文。镜像内置 Web 静态资源，运行时不需要 Node.js、Git、uv、桌面 keyring 或 systemd。

## 快速开始

需要支持 Linux 容器的 Docker Engine / Docker Desktop、WSL 中的 Podman，或 Rancher Desktop 的 containerd + `nerdctl`。克隆仓库并进入仓库根目录：

```sh
docker compose -f docker/compose.yml up -d --build
docker compose -f docker/compose.yml ps
```

浏览器打开 `http://127.0.0.1:8746/`，通过 **Settings → Providers** 保存供应商 API Key 和 Base URL，再到 **Model** 选择模型。无需先执行终端 `syvrio setup`，未配置 Key 时也可以浏览界面和调整设置。

API Key 使用容器专用 AES-GCM 文件后端加密，不依赖桌面 keyring 或用户级 systemd。首次启动会在 `credentials` 私有卷生成随机 `.master.key` 并持久化；API Key 不写入镜像、Compose、`.env` 或日志。丢失该主密钥后旧密文不可恢复，需要重新添加 API Key。外部 secret 是可选配置，见下文。

## 数据、端口与生命周期

| 命名卷 | 容器内位置 | 内容 |
| --- | --- | --- |
| `syvrio_data` | `/var/lib/syvrio/data` | Vault SQLite、附件及同级 `backups/` 快照 |
| `syvrio_config` | `/var/lib/syvrio/config` | `service.toml`、`memory.toml`、`search.toml` 静态覆盖 |
| `syvrio_runtime` | `/var/lib/syvrio/runtime` | 缓存、日志、服务发现与锁 |
| `syvrio_credentials` | `/var/lib/syvrio/credentials` | AES-GCM 密文和自动生成的 `.master.key` |

所有目录由 UID/GID `10001:10001` 的非 root 用户写入。首次启动自动创建目录、默认配置和随机主密钥；默认使用关键词检索，避免首次启动下载向量模型。如需本地向量检索，可基于镜像安装 `local-embed` extra 并修改 `memory.toml`。

默认只映射宿主机 `127.0.0.1:8746`，容器内监听 `0.0.0.0:8746`：

```sh
SYVRIO_WEB_PORT=18746 docker compose -f docker/compose.yml up -d --build
TZ=Asia/Shanghai docker compose -f docker/compose.yml up -d
```

容器内的 `TZ` 默认是 `UTC`，可用 `TZ=Asia/Shanghai` 这类取值覆盖。它同时决定日志时间以及 **Settings → Usage** 中「今日 / 本月」按哪个时区的日历日分桶：未设置时，UTC+8 用户在本地 00:00–08:00 的调用会记入前一天的用量。需要按日常本地日期统计用量时，请显式设置 `TZ`。

健康检查请求 `/api/health`，包含 Web 静态资源检查。`restart: unless-stopped` 负责异常退出后的重启；停止容器时入口会停止 Web 和常驻后端，最多等待 60 秒。不要同时启动多个容器写入同一批卷。重启策略不能在笔记本睡眠期间持续提供服务；唤醒后应检查容器状态。

### 非本机访问

```sh
SYVRIO_BIND_ADDRESS=0.0.0.0 \
SYVRIO_WEB_ALLOWED_HOSTS=your-host.example.com \
docker compose -f docker/compose.yml up -d
```

当前 Web API 没有用户登录鉴权。Host/Origin 白名单不等于访问控制，**不要直接映射到公网**；跨设备使用应放在私有网络或带身份认证的 HTTPS 反向代理之后。

## 本地模型和搜索服务

Compose 配置了 `host.docker.internal:host-gateway`。容器访问宿主机模型、open-websearch 或 SearXNG 时，可使用：

- `http://host.docker.internal:11434/v1`
- `http://host.docker.internal:3000`
- `http://host.docker.internal:8888`

容器默认不自动下载或启动 open-websearch；它应与 Syvrio 分开部署，并允许来自容器网络的访问。不要把上游地址填成容器内的 `127.0.0.1`。如果这些服务在 WSL 的另一个容器网络中运行，应配置其实际可达地址或共用网络，不能仅依赖宿主机映射端口。

## 升级、备份和恢复

容器不使用依赖 systemd 的应用内更新。升级通过重新构建镜像完成，卷和 Web 设置保留：

```sh
docker compose -f docker/compose.yml build --pull
docker compose -f docker/compose.yml up -d
```

升级前先备份。需要离线完整备份时停止容器，并同时备份 `data`、`config` 与 `credentials` 卷；`runtime` 可以重建。密文和 `.master.key` 必须一起备份。

```sh
docker compose -f docker/compose.yml stop
# 用 docker run --rm -v ... 或命名卷快照工具备份上述卷
docker compose -f docker/compose.yml start
```

日常 `.zip` 主库快照位于 `data` 卷的 `backups/`，不包含附件和凭据，不能代替上述离线备份。

## 可选外部主密钥文件

默认使用卷内生成的随机密钥，无需 Docker secrets 支持。若使用外部 secret 管理，可将 32 字节随机密钥文件以只读方式挂载到容器，并设置 `SYVRIO_MASTER_KEY_FILE` 为容器内路径。示例将文件保存到仓库外的 `secrets/` 目录，避免把密钥带入构建上下文或 Git：

```sh
mkdir -p ../secrets
docker run --rm -v "$PWD/../secrets:/out" python:3.12-slim-bookworm \
  python -c 'import os,pathlib,secrets; p=pathlib.Path("/out/syvrio-master.key"); p.write_bytes(secrets.token_bytes(32)); os.chmod(p, 0o600)'
```

在 Compose 服务中增加以下只读挂载；也可以由部署平台的 secrets 管理功能提供同一路径的文件。Podman Compose 的 secrets 行为以其版本为准：

```yaml
volumes:
  - ../secrets/syvrio-master.key:/run/secrets/syvrio-master.key:ro
```

```sh
SYVRIO_MASTER_KEY_FILE=/run/secrets/syvrio-master.key \
docker compose -f docker/compose.yml up -d
```

该文件必须为运行用户 UID `10001` 私有可读，且不含组/其他用户权限。宿主机文件的属主可能需要在部署环境中设置为 `10001:10001`，同时保留 `0600` 权限。不要在旧密文仍需使用时替换主密钥。

## 日志、命令与 smoke

```sh
docker compose -f docker/compose.yml logs -f syvrio
docker compose -f docker/compose.yml ps
docker compose -f docker/compose.yml stop
docker compose -f docker/compose.yml run --rm syvrio python -m syvrio.cli backend status
docker compose -f docker/compose.yml start
```

对同一批卷执行 CLI 维护命令前先停止主服务，避免违反单写者约束。入口负责私有目录与密钥初始化，并转发停止信号。

```sh
python scripts/smoke_container.py
python scripts/smoke_container.py --engine podman
python scripts/smoke_container.py --engine nerdctl
```

smoke 使用独立命名卷和合成数据，验证镜像构建、健康 Web、加密 Key 往返、优雅停止、重建容器后的数据保留与主密钥稳定性，不读取用户现有 Vault 或供应商 Key。
