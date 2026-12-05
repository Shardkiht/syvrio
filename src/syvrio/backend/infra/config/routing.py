"""联网搜索路由的局部写回：只改入口 config.toml 中的三个键，其余原文（含注释）不动。"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from .files import ConfigError, ConfigFiles, package_defaults, toml_literal

SEARCH = "search"
FETCH = "fetch"
# 允许由设置面板改写的键：表名 → 键名。其余 search/fetch 字段只能手工编辑。
ROUTING_KEYS: dict[str, tuple[str, ...]] = {
    SEARCH: ("enabled", "providers"),
    FETCH: ("providers",),
}

_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?$")
_KEY = re.compile(r"^\s*(?P<key>[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\s*=\s?(?P<value>.*)$")
_MISSING = object()


@dataclass(frozen=True, slots=True)
class SearchRouting:
    """设置面板可以改写的全部路由状态。"""

    enabled: bool
    search_providers: list[str]
    fetch_providers: list[str]


def _scan(text: str, *, stop_at_comment: bool) -> tuple[int, int, bool]:
    """扫描 TOML 片段，返回 (字符串外首个 # 的下标或 -1, 括号深度, 是否停在未闭合的字符串内)。"""
    depth = 0
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char == "#":
            if stop_at_comment:
                return i, depth, False
            # 续行检测时注释只到行尾，不参与括号配平。
            end_of_line = text.find("\n", i)
            if end_of_line < 0:
                break
            i = end_of_line
        elif char in "\"'":
            delimiter = char * 3 if text.startswith(char * 3, i) else char
            i += len(delimiter)
            while True:
                end = text.find(delimiter, i)
                if end < 0:
                    return -1, depth, True
                if delimiter == '"':
                    # 基本字符串里的转义引号不结束字符串。
                    backslashes = 0
                    while text[end - 1 - backslashes] == "\\":
                        backslashes += 1
                    if backslashes % 2:
                        i = end + 1
                        continue
                i = end + len(delimiter)
                break
        else:
            if char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            i += 1
    return -1, depth, False


def _split(text: str) -> tuple[str, str]:
    """把一段 TOML 拆成值部分与其后的注释；没有注释时第二项为空串。"""
    comment_at, _, _ = _scan(text, stop_at_comment=True)
    return (text, "") if comment_at < 0 else (text[:comment_at], text[comment_at:])


def _closed(text: str) -> bool:
    """值是否已经完整：括号配平且没有停在跨行字符串里。"""
    _, depth, open_string = _scan(text, stop_at_comment=False)
    return depth <= 0 and not open_string


def _suffix(comment: str) -> str:
    comment = comment.strip()
    return f" {comment}" if comment else ""


def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _target(scope: str, name: str) -> tuple[str, str] | None:
    """键名对应的路由键；根表的点分键（search.providers）与表内键同等对待。"""
    if scope:
        return (scope, name) if name in ROUTING_KEYS.get(scope, ()) else None
    section, dot, leaf = name.partition(".")
    return (section, leaf) if dot and leaf in ROUTING_KEYS.get(section, ()) else None


def _multiline_array(
    lead: str, items: Sequence[str], block: Sequence[str], indent: str
) -> list[str]:
    """沿用原来的逐行数组：仍保留的元素整行复用（含行内注释），其余元素按行追加。"""
    pad = "  "
    notes: list[str] = []
    kept: dict[str, str] = {}
    for line in block[1:]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            notes.append(line)
            continue
        value, comment = _split(stripped)
        literal = value.strip().rstrip(",").strip()
        if not literal or literal in kept:
            continue
        pad = _indent_of(line) or pad
        kept[literal] = f"{pad}{literal},{_suffix(comment)}"
    closing = block[-1]
    lines = [f"{lead.rstrip()} [", *notes]
    for item in items:
        literal = toml_literal(item)
        lines.append(kept.get(literal, f"{pad}{literal},"))
    lines.append(closing if closing.strip().startswith("]") else f"{indent}]")
    return lines


def _rewrite(line: str, match: re.Match[str], block: list[str], wanted: object) -> list[str]:
    lead = line[: match.start("value")]
    comment = _split(line[match.start("value") :])[1]
    if isinstance(wanted, list):
        items = [str(item) for item in wanted]
        if len(block) == 1:
            return [f"{lead}{toml_literal(items)}{_suffix(comment)}"]
        return _multiline_array(lead, items, block, _indent_of(line))
    return [f"{lead}{'true' if wanted else 'false'}{_suffix(comment)}"]


def _render(name: str, wanted: object) -> str:
    if isinstance(wanted, list):
        return f"{name} = {toml_literal([str(item) for item in wanted])}"
    return f"{name} = {'true' if wanted else 'false'}"


def apply_routing(text: str, values: Mapping[str, Mapping[str, object | None]]) -> str:
    """在原文上设置（值）或移除（None）路由键；未提到的键原样保留。"""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    output: list[str] = []
    scope = ""
    seen: set[tuple[str, str]] = set()
    # 以根表点分键形式出现的路由表，补写键时需要带上表名前缀。
    dotted: set[str] = set()
    # 每张表（或根表的同名点分键）最后一行正文之后的位置，供补写缺失的键。
    content_end: dict[str, int] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        header = _HEADER.match(line)
        if header:
            scope = header.group(1).replace(" ", "")
            output.append(line)
            if scope in ROUTING_KEYS:
                content_end[scope] = len(output)
            index += 1
            continue
        stripped = line.strip()
        match = _KEY.match(line) if stripped and not stripped.startswith("#") else None
        if match is None:
            output.append(line)
            index += 1
            continue
        # 单行值可能续行：先收齐整个值，续行内容不再按独立行解析。
        block = [line]
        while not _closed("\n".join(block)[match.start("value") :]) and index + 1 < len(lines):
            index += 1
            block.append(lines[index])
        output.extend(block)
        name = match.group("key")
        target = _target(scope, name)
        if target is not None:
            holder = scope or target[0]
            wanted = values.get(target[0], {}).get(target[1], _MISSING)
            if wanted is not _MISSING:
                seen.add(target)
                if wanted is not None:
                    del output[-len(block) :]
                    output.extend(_rewrite(line, match, block, wanted))
                else:
                    # 移除值时保留多行值里独立的注释行；元素自己的行内注释随元素移除。
                    del output[-len(block) :]
                    output.extend(item for item in block[1:] if item.strip().startswith("#"))
        elif scope:
            holder = scope
        else:
            # 根表的点分键归入它所属的表，例如 search.timeout 归 search。
            section, has_dot, leaf = name.partition(".")
            holder = section if has_dot and leaf else ""
        if holder in ROUTING_KEYS:
            content_end[holder] = len(output)
            if not scope:
                dotted.add(holder)
        index += 1
    # 原文中没有的键：补到对应表（或根表同名点分键）的末尾；两者都没有时在文件末尾新建表。
    additions: dict[str, list[tuple[str, object]]] = {}
    for table, keys in ROUTING_KEYS.items():
        for key in keys:
            wanted = values.get(table, {}).get(key, _MISSING)
            if wanted is _MISSING or wanted is None or (table, key) in seen:
                continue
            additions.setdefault(table, []).append((key, wanted))
    appended = [table for table in additions if table not in content_end]
    for table in sorted(additions, key=lambda item: content_end.get(item, -1), reverse=True):
        if table in appended:
            continue
        prefix = f"{table}." if table in dotted else ""
        output[content_end[table] : content_end[table]] = [
            _render(f"{prefix}{key}", wanted) for key, wanted in additions[table]
        ]
    if appended:
        while output and not output[-1].strip():
            output.pop()
        for table in appended:
            if output:
                output.append("")
            output.append(f"[{table}]")
            output.extend(_render(key, wanted) for key, wanted in additions[table])
        output.append("")
    return newline.join(output)


def _explicit_tables(text: str) -> set[str]:
    """原文中显式声明了 [table] 表头的表名；仅靠根表点分键隐式创建的表不计入。"""
    tables: set[str] = set()
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        header = _HEADER.match(line)
        if header:
            tables.add(header.group(1).replace(" ", ""))
            index += 1
            continue
        stripped = line.strip()
        match = _KEY.match(line) if stripped and not stripped.startswith("#") else None
        if match is not None:
            block = [line]
            while not _closed("\n".join(block)[match.start("value") :]) and index + 1 < len(lines):
                index += 1
                block.append(lines[index])
        index += 1
    return tables


def _verify(before: str, after: str, values: Mapping[str, Mapping[str, object | None]]) -> None:
    """复核新原文：除本次改写的键以外，解析结果必须与原文完全一致。"""
    try:
        expected = tomllib.loads(before)
        explicit = _explicit_tables(before)
        for table, keys in values.items():
            removed = False
            for key, value in keys.items():
                if value is None:
                    if isinstance(expected.get(table), dict) and key in expected[table]:
                        expected[table].pop(key, None)
                        removed = True
                else:
                    expected.setdefault(table, {})[key] = deepcopy(value)
            # 仅由根表点分键隐式建出的表，在删空全部键后会随行消失，不再保留空字典。
            if removed and table not in explicit and expected.get(table) == {}:
                expected.pop(table, None)
        if tomllib.loads(after) != expected:
            raise ConfigError("无法在保留注释的前提下更新联网搜索路由，配置文件未被修改。")
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"无法在保留注释的前提下更新联网搜索路由：{exc}") from exc


def _write(path: Path, values: Mapping[str, Mapping[str, object | None]]) -> None:
    layout = ConfigFiles(path)
    with layout.lock:
        layout.recover()
        try:
            before = path.read_text(encoding="utf-8") if path.exists() else ""
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f"无法读取配置文件 {path}: {exc}") from exc
        updated = apply_routing(before, values)
        if updated == before:
            return
        _verify(before, updated, values)
        layout.write_entry(updated)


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
    """内置默认路由，与 infra/config/defaults 中的取值保持一致。"""
    defaults = package_defaults()
    return SearchRouting(
        bool(defaults[SEARCH]["enabled"]),
        [str(item) for item in defaults[SEARCH]["providers"]],
        [str(item) for item in defaults[FETCH]["providers"]],
    )


def default_searxng_url() -> str:
    """内置默认的 SearXNG 实例地址；与它相同时，配置分不出用户是否配置过实例。"""
    return str(package_defaults()[SEARCH]["searxng_base_url"])


def write_search_routing(path: Path, routing: SearchRouting) -> None:
    """只改三个路由键；对应的表不存在时在文件末尾新建。"""
    _check(routing)
    _write(
        path,
        {
            SEARCH: {"enabled": routing.enabled, "providers": list(routing.search_providers)},
            FETCH: {"providers": list(routing.fetch_providers)},
        },
    )


def clear_search_routing(path: Path) -> None:
    """移除三个路由键的本地覆盖，回到内置默认路由。"""
    _write(path, {SEARCH: {"enabled": None, "providers": None}, FETCH: {"providers": None}})
