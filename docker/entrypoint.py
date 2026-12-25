"""初始化容器内私有目录和密钥，运行 Web 并在停止时一并停止常驻后端。"""

from __future__ import annotations

import os
import secrets
import signal
import stat
import subprocess
import sys
from pathlib import Path

from syvrio.backend.infra.persistence.files import atomic_write

HOME = Path("/var/lib/syvrio")
DATA = HOME / "data"
CONFIG = HOME / "config"
RUNTIME = HOME / "runtime"
CREDENTIALS = HOME / "credentials"
MASTER_KEY = CREDENTIALS / ".master.key"


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or path.is_symlink():
        raise SystemExit(f"Unsafe container data directory: {path}")
    path.chmod(0o700)
    if stat.S_IMODE(path.lstat().st_mode) != 0o700:
        raise SystemExit(f"Container data directory cannot be made private: {path}")


def prepare_credentials() -> None:
    if os.environ.get("SYVRIO_CREDENTIAL_MASTER_KEY"):
        raise SystemExit(
            "Do not pass the encryption master key through an environment variable. "
            "Use SYVRIO_CREDENTIAL_MASTER_KEY_FILE or the persistent credentials volume."
        )
    if os.environ.get("SYVRIO_CREDENTIAL_MASTER_KEY_FILE", str(MASTER_KEY)) != str(MASTER_KEY):
        return
    try:
        MASTER_KEY.lstat()
    except FileNotFoundError:
        atomic_write(MASTER_KEY, secrets.token_hex(32).encode("ascii") + b"\n")
        MASTER_KEY.chmod(0o600)
    os.environ["SYVRIO_CREDENTIAL_MASTER_KEY_FILE"] = str(MASTER_KEY)


def write_default(name: str, content: str) -> None:
    path = CONFIG / name
    if not path.exists():
        atomic_write(path, content.encode("utf-8"))


def main() -> None:
    for path in (DATA, CONFIG, RUNTIME, CREDENTIALS):
        private_directory(path)
    (DATA / "backups").mkdir(exist_ok=True)
    prepare_credentials()
    # 每个实例使用固定且分离的 Vault / Runtime；同一数据卷禁止多个容器同时写入。
    os.environ.update(
        HOME=str(HOME),
        SYVRIO_CONFIG=str(CONFIG / "service.toml"),
        SYVRIO_VAULT=str(DATA / "vault"),
        SYVRIO_RUNTIME=str(RUNTIME),
        SYVRIO_CREDENTIALS_DIR=str(CREDENTIALS),
        SYVRIO_CREDENTIAL_BACKEND="file",
        PYTHONUNBUFFERED="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    write_default(
        "service.toml",
        f'vault = "{DATA / "vault"}"\nruntime = "{RUNTIME}"\n',
    )
    write_default(
        "memory.toml",
        "# 默认使用关键词检索；需要本地向量时安装 local-embed 后改为 hybrid。\n"
        '[retrieval]\nmethod = "keyword"\n',
    )
    write_default(
        "search.toml",
        "# 容器内不隐式下载或启动 Node.js 搜索守护进程。\n"
        '[search]\nauto_start = false\nbase_url = "http://host.docker.internal:3000"\n'
        'searxng_base_url = "http://host.docker.internal:8888"\n',
    )
    command = sys.argv[1:] or [
        sys.executable,
        "-m",
        "syvrio.cli",
        "web",
        "--host",
        "0.0.0.0",
        "--port",
        "8746",
    ]
    process = subprocess.Popen(command, start_new_session=True)

    def stop(signum, frame) -> None:
        os.killpg(process.pid, signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        raise SystemExit(process.wait())
    finally:
        # Web 自动启动的常驻后端必须一并停止，释放容器数据卷中的 Vault 锁。
        from syvrio.backend.entries.local.client import ResidentClient, discover_resident

        if endpoint := discover_resident(CONFIG / "service.toml"):
            try:
                ResidentClient.from_endpoint(endpoint).call("shutdown")
            except (OSError, ValueError):
                # 后端已退出时无需重复停止。
                pass


if __name__ == "__main__":
    main()
