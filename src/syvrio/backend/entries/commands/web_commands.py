"""Web 命令能力标记和展示目录，与轻量命令解析分开加载。"""

from __future__ import annotations

from dataclasses import dataclass

from .catalog import SLASH_COMMANDS, SLASH_SUBCOMMANDS


@dataclass(frozen=True)
class WebCapability:
    support: str
    intent: str = ""
    confirm: bool = False
    note: str = ""
    shortcut: str = ""


@dataclass(frozen=True)
class WebCommandInfo:
    name: str
    usage: str
    description: str
    support: str
    intent: str
    confirm: bool
    note: str
    shortcut: str
    subcommands: tuple[tuple[str, str], ...]


# support 为 server 时由后端执行，client 表示仅由浏览器处理，
# unsupported 必须向用户说明原因。
# 需要确认的操作先由浏览器询问用户，后端在产生任何副作用前再次独立核验确认标记。

SERVER = "server"
CLIENT = "client"
UNSUPPORTED = "unsupported"


WEB_CAPABILITIES: dict[str, WebCapability] = {
    "new": WebCapability(SERVER, "new_session", shortcut="Alt+N"),
    "sessions": WebCapability(CLIENT, "open_sessions", shortcut="Ctrl+B / Alt+B"),
    "compact": WebCapability(SERVER, "compact"),
    "undo": WebCapability(
        SERVER,
        "undo",
        confirm=True,
        note="Stops generation and restores the last turn for editing.",
    ),
    "summary": WebCapability(SERVER, "summary"),
    "status": WebCapability(SERVER, "status"),
    "backup": WebCapability(
        SERVER,
        "backup_status",
        note="Status by default; /backup run creates a compressed snapshot after confirmation.",
    ),
    "model": WebCapability(SERVER, "model", shortcut="Alt+M"),
    "think": WebCapability(SERVER, "think"),
    "context": WebCapability(SERVER, "context"),
    "setup": WebCapability(
        CLIENT,
        "open_settings",
        note="Opens the Web settings panel for providers, keys and endpoints.",
    ),
    "rename": WebCapability(SERVER, "rename"),
    "update": WebCapability(CLIENT, "open_update"),
    "import": WebCapability(CLIENT, "pick_attachments", note="Choose files on this device."),
    "pending": WebCapability(
        SERVER, "pending", note="List, approve or reject: /pending approve|reject|edit <id>."
    ),
    "inferences": WebCapability(
        SERVER,
        "inferences",
        note="List, confirm or reject: /inferences confirm|reject|correct <id>.",
    ),
    "profile": WebCapability(
        SERVER,
        "profile",
        note="View the latest generated profile. Use /dream to request regeneration.",
    ),
    "dream": WebCapability(SERVER, "dream", note="Run Dream or check its status."),
    "topics": WebCapability(SERVER, "topics"),
    "help": WebCapability(SERVER, "help", shortcut="Ctrl+Shift+P / Alt+P"),
    "exit": WebCapability(
        CLIENT, "leave", note="Returns to the Web entry view; never stops the background server."
    ),
    "quit": WebCapability(
        CLIENT, "leave", note="Returns to the Web entry view; never stops the background server."
    ),
}


def web_command_catalog() -> tuple[WebCommandInfo, ...]:
    """补全、命令面板与 /help 共用的命令目录。"""
    rows: list[WebCommandInfo] = []
    for name, usage, description in SLASH_COMMANDS:
        capability = WEB_CAPABILITIES[name]
        rows.append(
            WebCommandInfo(
                name=name,
                usage=usage,
                description=description,
                support=capability.support,
                intent=capability.intent,
                confirm=capability.confirm,
                note=capability.note,
                shortcut=capability.shortcut,
                subcommands=SLASH_SUBCOMMANDS.get(name, ()),
            )
        )
    return tuple(rows)
