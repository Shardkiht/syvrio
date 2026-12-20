"""联网搜索路由状态：存放在主库 settings 表的 search_routing 键中。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from syvrio.backend.infra.base.paths import SyvrioPaths

from ..persistence.settings import delete_setting, write_setting
from .files import DYNAMIC_DEFAULTS, ConfigError, ConfigWriteError, static_defaults

SEARCH_ROUTING_KEY = "search_routing"


@dataclass(frozen=True, slots=True)
class SearchRouting:
    """设置面板可以改写的全部路由状态。"""

    enabled: bool
    search_providers: list[str]
    fetch_providers: list[str]


def _check(routing: SearchRouting) -> None:
    if not isinstance(routing.enabled, bool):
        raise ConfigError("联网搜索开关必须是布尔值。")
    for name, providers in (
        ("search.providers", routing.search_providers),
        ("fetch.providers", routing.fetch_providers),
    ):
        if any(not isinstance(item, str) or not item.strip() for item in providers):
            raise ConfigError(f"配置字段 {name} 必须是字符串数组。")
    if not routing.search_providers:
        raise ConfigError("配置字段 search.providers 不能为空；关闭联网搜索请使用 enabled。")


def default_routing() -> SearchRouting:
    """内置默认路由，与 DYNAMIC_DEFAULTS 保持一致。"""
    defaults = DYNAMIC_DEFAULTS[SEARCH_ROUTING_KEY]
    return SearchRouting(
        bool(defaults["enabled"]),
        [str(item) for item in defaults["providers"]],
        [str(item) for item in defaults["fetch_providers"]],
    )


def default_searxng_url() -> str:
    """内置默认的 SearXNG 实例地址；与它相同时，配置分不出用户是否配置过实例。"""
    return str(static_defaults()["search"]["searxng_base_url"])


def write_search_routing(paths: SyvrioPaths, routing: SearchRouting) -> None:
    """校验并将搜索路由写入主库 settings 表。"""
    _check(routing)
    try:
        write_setting(
            paths,
            SEARCH_ROUTING_KEY,
            {
                "enabled": routing.enabled,
                "providers": list(routing.search_providers),
                "fetch_providers": list(routing.fetch_providers),
            },
        )
    except sqlite3.Error as exc:
        raise ConfigWriteError(f"无法将搜索路由写入主库 settings 表：{exc}") from exc


def clear_search_routing(paths: SyvrioPaths) -> None:
    """移除主库中的路由覆盖，回到内置默认路由。"""
    try:
        delete_setting(paths, SEARCH_ROUTING_KEY)
    except sqlite3.Error as exc:
        raise ConfigWriteError(f"无法重置主库 settings 表中的搜索路由：{exc}") from exc
