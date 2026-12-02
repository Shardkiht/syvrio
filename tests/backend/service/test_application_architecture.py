"""依赖边界：接口只在 interfaces，数据类只在 domain.model（及显式例外），核心层不反向依赖业务。"""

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
# 纯数据类的唯一归宿：领域模型、模块内模型、配置、HTTP 请求/响应 DTO、更新子系统契约。
DATA_HOME_DIRS = ("backend/domain/model", "backend/infra/config")
DATA_HOME_FILES = (
    "backend/api/http/models.py",
    "backend/modules/memory/models.py",
    "backend/modules/memory/api.py",
    "backend/updates/contracts.py",
)
# 运行态对象：虽以 @dataclass 声明，但持有连接、缓存、索引、路径或配置默认值，随其所属层存放。
RUNTIME_DATA_CLASSES = {
    ("backend/bootstrap/setup.py", "SetupSession"),
    ("backend/infra/persistence/attachment_policy.py", "AttachmentPolicy"),
    ("backend/infra/persistence/attachments.py", "Attachment"),
    ("backend/infra/persistence/attachments.py", "AttachmentBatch"),
    ("backend/infra/persistence/database.py", "Unit"),
    ("backend/infra/persistence/separate_database.py", "SeparateDatabase"),
    ("backend/infra/persistence/work.py", "VaultWork"),
    ("backend/infra/retrieval/vector.py", "_VectorIndex"),
    ("backend/service/agent/memory_tools.py", "Recall"),
    ("backend/service/agent/runtime.py", "TurnSettings"),
    ("backend/modules/memory/background/model.py", "RequestBudget"),
    ("backend/modules/memory/service/core.py", "MemorizeResult"),
    ("backend/modules/memory/repo/snapshot.py", "_Lookup"),
    ("backend/modules/memory/repo/snapshot.py", "_Records"),
    ("backend/modules/memory/repo/snapshot.py", "MemorySnapshot"),
    ("backend/modules/memory/repo/source_links.py", "SourceLinks"),
    ("backend/service/turns.py", "ConversationTurn"),
}
# 依赖图的底：无状态工具（错误基类与文案、UTC 时间、token 估算），不依赖 backend 内任何其他模块。
SHARED = "syvrio.backend.shared"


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


def _typed_imports(path: Path, root: Path = ROOT) -> tuple[set[str], set[str]]:
    """返回（运行时导入, 仅类型检查导入）。"""
    module, is_package = _module_name(path, root)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    runtime: set[str] = set()
    typing: set[str] = set()

    def collect(node: ast.Import | ast.ImportFrom, target: set[str]) -> None:
        if isinstance(node, ast.Import):
            target.update(alias.name for alias in node.names)
            return
        resolved = _resolve_from(node, module, is_package)
        if resolved:
            target.add(resolved)
            target.update(f"{resolved}.{alias.name}" for alias in node.names)

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            collect(node, runtime)
        elif (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            for sub in node.body:
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    collect(sub, typing)
    return runtime, typing


def _runtime_violations(paths, forbidden: tuple[str, ...], root: Path = ROOT) -> list[str]:
    """只看运行时导入：TYPE_CHECKING 块里的类型引用不算依赖。"""
    found = []
    for path in paths:
        runtime, _ = _typed_imports(path, root)
        for name in runtime:
            if _matches(name, forbidden):
                found.append(f"{path.relative_to(root)}: {name}")
    return found


def _matches(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes)


def _violations(paths, forbidden: tuple[str, ...], root: Path = ROOT) -> list[str]:
    found = []
    for path in paths:
        for name in _imports(path, root):
            if _matches(name, forbidden):
                found.append(f"{path.relative_to(root)}: {name}")
    return found


def _base_names(node: ast.ClassDef) -> list[str]:
    return [
        base.id
        if isinstance(base, ast.Name)
        else base.attr
        if isinstance(base, ast.Attribute)
        else ""
        for base in node.bases
    ]


def _decorated_dataclass(node: ast.ClassDef) -> bool:
    for decorator in node.decorator_list:
        fn = decorator.func if isinstance(decorator, ast.Call) else decorator
        if (isinstance(fn, ast.Name) and fn.id == "dataclass") or (
            isinstance(fn, ast.Attribute) and fn.attr == "dataclass"
        ):
            return True
    return False


def _data_classes(tree: ast.Module) -> set[str]:
    """模块内的数据类闭包：装饰 dataclass、继承 pydantic，或父类本身是数据类。"""
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    data: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, node in classes.items():
            if name in data:
                continue
            bases = _base_names(node)
            if _decorated_dataclass(node) or "BaseModel" in bases or "BaseSettings" in bases:
                data.add(name)
                changed = True
            elif any(base in data for base in bases):
                data.add(name)
                changed = True
    return data


def _in_data_home(rel: str) -> bool:
    return rel.startswith(DATA_HOME_DIRS) or rel in DATA_HOME_FILES


def test_conversation_settings_and_model_loop_do_not_import_sqlite():
    paths = [
        p
        for name in (
            "backend/service",
            "backend/modules",
            "backend/domain/model",
            "backend/interfaces",
            "backend/shared",
        )
        for p in (ROOT / name).rglob("*.py")
        # 记忆仓储 repo 是 SQL 归属层，background 声明事务边界，均豁免。
        if not p.is_relative_to(ROOT / "backend/modules/memory/repo")
        and not p.is_relative_to(ROOT / "backend/modules/memory/background")
    ]
    paths.extend(
        p
        for name in ("backend/api/http", "backend/api/local", "backend/api/mcp")
        for p in (ROOT / name).rglob("*.py")
    )
    assert not _runtime_violations(paths, ("sqlite3", "syvrio.backend.infra.persistence.database"))
    assert not _violations(
        [
            ROOT / "backend/infra/config/settings.py",
            ROOT / "backend/service/agent/network_tools.py",
        ],
        ("syvrio.backend.modules.memory",),
    )


def test_service_orchestration_never_touches_sqlite():
    """业务编排与落盘彻底解耦：service 不得 import sqlite3，也不直接拿数据库连接。

    SQL 只准写在 infra.persistence 的存储模块里；service 构造/委托存储对象
    （service → infra 的批准依赖）不算碰 SQL。唯一例外是 service/memory/background
    装配点——后台任务用 transaction() 声明跨多个存储操作的工作单元边界
    （编排声明事务、存储执行 SQL），也不碰 sqlite3。
    """
    service_paths = [
        path
        for package in ("backend/service", "backend/modules")
        for path in (ROOT / package).rglob("*.py")
    ]
    sql_free = [
        p for p in service_paths if not p.is_relative_to(ROOT / "backend/modules/memory/repo")
    ]
    assert not (found := _violations(sql_free, ("sqlite3",))), found
    # repo 是 SQL 归属层，background 声明事务边界，两者都可拿 database 的运行时工具。
    db_free = [
        p
        for p in service_paths
        if not p.is_relative_to(ROOT / "backend/modules/memory/repo")
        and not p.is_relative_to(ROOT / "backend/modules/memory/background")
    ]
    assert not (
        found := _runtime_violations(db_free, ("syvrio.backend.infra.persistence.database",))
    ), found


def test_application_does_not_import_frontends():
    paths = [
        path
        for name in (
            "backend/service",
            "backend/utils",
            "backend/interfaces",
            "backend/domain/model",
            "backend/shared",
        )
        for path in (ROOT / name).rglob("*.py")
    ]
    violations = _violations(paths, FORBIDDEN_APP + BACKEND_HOST)
    assert not violations, violations


def test_resident_backend_does_not_import_frontends():
    violations = _violations((ROOT / "backend").rglob("*.py"), ("syvrio.clients",))
    assert not violations, violations


def test_shared_is_a_leaf():
    """shared 是依赖图的底：不得引用 backend 内任何其他模块，也不碰数据库。"""
    paths = (ROOT / "backend/shared").rglob("*.py")
    assert not (found := _violations(paths, ("syvrio.backend", "sqlite3"))), found


def test_protocols_live_only_in_interfaces():
    """接口（Protocol）单独一层：service 依赖它、infra 实现它，定义只准出现在 interfaces/。"""
    found = []
    for path in sorted((ROOT / "backend").rglob("*.py")):
        if path.is_relative_to(ROOT / "backend/interfaces"):
            continue
        if path.name == "protocols.py" and path.is_relative_to(ROOT / "backend/modules"):
            continue  # 模块内 repo 的协议与实现同住，也是合法归宿。
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and "Protocol" in _base_names(node):
                found.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno} {node.name}")
    assert not found, found


def test_data_classes_live_in_model_modules():
    """纯数据类只准定义在 domain/model 及显式放行处；运行态对象按（模块, 类名）逐一登记。"""
    found = []
    for path in sorted((ROOT / "backend").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if _in_data_home(rel):
            continue
        for name in sorted(_data_classes(ast.parse(path.read_text(encoding="utf-8")))):
            if (rel, name) not in RUNTIME_DATA_CLASSES:
                found.append(f"{rel}: {name}")
    assert not found, found


def test_domain_model_is_a_leaf():
    """domain/model 不依赖任何逻辑模块：只准引用自身与三个无状态工具；接口引用仅限类型检查。"""
    found = []
    for path in sorted((ROOT / "backend/domain/model").rglob("*.py")):
        runtime, typing = _typed_imports(path)
        rel = path.relative_to(ROOT).as_posix()
        found.extend(
            f"{rel}: {name}"
            for name in runtime
            if _foreign(
                name, ("syvrio.backend.domain.model", "syvrio.backend.modules.memory", SHARED)
            )
        )
        found.extend(
            f"{rel}: {name}"
            for name in typing
            if _foreign(name, ("syvrio.backend.domain.model", "syvrio.backend.interfaces"))
        )
    assert not found, found


def _foreign(name: str, allowed: tuple[str, ...]) -> bool:
    return name.startswith("syvrio.") and not _matches(name, allowed)


def test_interfaces_depend_only_on_model():
    """interfaces 只依赖 domain.model；对 service 的引用仅限类型检查块。"""
    found = []
    for path in sorted((ROOT / "backend/interfaces").rglob("*.py")):
        runtime, typing = _typed_imports(path)
        rel = path.relative_to(ROOT).as_posix()
        found.extend(
            f"{rel}: {name}" for name in runtime if _foreign(name, ("syvrio.backend.domain.model",))
        )
        found.extend(
            f"{rel}: {name}"
            for name in typing
            if _foreign(name, ("syvrio.backend.domain.model", "syvrio.backend.service"))
        )
    assert not found, found


def test_infra_domain_and_shared_do_not_import_service_or_api():
    """依赖单向：infra、domain、shared 不得反向引用业务编排、入口层、装配根与客户端。"""
    forbidden = (
        "syvrio.backend.service",
        *BACKEND_HOST,
        "syvrio.backend.utils",
        "syvrio.clients",
    )
    paths = [
        path
        for package in ("backend/infra", "backend/domain", "backend/shared")
        for path in (ROOT / package).rglob("*.py")
    ]
    assert not (found := _violations(paths, forbidden)), found


def test_frontends_request_business_data_through_backend():
    forbidden = tuple(
        "syvrio." + module
        for module in (
            "backend.service",
            # backend.domain.model（数据面，原 contracts 角色）允许：纯数据类。
            "backend.interfaces",
            "backend.infra.config",
            "backend.infra.llm",
            "backend.infra.retrieval",
            "backend.infra.search",
            "backend.infra.persistence",
            "backend.infra.vault",
            "backend.infra.security",
            "backend.api.http.channel",
            "backend.api.http.routes",
            "backend.api.local.operations",
            "backend.bootstrap.channel",
            "backend.updates.installer",
            "backend.modules.memory.service",
            "backend.modules.memory.repo",
            "backend.modules.memory.background",
            "backend.modules.memory.api",
        )
    )
    assert not (found := _violations((ROOT / "clients").rglob("*.py"), forbidden)), found


def test_local_api_does_not_orchestrate_business_modules():
    """api.local 只做协议适配与契约转换：编排一律走 service（见 service/resident）。"""
    allowed = (
        "syvrio.backend.domain.model",
        "syvrio.backend.modules.memory",
        "syvrio.backend.service",
        "syvrio.backend.api.local",
        "syvrio.backend.bootstrap.endpoint",  # 本地客户端的端点发现
        "syvrio.backend.shared.errors",  # 客户端错误码映射
        "syvrio.backend.infra.persistence.documents",  # 上传大小上限常量
    )
    violations = []
    for path in (ROOT / "backend/api/local").rglob("*.py"):
        if path.name == "contracts.py":  # 契约转换允许引用数据定义
            continue
        violations.extend(
            f"{path.relative_to(ROOT)}: {name}"
            for name in _imports(path)
            if _foreign(name, allowed)
        )
    assert not violations, violations


def test_service_uses_the_session_contract_not_the_concrete_store():
    """service 只通过 interfaces.session 契约使用会话存储；构造具体类仅限后台装配点。"""
    allowed = {"backend/modules/memory/background/__init__.py"}
    found = []
    for package in ("backend/service", "backend/modules"):
        for path in sorted((ROOT / package).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
        if rel in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                found.extend(f"{rel}:{node.lineno}" for a in node.names if a.name == "SessionStore")
    assert not found, found


def test_modules_export_through_the_facade():
    """模块之间只经门面交互：跨模块深层导入仅限 entry 层挂载模块 api。"""
    found = []
    for path in sorted((ROOT / "backend").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        module, is_package = _module_name(path, ROOT)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            resolved = _resolve_from(node, module, is_package)
            if not resolved.startswith("syvrio.backend.modules."):
                continue
            parts = resolved.split(".")
            if len(parts) <= 4:
                continue
            owner = parts[3]
            if rel.startswith(f"backend/modules/{owner}/"):
                continue
            if parts[4] == "api" and rel.startswith("backend/api/"):
                continue
            found.append(f"{rel}:{node.lineno} {resolved}")
    assert not found, found


def test_session_store_implements_the_gateway_contract():
    """具体存储与契约同步演进：契约新增方法而实现未跟上时立即暴露。"""
    from syvrio.backend.infra.persistence import SessionStore
    from syvrio.backend.interfaces.session import SessionGateway

    missing = [
        name
        for name, member in vars(SessionGateway).items()
        if not name.startswith("_") and callable(member) and not hasattr(SessionStore, name)
    ]
    assert not missing, missing


def test_memory_does_not_manage_vault_git():
    forbidden = (
        "syvrio.backend.infra.vault.git",
        "syvrio.backend.infra.vault.sync",
        "syvrio.backend.infra.system.gitops",
    )
    assert not (found := _violations((ROOT / "backend/modules/memory").rglob("*.py"), forbidden)), (
        found
    )


def test_relative_import_detection_handles_levels(tmp_path):
    root = tmp_path / "src" / "syvrio"
    files = {
        "backend/service/mod.py": "from ...clients.tui.widgets import ChatReply\n",
        "backend/service/sub/mod.py": "from ....clients.tui.widgets import ChatReply\n",
        "backend/service/legal.py": (
            "from ..domain.model.memory import Entry\nimport os\nfrom ..domain.model.app import TurnResult\n"
        ),
        "backend/infra/sub/back.py": "from ...service.conversation import ConversationUseCases\n",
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
        [root / "backend/infra/sub/back.py"], ("syvrio.backend.service",), root
    )
    assert core_violations and "syvrio.backend.service.conversation" in core_violations[0]

    assert _violations([root / "backend/service/legal.py"], FORBIDDEN_APP, root) == []


def test_multilevel_relative_import_resolution(tmp_path):
    root = tmp_path / "src" / "syvrio"
    path = root / "backend" / "service" / "sub" / "mod.py"
    path.parent.mkdir(parents=True)
    path.write_text("from ....clients.tui import widgets\n", encoding="utf-8")

    assert "syvrio.clients.tui.widgets" in _imports(path, root)


def test_typed_imports_split_runtime_and_type_checking(tmp_path):
    root = tmp_path / "src" / "syvrio"
    path = root / "backend" / "domain" / "model" / "x.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from dataclasses import dataclass\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from ...interfaces.retrieval import SearchRecord\n"
        "from ...shared.time import utc_timestamp\n",
        encoding="utf-8",
    )
    runtime, typing = _typed_imports(path, root)
    assert "syvrio.backend.shared.time" in runtime
    assert "syvrio.backend.interfaces.retrieval" in typing
    assert "syvrio.backend.interfaces.retrieval" not in runtime


def test_data_class_detection_follows_inheritance(tmp_path):
    tree = ast.parse(
        "from dataclasses import dataclass\n"
        "from pydantic import BaseModel\n"
        "class Base(BaseModel):\n    pass\n"
        "class Child(Base):\n    pass\n"
        "@dataclass(frozen=True)\nclass Frozen:\n    pass\n"
        "class Logic:\n    pass\n"
    )
    assert _data_classes(tree) == {"Base", "Child", "Frozen"}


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
    if caller == 'syvrio.backend.infra.llm.providers' and name.split('.')[0] == 'rich':
        raise AssertionError('The settings import loaded the wizard console')
    return original_import(name, globals, locals, fromlist, level)

original_import = builtins.__import__
builtins.__import__ = check_import
sys.meta_path.insert(0, BlockInteractiveImports())
import syvrio.backend.infra.config.settings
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
        "syvrio.backend.modules.memory",
        "syvrio.backend.modules.memory.service",
        "syvrio.backend.service.agent.runtime",
        "syvrio.backend.infra.config.settings",
        "syvrio.backend.utils.reflection",
        "syvrio.backend.domain.model.app",
        "syvrio.backend.interfaces",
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
assert SLASH_COMMANDS and SLASH_SUBCOMMANDS and "syvrio.backend.service.agent.runtime" not in sys.modules
from syvrio.backend.service import ApplicationService
assert ApplicationService.__name__ == "ApplicationService"
""",
        ],
        check=True,
        timeout=15,
    )
