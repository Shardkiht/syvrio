"""仅供本机运维入口调用，不向网页暴露文件系统路径。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.paths import bind_runtime, runtime_path
from syvrio.backend.modules.memory import ensure_soul_initialized, is_vault_initialized

from ...infra.config import (
    Config,
    default_vault_path,
    load_config,
    load_uninitialized_config,
    resolve_config_path,
)
from ...infra.config.files import ConfigFiles
from ...infra.persistence import paths as local_paths
from ...infra.persistence.locking import LockTimeout
from ...infra.system.lease import BackendLease, physical_vault_lock

_IGNORED_VAULT_ENTRIES = frozenset(
    {
        ".backend.lock",
        "syvrio.sqlite3",
        "syvrio.sqlite3-wal",
        "syvrio.sqlite3-shm",
        "syvrio.sqlite3-journal",
    }
)


class MaintenanceError(SyvrioError, ValueError):
    pass


def provision_vault(paths: SyvrioPaths, initialize_memory: Callable[[], None]) -> dict:
    """初始化 Vault 主库与默认人设。"""
    initialize_memory()
    ensure_soul_initialized(paths, seed_default=True)
    return {"vault": str(paths.vault_dir)}


def open_vault(paths: SyvrioPaths, initialize_memory: Callable[[], None]) -> None:
    provision_vault(paths, initialize_memory)


def prepare_vault_runtime(paths: SyvrioPaths) -> None:
    """调用方持有后端租约，在写入前核对部署目录并恢复未完成的事务。"""
    bind_runtime(paths)


def vault_initialized(paths: SyvrioPaths) -> bool:
    """检查目标 Vault 是否已完成初始化（仅提前建库写入 settings 不算）。"""
    return is_vault_initialized(paths)


def resolve_config_entry(value: Path | str) -> Path:
    """将 CLI 传入的配置文件或目录参数（含尾部分隔符）解析为入口 TOML 路径。"""
    return resolve_config_path(value)


def initialize_owned_vault(
    config: Config, config_path: Path | None = None, *, force: bool = False
) -> dict:
    """调用方持有该物理 Vault 的后端租约。"""
    from syvrio.backend.modules.memory import MemoryService

    vault = config.vault
    paths = config.paths(config_path)
    if (
        vault.exists()
        and any(p.name not in _IGNORED_VAULT_ENTRIES for p in vault.iterdir())
        and not vault_initialized(paths)
        and not force
    ):
        raise MaintenanceError(f"{vault} 非空且不是 Syvrio 记忆库；确认无误后加 --force。")
    prepare_vault_runtime(paths)
    memory = MemoryService(config, config_path=config_path)
    return provision_vault(paths, memory.initialize_files)


def initialize_vault(
    config: Config, config_path: Path | None = None, *, force: bool = False
) -> dict:
    with BackendLease(config.paths(config_path)):
        return initialize_owned_vault(config, config_path, force=force)


@contextmanager
def configured_maintenance(
    config_path: Path | None, *, initial_vault: Path | None = None
) -> Iterator[tuple[Config, Path]]:
    """首次部署可指定目录。已有部署的维护操作始终使用配置中的 Vault。"""
    path = resolve_config_path(config_path).resolve()
    layout = ConfigFiles(path)
    requested = initial_vault.expanduser().resolve() if initial_vault is not None else None
    stored, runtime = layout.connection_locations(required=False)
    if requested is not None and stored and Path(stored).expanduser().resolve() != requested:
        raise MaintenanceError("此部署已配置 Vault，请使用当前配置重新运行初始化。")
    selected = SyvrioPaths(
        Path(stored or requested or default_vault_path()), runtime_path(runtime), path
    )
    with BackendLease(selected):
        # 获得租约后按最新配置复核目录，防止维护操作写入另一个位置。
        stored, current_runtime = layout.connection_locations(required=False)
        if path.exists() or layout.journal.exists():
            cfg = load_config(path)
        else:
            cfg = load_uninitialized_config(
                path,
                requested or default_vault_path(),
                current_runtime or runtime,
            )
        if requested is not None and not stored:
            cfg.vault = requested
        if cfg.paths(path) != selected:
            raise MaintenanceError("部署目录已变更，请重新打开配置。")
        yield cfg, path


def initialize_configured_vault(
    config_path: Path | None, vault: Path | None, *, force: bool = False
) -> dict:
    with configured_maintenance(config_path, initial_vault=vault) as (cfg, path):
        result = initialize_owned_vault(cfg, path, force=force)
        ConfigFiles(path).initialize_vault(cfg.vault)
    return {**result, "config_path": str(path)}


def verify_local_attachments(
    vault: Path,
    *,
    remote_verify: Callable[[tuple[str, str]], tuple[int, list[str]]],
    config_path: Path | None = None,
) -> tuple[int, list[str]]:
    from syvrio.backend.modules.sessions import open_session_query

    from ...infra.system.endpoint import client_paths
    from ...infra.system.lease import discover

    if not vault.is_dir():
        raise MaintenanceError(f"未找到待核验的 Vault 目录：{vault}")
    # 离线核验可以读取备份副本。活动目录须交给持有它的后端核验。
    lock = physical_vault_lock(vault)
    try:
        lock.acquire(0)
    except LockTimeout:
        paths = client_paths(config_path)
        endpoint = discover(paths) if paths.vault_dir == vault.resolve() else None
        if endpoint is None:
            raise MaintenanceError(
                "该 Vault 正被另一个后端使用，请在其配置下核验或先关闭服务。"
            ) from None
        checked, errors = remote_verify(endpoint)
        return checked, errors
    try:
        return open_session_query(vault).verify_attachments()
    finally:
        lock.release()


def update_managed(on_progress, config_path: Path | None = None) -> str:
    from . import config_options, prepare_restart, update

    root = local_paths.update_root()
    cfg_file = resolve_config_path(config_path)
    try:
        options = config_options(cfg_file)
    except FileNotFoundError as exc:
        raise MaintenanceError(
            f"服务配置文件缺失（{cfg_file}），请先在 service.toml 中配置 [update] 段。"
        ) from exc
    restart = (
        partial(prepare_restart, paths=load_config(cfg_file).paths(cfg_file))
        if config_path is not None
        else prepare_restart
    )
    return update(root, *options, prepare_restart=restart, on_progress=on_progress)


def backup_database(config_path, destination):
    from ...infra.persistence.backup import assemble

    with configured_maintenance(config_path) as (config, _):
        return assemble(config.vault, destination)


def restore_database(source, destination):
    from ...infra.persistence.backup import assemble

    return assemble(source, destination, restore=True)
