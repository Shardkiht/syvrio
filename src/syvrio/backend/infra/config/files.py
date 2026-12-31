"""配置目录的内置默认设置、静态局部覆盖与可恢复写入。"""

from __future__ import annotations

import json
import re
import tomllib
from copy import deepcopy
from importlib.resources import files
from pathlib import Path

from syvrio.backend.infra.base.errors import SyvrioError

from ..persistence.files import atomic_write
from ..persistence.locking import shared_lock

ENTRY_FILENAME = "service.toml"
NAMES = ("memory.toml", "search.toml", ENTRY_FILENAME)
MEMORY_SECTIONS = {
    "recall": (
        "auto_recall",
        "recall_rewrite",
        "recall_context_turns",
        "cue_limit",
        "rewrite_timeout",
    ),
    "background": (),
    "distillation": ("extract_on_exit", "recall_limit"),
    "maintenance": (),
    "dream": ("auto_reflect", "dream_auto_interval_hours", "default_budget"),
}

# 频繁变更或由界面维护的动态设置，存放在 Vault 主库 settings 表中，不落盘到 TOML。
DYNAMIC_DEFAULTS: dict[str, dict] = {
    "llm": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key_env": "DEEPSEEK_API_KEY",
        "reasoning_effort": "",
        "spark_thinking": "",
        "provider_urls": {},
        "recent_models": [],
        "num_retries": 2,
        "timeout": 120.0,
    },
    "chat": {
        "context_window": 200000,
        "reserve_output_tokens": 4096,
        "compact_threshold": 0.8,
        "max_tool_steps": 8,
        "tool_timeout": 60.0,
    },
    "search_routing": {
        "enabled": True,
        "providers": ["open_websearch"],
        "fetch_providers": ["open_websearch"],
    },
    "web_share": {
        "domain": "",
        "github_user_id": "",
        "auto_route": False,
        "preferred_route": "",
    },
}
DYNAMIC_KEYS = frozenset(DYNAMIC_DEFAULTS)
DB_ONLY_TOML_KEYS = frozenset((*DYNAMIC_KEYS, "fetch"))


class ConfigError(SyvrioError, ValueError):
    """配置文件无法读取或未通过校验。"""


class ConfigWriteError(ConfigError):
    """主库设置或配置文件写入失败。"""


def resolve_entry(path: Path | str) -> Path:
    """将已存在目录（或以路径分隔符结尾的字符串路径）解析为入口 TOML；其余路径按文件处理。"""
    raw = str(path)
    if not raw.strip():
        raise ConfigError("配置路径不能为空。")
    expanded = Path(path).expanduser()
    if expanded.is_dir() or raw.endswith(("/", "\\")):
        return expanded / ENTRY_FILENAME
    return expanded


def read_toml(path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: 配置文件 TOML 语法错误：{exc}") from exc
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"无法读取配置文件 {path}: {exc}") from exc


def static_defaults() -> dict:
    directory = files("syvrio.backend.infra.config").joinpath("defaults")
    result = {}
    for name in NAMES:
        try:
            result.update(read_toml(directory.joinpath(name)))
        except ConfigError as exc:
            raise ConfigError(f"内置默认配置 {name} 缺失或损坏，请修复安装。{exc}") from exc
    return result


def package_defaults() -> dict:
    result = static_defaults()
    result.update(deepcopy(DYNAMIC_DEFAULTS))
    return result


def merge(base: dict, overlay: dict) -> dict:
    merged = deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merged[key] = merge(base[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def file_for(key: str) -> str:
    if key == "search":
        return "search.toml"
    if key == "retrieval" or key in MEMORY_SECTIONS:
        return "memory.toml"
    return ENTRY_FILENAME


def toml_literal(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False).replace("\x7f", "\\u007f")


def _key(name: str) -> str:
    return name if re.fullmatch("[A-Za-z0-9_-]+", name) else toml_literal(name)


def encode(data: dict) -> bytes:
    lines = []

    def table(keys, values):
        if keys:
            lines.append("[" + ".".join(keys) + "]")
        for name, value in values.items():
            if not isinstance(value, dict):
                lines.append(f"{_key(name)} = {toml_literal(value)}")
        for name, value in values.items():
            if isinstance(value, dict):
                lines.append("")
                table([*keys, _key(name)], value)

    table([], data)
    return ("\n".join(lines).strip() + "\n").encode("utf-8")


class ConfigFiles:
    def __init__(self, entry: Path):
        resolved = resolve_entry(entry)
        if resolved.name in (*NAMES[:-1], "update.toml"):
            raise ConfigError(f"{resolved} 是分组配置，请指定同目录的入口 {ENTRY_FILENAME}。")
        self.entry = resolved
        self.paths = {name: resolved.with_name(name) for name in NAMES}
        self.paths[ENTRY_FILENAME] = resolved
        self.lock = shared_lock(resolved.with_name(".syvrio-config.lock"))
        self.journal = resolved.with_name(".syvrio-config-transaction.json")

    def read(self) -> dict:
        self.recover()
        data = {}
        for name, path in self.paths.items():
            if path.exists():
                overrides = read_toml(path)
                for key in overrides:
                    if key in DB_ONLY_TOML_KEYS:
                        raise ConfigError(
                            f"{path}: {key} 属于动态设置，存放在主库 settings 表中，不再从 TOML 读取。"
                        )
                    if file_for(key) != name:
                        raise ConfigError(f"{path}: {key} 应位于 {file_for(key)}")
                data.update(overrides)
        return data

    def connection_locations(self, *, required: bool) -> tuple[str, str]:
        """只取连接需要的两个位置；未完成的事务按提交意图读取，留给后端恢复。"""
        root = self.paths[ENTRY_FILENAME]
        with self.lock:
            staged = self._pending_files().get(ENTRY_FILENAME) if self.journal.exists() else None
            if staged is not None:
                data = tomllib.loads(staged)
            elif root.exists():
                data = read_toml(root)
            elif required:
                raise ConfigError(f"指定的入口配置文件不存在：{root}")
            else:
                data = {}
        vault, runtime = data.get("vault", ""), data.get("runtime", "")
        if not isinstance(vault, str) or not isinstance(runtime, str):
            raise ConfigError("配置中的 vault 和 runtime 必须是路径字符串。")
        return vault, runtime

    def _pending_files(self) -> dict[str, str]:
        record = json.loads(self.journal.read_bytes())
        if record["entry"] != self.paths[ENTRY_FILENAME].name:
            raise ConfigError(f"请先打开同一目录中的配置 {record['entry']} 以完成保存。")
        return record["files"]

    def recover(self) -> None:
        if self.journal.exists():
            for name, content in self._pending_files().items():
                atomic_write(self.paths[name], content.encode("utf-8"))
            self.journal.unlink()

    def initialize_vault(self, vault: Path) -> None:
        """在首次初始化时固定部署目录，保留已有设置和配置文件原文。"""
        with self.lock:
            data = self.read()
            if stored := data.get("vault"):
                if Path(stored).expanduser().resolve() != vault.expanduser().resolve():
                    raise ConfigError("部署目录已变更，请重新打开配置。")
                return
            data["vault"] = vault.resolve().as_posix()
            self.write(data, initialize=not self.paths[ENTRY_FILENAME].exists())

    def write(self, data: dict, *, initialize: bool = False) -> None:
        updates = {}
        for name, path in self.paths.items():
            group = {
                k: v for k, v in data.items() if k not in DB_ONLY_TOML_KEYS and file_for(k) == name
            }
            if path.exists() and read_toml(path) == group:
                continue
            if not path.exists() and not group and not initialize and name != ENTRY_FILENAME:
                continue
            if group:
                updates[name] = encode(group).decode("utf-8")
            else:
                updates[name] = f"# {name} 的本地覆盖。未设置的字段使用内置默认值。\n"
        if updates:
            record = {"entry": self.paths[ENTRY_FILENAME].name, "files": updates}
            atomic_write(self.journal, json.dumps(record, ensure_ascii=False).encode("utf-8"))
            self.recover()
