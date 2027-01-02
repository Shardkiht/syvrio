"""系统运维与配置模块门面：Vault 离线维护、定时与手动备份、受管自更新、首次配置与分享设置。"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ANONYMOUS_SEARCH_PROVIDERS": ".setup",
    "BackupResult": ".models",
    "BackupScheduler": ".backup",
    "BackupService": ".backup",
    "DEFAULT_NGROK_ROUTE": ".web_share",
    "DEFAULT_NGROK_ROUTE_KEY": ".web_share",
    "MaintenanceError": ".maintenance",
    "NGROK_ROUTE_CANDIDATES": ".web_share",
    "NGROK_ROUTE_URLS": ".web_share",
    "NGROK_TUNNEL_CATALOG_URL": ".web_share",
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
    "current_route_candidates": ".web_share",
    "current_route_urls": ".web_share",
    "detect_ngrok_environment": ".web_share",
    "effective_ms": ".ngrok_probe",
    "has_managed_service": ".update_installer",
    "initialize_configured_vault": ".maintenance",
    "initialize_owned_vault": ".maintenance",
    "initialize_vault": ".maintenance",
    "local_setup": ".setup",
    "load_shortcuts": ".shortcuts",
    "normalize_provider_url": ".setup",
    "normalize_route_key": ".web_share",
    "open_vault": ".maintenance",
    "prepare_restart": ".update_worker",
    "prepare_vault_runtime": ".maintenance",
    "probe_candidates": ".ngrok_probe",
    "probe_public_health": ".ngrok_probe",
    "provision_vault": ".maintenance",
    "refresh_route_candidates": ".web_share",
    "register_update_routes": ".api",
    "resolve_config_entry": ".maintenance",
    "restore_database": ".maintenance",
    "route_key_for_url": ".web_share",
    "route_url_for_key": ".web_share",
    "run_worker": ".update_worker",
    "save_shortcuts": ".shortcuts",
    "score_candidate": ".ngrok_probe",
    "select_release": ".update_installer",
    "start": ".update_service",
    "status": ".update_service",
    "test_connection": ".setup",
    "update": ".update_installer",
    "update_managed": ".maintenance",
    "update_web_share_route": ".web_share",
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
