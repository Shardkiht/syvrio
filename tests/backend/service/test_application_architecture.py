"""依赖边界：Application 纯 Python，核心层不反向依赖它。"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "src" / "syvrio"
FORBIDDEN_APP = ("textual", "rich", "typer", "fastapi", "starlette", "syvrio.clients")
BACKEND_HOST = (
    "syvrio.backend.api",
    "syvrio.backend.bootstrap",
    "syvrio.backend.jobs",
    "syvrio.backend.updates",
)
CORE = ("backend/domain/agent", "backend/domain/memory", "backend/infrastructure")


def _module_name(path: Path, root: Path) -> tuple[str, bool]:
    parts = list(path.relative_to(root).with_suffix("").parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return ".".join([root.name, *parts]), is_package


def _resolve_from(node: ast.ImportFrom, module: str, is_package: bool) -> str:
    if not node.level:
        return node.module or ""
    package = module.split(".") if is_package else module.split(".")[:-1]
    base = package[: max(0, len(package) - (node.level - 1))]
    parts = [*base, *((node.module or "").split(".") if node.module else [])]
    return ".".join(part for part in parts if part)


def _imports(path: Path, root: Path = ROOT) -> set[str]:
    module, is_package = _module_name(path, root)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_from(node, module, is_package)
            if resolved:
                names.add(resolved)
                # from ..app import chat_widgets 的子模块导入也要被识别。
                names.update(f"{resolved}.{alias.name}" for alias in node.names)
    return names


def _matches(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes)


def _violations(paths, forbidden: tuple[str, ...], root: Path = ROOT) -> list[str]:
    found = []
    for path in paths:
        for name in _imports(path, root):
            if _matches(name, forbidden):
                found.append(f"{path.relative_to(root)}: {name}")
    return found


def test_conversation_settings_and_model_loop_do_not_import_sqlite():
    paths = [
        p
        for name in (
            "backend/service",
            "backend/domain/agent",
            "backend/api/http",
            "backend/api/local",
            "backend/api/mcp",
        )
        for p in (ROOT / name).rglob("*.py")
    ]
    paths.extend(
        ROOT / name
        for name in (
            "backend/domain/memory/service.py",
            "backend/domain/memory/turn_undo.py",
            "backend/domain/memory/background/dream.py",
        )
    )
    assert not _violations(paths, ("sqlite3", "syvrio.backend.infrastructure.persistence.database"))
    assert not _violations(
        [
            ROOT / "backend/infrastructure/config/settings.py",
            ROOT / "backend/domain/agent/network_tools.py",
        ],
        ("syvrio.backend.domain.memory",),
    )


def test_application_does_not_import_frontends():
    paths = [
        path
        for name in ("backend/service", "backend/utils")
        for path in (ROOT / name).rglob("*.py")
    ]
    violations = _violations(paths, FORBIDDEN_APP + BACKEND_HOST)
    assert not violations, violations


def test_resident_backend_does_not_import_frontends():
    violations = _violations((ROOT / "backend").rglob("*.py"), ("syvrio.clients",))
    assert not violations, violations


def test_core_does_not_import_application():
    paths = [path for package in CORE for path in (ROOT / package).rglob("*.py")]
    violations = _violations(paths, ("syvrio.backend.service",))
    assert not violations, violations


def test_frontends_request_business_data_through_backend():
    forbidden = tuple(
        "syvrio." + module
        for module in (
            "backend.domain.agent",
            "backend.domain.memory",
            "backend.service",
            "backend.infrastructure.config",
            "backend.infrastructure.llm",
            "backend.infrastructure.retrieval",
            "backend.infrastructure.search",
            "backend.infrastructure.persistence",
            "backend.infrastructure.vault",
            "backend.infrastructure.security",
            "backend.api.http.channel",
            "backend.api.http.routes",
            "backend.api.local.operations",
            "backend.bootstrap.channel",
            "backend.updates.installer",
        )
    )
    assert not (found := _violations((ROOT / "clients").rglob("*.py"), forbidden)), found


def test_infrastructure_does_not_reach_into_business_or_client_modules():
    forbidden = (
        "syvrio.backend.domain.memory",
        "syvrio.backend.domain.agent",
        "syvrio.backend.service",
        "syvrio.clients",
        *BACKEND_HOST,
    )
    assert not (found := _violations((ROOT / "backend/infrastructure").rglob("*.py"), forbidden)), (
        found
    )


def test_local_api_does_not_orchestrate_business_modules():
    """api.local 只做协议适配与契约转换：编排一律走 service（见 service/resident）。"""
    allowed = (
        "syvrio.backend.contracts",
        "syvrio.backend.service",
        "syvrio.backend.api.local",
        "syvrio.backend.bootstrap.endpoint",  # 本地客户端的端点发现
        "syvrio.backend.infrastructure.errors",  # 客户端错误码映射
        "syvrio.backend.infrastructure.persistence.documents",  # 上传大小上限常量
    )
    violations = []
    for path in (ROOT / "backend/api/local").rglob("*.py"):
        if path.name == "contracts.py":  # 契约转换允许引用数据定义
            continue
        violations.extend(
            f"{path.relative_to(ROOT)}: {name}"
            for name in _imports(path)
            if name.startswith("syvrio.") and not _matches(name, allowed)
        )
    assert not violations, violations


def test_memory_does_not_manage_vault_git():
    forbidden = (
        "syvrio.backend.infrastructure.vault.git",
        "syvrio.backend.infrastructure.vault.sync",
        "syvrio.backend.infrastructure.system.gitops",
    )
    assert not (found := _violations((ROOT / "backend/domain/memory").rglob("*.py"), forbidden)), (
        found
    )


def test_relative_import_detection_handles_levels(tmp_path):
    root = tmp_path / "src" / "syvrio"
    files = {
        "backend/service/mod.py": "from ...clients.tui.widgets import ChatReply\n",
        "backend/service/sub/mod.py": "from ....clients.tui.widgets import ChatReply\n",
        "backend/service/legal.py": (
            "from ..domain.memory.models import Entry\nimport os\nfrom ..contracts import TurnResult\n"
        ),
        "backend/domain/agent/back.py": (
            "from ...service.conversation import ConversationUseCases\n"
        ),
    }
    for relative, source in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    app_paths = [
        root / "backend/service/mod.py",
        root / "backend/service/sub/mod.py",
    ]
    app_violations = [
        item.replace("\\", "/") for item in _violations(app_paths, FORBIDDEN_APP, root)
    ]
    assert any("backend/service/mod.py" in item for item in app_violations)
    assert any("backend/service/sub/mod.py" in item for item in app_violations)
    assert any("syvrio.clients.tui.widgets" in item for item in app_violations)

    core_violations = _violations(
        [root / "backend/domain/agent/back.py"], ("syvrio.backend.service",), root
    )
    assert core_violations and "syvrio.backend.service.conversation" in core_violations[0]

    assert _violations([root / "backend/service/legal.py"], FORBIDDEN_APP, root) == []


def test_multilevel_relative_import_resolution(tmp_path):
    root = tmp_path / "src" / "syvrio"
    path = root / "backend" / "service" / "sub" / "mod.py"
    path.parent.mkdir(parents=True)
    path.write_text("from ....clients.tui import widgets\n", encoding="utf-8")

    assert "syvrio.clients.tui.widgets" in _imports(path, root)


def test_application_settings_does_not_load_the_setup_wizard():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import builtins
import sys

class BlockInteractiveImports:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'questionary', 'prompt_toolkit', 'textual', 'typer'}:
            raise AssertionError(f'Unexpected interactive dependency: {fullname}')

def check_import(name, globals=None, locals=None, fromlist=(), level=0):
    caller = (globals or {}).get('__name__', '')
    if caller == 'syvrio.backend.infrastructure.llm.providers' and name.split('.')[0] == 'rich':
        raise AssertionError('The settings import loaded the wizard console')
    return original_import(name, globals, locals, fromlist, level)

original_import = builtins.__import__
builtins.__import__ = check_import
sys.meta_path.insert(0, BlockInteractiveImports())
import syvrio.backend.infrastructure.config.settings
""",
        ],
        check=True,
        timeout=15,
    )


def test_application_imports_without_textual_or_app():
    import importlib

    for name in (
        "syvrio.backend.service",
        "syvrio.backend.service.conversation",
        "syvrio.backend.service.memory",
        "syvrio.backend.infrastructure.config.settings",
        "syvrio.backend.utils.reflection",
        "syvrio.backend.contracts",
        "syvrio.backend.utils.command_catalog",
        "syvrio.backend.utils.web_commands",
        "syvrio.backend.utils.commands",
        "syvrio.backend.service.composition",
        "syvrio.backend.service.resident",
    ):
        importlib.import_module(name)


def test_client_command_catalog_does_not_initialize_agent_runtime():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from syvrio.backend.api.local.contracts import SLASH_COMMANDS
from syvrio.backend.utils.command_catalog import SLASH_SUBCOMMANDS
assert SLASH_COMMANDS and SLASH_SUBCOMMANDS and "syvrio.backend.domain.agent.runtime" not in sys.modules
from syvrio.backend.service import ApplicationService
assert ApplicationService.__name__ == "ApplicationService"
""",
        ],
        check=True,
        timeout=15,
    )
