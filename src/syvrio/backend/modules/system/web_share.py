"""Web 分享配置校验、线路目录与持久化。"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

import httpx

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.config import Config, WebShareConfig, update_config
from syvrio.backend.infra.system.hosts import normalize_domain

NGROK_TUNNEL_CATALOG_URL = "https://s3.amazonaws.com/dns.ngrok.com/tunnel.json"
_CATALOG_TTL_SECONDS = 6 * 3600.0
_CATALOG_RETRY_SECONDS = 60.0
_CATALOG_MAX_BYTES = 256 * 1024
_CONNECT_HOST_RE = re.compile(r"^connect\.([a-z0-9][a-z0-9-]{0,31})\.ngrok-agent\.com$")

# 离线或官方目录拉取失败时的内置兜底清单（覆盖 ngrok 当前全部官方区域，亚太优先排序）。
NGROK_ROUTE_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("ap", "connect.ap.ngrok-agent.com:443"),
    ("jp", "connect.jp.ngrok-agent.com:443"),
    ("au", "connect.au.ngrok-agent.com:443"),
    ("in", "connect.in.ngrok-agent.com:443"),
    ("us-cal-1", "connect.us-cal-1.ngrok-agent.com:443"),
    ("us", "connect.us.ngrok-agent.com:443"),
    ("eu", "connect.eu.ngrok-agent.com:443"),
    ("sa", "connect.sa.ngrok-agent.com:443"),
)
NGROK_ROUTE_URLS: dict[str, str] = dict(NGROK_ROUTE_CANDIDATES)
DEFAULT_NGROK_ROUTE_KEY = "ap"
DEFAULT_NGROK_ROUTE = NGROK_ROUTE_URLS[DEFAULT_NGROK_ROUTE_KEY]

_BUILTIN_ORDER: tuple[str, ...] = tuple(key for key, _ in NGROK_ROUTE_CANDIDATES)
_catalog_lock = threading.Lock()
_cached_candidates: tuple[tuple[str, str], ...] = NGROK_ROUTE_CANDIDATES
_catalog_expires_at: float = 0.0


def _parse_ngrok_tunnel_catalog(payload: object) -> tuple[tuple[str, str], ...]:
    """从 ngrok 官方 tunnel.json 提取 v3 agent 接入点，保留内置优先顺序并附带新发现区域。"""
    if not isinstance(payload, dict):
        return ()
    discovered: dict[str, str] = {}
    for raw_host, addrs in payload.items():
        if not isinstance(raw_host, str):
            continue
        match = _CONNECT_HOST_RE.fullmatch(raw_host.strip().lower())
        if match is None:
            continue
        if not isinstance(addrs, list) or not any(
            isinstance(ip, str) and ip.strip() for ip in addrs
        ):
            continue
        region = match.group(1)
        discovered[region] = f"connect.{region}.ngrok-agent.com:443"
    if not discovered:
        return ()
    ordered: list[tuple[str, str]] = [
        (key, discovered[key]) for key in _BUILTIN_ORDER if key in discovered
    ]
    extras = sorted(key for key in discovered if key not in NGROK_ROUTE_URLS)
    ordered.extend((key, discovered[key]) for key in extras)
    return tuple(ordered)


def current_route_candidates() -> tuple[tuple[str, str], ...]:
    """返回当前生效的 ngrok 候选节点列表（纯内存读取，不阻塞网络）。"""
    with _catalog_lock:
        return _cached_candidates


def current_route_urls() -> dict[str, str]:
    """返回当前生效的 ngrok 线路键到接入地址的映射。"""
    return dict(current_route_candidates())


async def _fetch_tunnel_catalog(
    timeout: float,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[tuple[str, str], ...]:
    async def _read(http: httpx.AsyncClient) -> tuple[tuple[str, str], ...]:
        async with http.stream("GET", NGROK_TUNNEL_CATALOG_URL) as response:
            if response.status_code != 200:
                return ()
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > _CATALOG_MAX_BYTES:
                    return ()
                chunks.append(chunk)
        payload = json.loads(b"".join(chunks).decode("utf-8"))
        return _parse_ngrok_tunnel_catalog(payload)

    try:
        if client is not None:
            return await _read(client)
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=timeout,
            follow_redirects=False,
        ) as http:
            return await _read(http)
    except Exception:
        return ()


async def refresh_route_candidates(
    *,
    force: bool = False,
    timeout: float = 2.5,
    client: httpx.AsyncClient | None = None,
) -> tuple[tuple[str, str], ...]:
    """拉取 ngrok 官方 tunnel.json 刷新节点目录并按 TTL 缓存；失败时保留上次结果或内置兜底。"""
    global _cached_candidates, _catalog_expires_at
    now = time.monotonic()
    if not force:
        with _catalog_lock:
            if now < _catalog_expires_at:
                return _cached_candidates
    discovered = await _fetch_tunnel_catalog(timeout, client=client)
    checked_at = time.monotonic()
    with _catalog_lock:
        if discovered:
            _cached_candidates = discovered
            _catalog_expires_at = checked_at + _CATALOG_TTL_SECONDS
        else:
            _catalog_expires_at = checked_at + _CATALOG_RETRY_SECONDS
        return _cached_candidates


def normalize_route_key(value: str | None) -> str:
    """规范化 ngrok 线路键；空串表示自动选择，非法值抛出 ValueError。"""
    if value is None:
        return ""
    key = value.strip().lower()
    if not key:
        return ""
    if key not in current_route_urls():
        raise ValueError(ErrorMessage.UNSUPPORTED_NGROK_ROUTE_KEY)
    return key


def route_key_for_url(url: str | None) -> str:
    """按节点地址反查线路键；未知地址返回空串。"""
    target = (url or "").strip()
    for key, candidate in current_route_candidates():
        if target == candidate:
            return key
    return ""


def route_url_for_key(key: str | None) -> str:
    """按线路键取节点地址；空串或 None 回落到默认线路。"""
    normalized = normalize_route_key(key)
    if not normalized:
        return DEFAULT_NGROK_ROUTE
    return current_route_urls().get(normalized, DEFAULT_NGROK_ROUTE)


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
