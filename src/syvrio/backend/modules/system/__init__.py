"""系统运维与配置模块门面：Vault 离线维护、定时与手动备份、受管自更新、首次配置与分享设置。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ANONYMOUS_SEARCH_PROVIDERS": ".setup",
    "BackupResult": ".models",
    "BackupScheduler": ".backup",
    "BackupService": ".backup",
    "MaintenanceError": ".maintenance",
    "PRESETS": ".setup",
    "ProgressCallback": ".models",
    "ProviderPreset": ".setup",
    "SEARCH_CREDENTIAL_NAMES": ".setup",
    "SEARCH_PROVIDER_LABELS": ".setup",
    "SHORTCUT_ACTIONS": ".shortcuts",
    "ShortcutSettingsError": ".shortcuts",
    "STARTUP_SECONDS": ".update_installer",
    "SetupSession": ".setup",
    "UNIT": ".update_service",
    "UpdateError": ".update_installer",
    "UpdateProgress": ".models",
    "backup_database": ".maintenance",
    "check": ".update_service",
    "check_release": ".update_installer",
    "config_options": ".update_installer",
    "configure_web_share": ".web_share",
    "configured_maintenance": ".maintenance",
    "has_managed_service": ".update_installer",
    "initialize_configured_vault": ".maintenance",
    "initialize_owned_vault": ".maintenance",
    "initialize_vault": ".maintenance",
    "local_setup": ".setup",
    "load_shortcuts": ".shortcuts",
    "normalize_provider_url": ".setup",
    "open_vault": ".maintenance",
    "prepare_restart": ".update_worker",
    "prepare_vault_runtime": ".maintenance",
    "provision_vault": ".maintenance",
    "register_update_routes": ".api",
    "resolve_config_entry": ".maintenance",
    "restore_database": ".maintenance",
    "run_worker": ".update_worker",
    "save_shortcuts": ".shortcuts",
    "select_release": ".update_installer",
    "start": ".update_service",
    "status": ".update_service",
    "test_connection": ".setup",
    "update": ".update_installer",
    "update_managed": ".maintenance",
    "vault_initialized": ".maintenance",
    "verify_local_attachments": ".maintenance",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
