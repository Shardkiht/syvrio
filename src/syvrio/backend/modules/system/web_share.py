"""Web 分享配置校验、线路目录与持久化。"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import asdict, replace
from pathlib import Path

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.config import Config, WebShareConfig, update_config
from syvrio.backend.infra.system.hosts import normalize_domain

NGROK_ROUTE_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("ap", "connect.ap.ngrok-agent.com:443"),
    ("jp", "connect.jp.ngrok-agent.com:443"),
    ("au", "connect.au.ngrok-agent.com:443"),
)
NGROK_ROUTE_URLS: dict[str, str] = dict(NGROK_ROUTE_CANDIDATES)
DEFAULT_NGROK_ROUTE_KEY = "ap"
DEFAULT_NGROK_ROUTE = NGROK_ROUTE_URLS[DEFAULT_NGROK_ROUTE_KEY]


def normalize_route_key(value: str | None) -> str:
    """规范化 ngrok 线路键；空串表示自动选择，非法值抛出 ValueError。"""
    if value is None:
        return ""
    key = value.strip().lower()
    if not key:
        return ""
    if key not in NGROK_ROUTE_URLS:
        raise ValueError(ErrorMessage.UNSUPPORTED_NGROK_ROUTE_KEY)
    return key


def route_key_for_url(url: str | None) -> str:
    """按节点地址反查线路键；未知地址返回空串。"""
    target = (url or "").strip()
    for key, candidate in NGROK_ROUTE_CANDIDATES:
        if target == candidate:
            return key
    return ""


def route_url_for_key(key: str | None) -> str:
    """按线路键取节点地址；空串或 None 回落到默认线路。"""
    normalized = normalize_route_key(key)
    return NGROK_ROUTE_URLS[normalized] if normalized else DEFAULT_NGROK_ROUTE


def configure_web_share(
    config: Config,
    config_path: Path | None,
    domain: str,
    github_id: str | None,
    *,
    save: bool = False,
) -> dict:
    """校验 ngrok 域名与 GitHub 数字账号 ID，按需持久化到配置库。"""
    try:
        host = normalize_domain(domain or config.web_share.domain)
    except ValueError as exc:
        raise ValueError(
            ErrorMessage.USE_DOMAIN_TO_PROVIDE_THE_FULL_NGROK_HOSTNAME_FOR_EXAMPLE
        ) from exc
    account = config.web_share.github_user_id if github_id is None else github_id
    if not re.fullmatch(r"[1-9][0-9]{0,19}", account):
        raise ValueError(ErrorMessage.USE_GITHUB_ID_TO_PROVIDE_THE_NUMERIC_GITHUB_ACCOUNT_ALLOWED)
    share = WebShareConfig(
        domain=host,
        github_user_id=account,
        auto_route=config.web_share.auto_route,
        preferred_route=config.web_share.preferred_route,
    )
    if save and config.web_share != share:
        update_config(config_path, config, web_share=share)
    return asdict(share)


def _ngrok_config_candidates() -> list[Path]:
    paths: list[Path] = []
    explicit = os.environ.get("NGROK_CONFIG", "").strip()
    if explicit:
        first = explicit.split(os.pathsep)[0].strip().strip('"')
        if first:
            paths.append(Path(first).expanduser())
    home = Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        paths.append(Path(xdg).expanduser() / "ngrok" / "ngrok.yml")
    paths.extend(
        [
            home / ".config" / "ngrok" / "ngrok.yml",
            home / "Library" / "Application Support" / "ngrok" / "ngrok.yml",
        ]
    )
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        paths.append(Path(local_app_data) / "ngrok" / "ngrok.yml")
    return paths


def detect_ngrok_environment() -> dict[str, bool]:
    """实时检测本机 ngrok CLI 与 authtoken 是否就绪（仅返回布尔值，不暴露任何凭据）。"""
    installed = shutil.which("ngrok") is not None
    token_configured = bool(os.environ.get("NGROK_AUTHTOKEN", "").strip())
    if not token_configured:
        for candidate in _ngrok_config_candidates():
            try:
                if not candidate.is_file():
                    continue
                content = candidate.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            match = re.search(r"^\s*authtoken\s*:\s*([^#\r\n]+)", content, re.MULTILINE)
            if match and match.group(1).strip().strip("'\""):
                token_configured = True
                break
    return {
        "ngrok_installed": installed,
        "ngrok_token_configured": token_configured,
    }


def update_web_share_route(
    config: Config,
    config_path: Path | None,
    *,
    auto_route: bool | None = None,
    preferred_route: str | None = None,
    require_configured: bool = True,
) -> WebShareConfig:
    """校验并持久化 ngrok 线路选项；未在本地完成分享配置前默认禁止启用或更改线路。"""
    current = config.web_share
    if require_configured and not (current.domain and current.github_user_id):
        raise ValueError(ErrorMessage.CONFIGURE_WEB_SHARE_BEFORE_ROUTE)
    next_auto = current.auto_route if auto_route is None else bool(auto_route)
    next_route = (
        current.preferred_route if preferred_route is None else normalize_route_key(preferred_route)
    )
    share = replace(current, auto_route=next_auto, preferred_route=next_route)
    if share != current:
        update_config(config_path, config, web_share=share)
    return config.web_share
