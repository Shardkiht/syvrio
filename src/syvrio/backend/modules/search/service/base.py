from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from collections.abc import Sequence
from datetime import date, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from syvrio.backend.infra.base.errors import ErrorMessage, SyvrioError
from syvrio.backend.modules.search.models import (
    FetchQuery,
    FetchResult,
    ProviderError,
    ProviderErrorKind,
)

# 常见 TUN 代理的合成 DNS 段，仅用于域名解析结果，不放行直接 IP 目标。
DEFAULT_FAKE_IPV4 = "198.18.0.0/15"
DEFAULT_FAKE_IP_CIDRS = f"2001:2::/48,{DEFAULT_FAKE_IPV4}"


def _fake_ip_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """与 open-websearch 同名的 FAKE_IP_CIDRS：代理的合成 DNS 结果不算私网目标。"""
    networks = []
    raw = os.environ.get("FAKE_IP_CIDRS", DEFAULT_FAKE_IP_CIDRS)
    for item in raw.split(","):
        try:
            networks.append(ipaddress.ip_network(item.strip(), strict=False))
        except ValueError:
            continue
    return tuple(networks)


_TRANSITION_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "64:ff9b::/96",  # NAT64 well-known prefix
        "64:ff9b:1::/48",  # NAT64 local-use prefix
        "::/96",  # IPv4-compatible（已废弃）
        "2001::/32",  # Teredo
        "2002::/16",  # 6to4
    )
)


def _is_blocked_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    allowed: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        elif any(address in network for network in _TRANSITION_NETWORKS):
            return True
    # 这些类别即使 Python 3.12 的 is_global 返回 True 也必须拒绝。
    if (
        address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or address.is_link_local
        or address.is_loopback
    ):
        return True
    # FAKE_IP_CIDRS 只允许用于域名解析结果；字面 IP 传入的 allowed 为空。
    if any(address in network for network in allowed):
        return False
    if address.is_private:
        return True
    if address.is_global:
        return False
    return True


def assert_public_fetch_url(url: str, label: str = "Fetch URL") -> None:
    """抓取入口只接受公网 http(s) 地址，作为上游 daemon 校验之外的纵深防御。"""
    if "\\" in url or any(
        character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F for character in url
    ):
        raise ValueError(
            ErrorMessage.MUST_NOT_CONTAIN_BACKSLASHES_WHITESPACE_OR_CONTROL_CHARACTERS.format(label)
        )
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError(ErrorMessage.MUST_NOT_CONTAIN_A_USERNAME_OR_PASSWORD.format(label))
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError(ErrorMessage.MUST_USE_HTTP_OR_HTTPS.format(label))
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise ValueError(ErrorMessage.MUST_INCLUDE_A_HOSTNAME.format(label))
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError(ErrorMessage.MUST_NOT_TARGET_THE_LOCAL_HOST.format(label))
    allowed = _fake_ip_networks()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _is_blocked_address(literal, ()):
            raise ValueError(ErrorMessage.MUST_NOT_TARGET_A_PRIVATE_OR_LOCAL_ADDRESS.format(label))
        return
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except ValueError:
        raise ValueError(ErrorMessage.HAS_AN_INVALID_PORT.format(label)) from None
    except OSError as exc:
        raise ValueError(ErrorMessage.HOSTNAME_COULD_NOT_BE_RESOLVED.format(label, host)) from exc
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if _is_blocked_address(address, allowed):
            raise ValueError(
                ErrorMessage.RESOLVES_TO_A_NON_PUBLIC_ADDRESS_THE_FETCH_WAS_REJECTED.format(label)
            )


def normalize_search_engines(
    value: object, allowed: Sequence[str], limit: int = 0
) -> tuple[str, ...]:
    """把单个或一组引擎名规范化；auto 和空值表示使用配置默认；limit=0 表示不限。"""
    if value is None:
        return ()
    if isinstance(value, str):
        # 部分供应商将数组类型的工具参数序列化为 JSON 字符串。
        if value.strip().startswith("["):
            try:
                value = json.loads(value)
            except ValueError:
                raise ValueError(
                    ErrorMessage.SEARCH_ENGINE_MUST_BE_A_VALID_JSON_ARRAY_OR_ENGINE
                ) from None
            if not isinstance(value, list):
                raise ValueError(ErrorMessage.SEARCH_ENGINE_MUST_BE_A_LIST_OF_STRINGS)
            return normalize_search_engines(value, allowed, limit)
        values = [value]
    elif isinstance(value, (list, tuple)):
        if not all(isinstance(item, str) for item in value):
            raise ValueError(ErrorMessage.SEARCH_ENGINE_ENTRIES_MUST_BE_STRINGS)
        values = []
        for item in value:
            # 双重序列化：有的 provider 会把数组元素本身也编码成 JSON 字符串
            # （如 ["[\"baidu\"]"]），解析还原而不是当成引擎名报错。
            stripped = item.strip()
            if stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    raise ValueError(
                        ErrorMessage.SEARCH_ENGINE_MUST_BE_A_VALID_JSON_ARRAY_OR_ENGINE
                    ) from None
                if not isinstance(parsed, list) or not all(
                    isinstance(inner, str) for inner in parsed
                ):
                    raise ValueError(ErrorMessage.SEARCH_ENGINE_MUST_BE_A_LIST_OF_STRINGS)
                values.extend(parsed)
            else:
                values.append(item)
    else:
        raise ValueError(ErrorMessage.SEARCH_ENGINE_MUST_BE_A_STRING_OR_LIST_OF_STRINGS)

    selected: list[str] = []
    allowed_set = set(allowed)
    for item in values:
        name = item.strip().lower()
        if not name or name == "auto":
            continue
        if name not in allowed_set:
            raise ValueError(ErrorMessage.UNSUPPORTED_SEARCH_ENGINE.format(name))
        if name not in selected:
            selected.append(name)
    if limit > 0 and len(selected) > limit:
        raise ValueError(ErrorMessage.AT_MOST_SEARCH_ENGINES.format(limit))
    return tuple(selected)


def normalize_search_providers(value: object, limit: int = 8) -> tuple[str, ...]:
    """规范化 LLM 推荐的 Provider 列表：去重、保序、限制长度。

    兼容部分模型把数组序列化成 JSON 字符串的调用方式；空值返回 ()。
    """
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                raise ValueError(
                    ErrorMessage.PROVIDERS_MUST_BE_A_VALID_JSON_ARRAY_OR_PROVIDER_NAME
                ) from None
            if not isinstance(parsed, list):
                raise ValueError(ErrorMessage.PROVIDERS_MUST_BE_A_LIST_OF_STRINGS)
            value = parsed
        else:
            value = [text]
    if not isinstance(value, (list, tuple)):
        raise ValueError(ErrorMessage.PROVIDERS_MUST_BE_A_LIST_OF_STRINGS)
    if not all(isinstance(item, str) for item in value):
        raise ValueError(ErrorMessage.PROVIDERS_ENTRIES_MUST_BE_STRINGS)
    selected: list[str] = []
    for item in value:
        name = item.strip().lower()
        if name and name not in selected:
            selected.append(name)
    if len(selected) > limit:
        raise ValueError(ErrorMessage.AT_MOST_PROVIDERS.format(limit))
    return tuple(selected)


class SearchArgumentError(SyvrioError, ValueError):
    def __init__(self, field: str, detail: str):
        super().__init__(detail)
        self.field = field


def join_search_snippets(description: object, excerpts: object) -> str:
    """保留摘要与补充片段的顺序，合并重复文字。"""
    parts = [description]
    if isinstance(excerpts, list):
        parts.extend(excerpts)
    return "\n\n".join(
        dict.fromkeys(part.strip() for part in parts if isinstance(part, str) and part.strip())
    )


def truncate_fetch_content(content: str, max_chars: int | None) -> tuple[str, bool]:
    """正文按 max_chars 截断；返回（截断后文本, 是否发生截断）。"""
    if max_chars is None or max_chars <= 0 or len(content) <= max_chars:
        return content, False
    return content[:max_chars], True


def page_result(
    provider: str, query: FetchQuery, *, body: object, url: object, title: object
) -> FetchResult:
    content = str(body or "").strip()
    if not content:
        raise ProviderError(
            provider,
            ProviderErrorKind.BAD_RESPONSE,
            ErrorMessage.THE_RESPONSE_DID_NOT_INCLUDE_CONTENT,
        )
    final_url = str(url or "").strip() or query.url
    text, truncated = truncate_fetch_content(content, query.max_chars)
    return FetchResult(query.url, final_url, str(title or "").strip() or final_url, text, truncated)


def normalize_url(url: str) -> str:
    """保守 URL 规范化：只合并 www.、utm_* 与普通锚点差异。

    m. 等站点变体与路径参数可能指向不同内容，不做激进合并；SPA 路由型
    片段（#/...、#!/...）也保留，避免把不同页面误合成一条。
    """
    url = url.strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url.rstrip("/")
    if not parts.scheme or not parts.netloc:
        return url.rstrip("/")
    host = parts.netloc.lower()
    if host.startswith("www.") and "@" not in host:
        host = host[4:]
    try:
        query = urlencode(
            [
                (key, value)
                for key, value in parse_qsl(parts.query, keep_blank_values=True)
                if not key.lower().startswith("utm_")
            ],
            doseq=True,
        )
    except ValueError:
        return url.rstrip("/")
    fragment = parts.fragment
    if fragment.startswith(("/", "!")):
        kept_fragment = fragment
    else:
        kept_fragment = ""
    return urlunsplit(
        (
            parts.scheme.lower(),
            host,
            parts.path.rstrip("/"),
            query,
            kept_fragment,
        )
    )


_DATE_PREFIX = re.compile(r"^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s]|$)")


def parse_published_date(value: object) -> str | None:
    """只保留可信的发布日期，统一为 YYYY-MM-DD。

    非法日期、早于 1990 年或明显晚于今天（允许 1 天时区误差）都返回 None，
    避免伪造日期参与时效排序。
    """
    if not isinstance(value, str):
        return None
    match = _DATE_PREFIX.match(value)
    if not match:
        return None
    try:
        day = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    if day.year < 1990 or day > date.today() + timedelta(days=1):
        return None
    return day.isoformat()
