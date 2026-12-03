"""依赖边界：协议与所属层同住（protocols.py），数据类只在 domain.model（及显式例外），核心层不反向依赖业务。"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "src" / "syvrio"
FORBIDDEN_APP = ("textual", "rich", "typer", "fastapi", "starlette", "syvrio.clients")
BACKEND_HOST = (
    "syvrio.backend.entries",
    "syvrio.backend.bootstrap",
    "syvrio.backend.modules.jobs",
    "syvrio.backend.modules.updates",
)
# 纯数据类的唯一归宿：领域模型、模块内模型、配置、HTTP 请求/响应 DTO、更新子系统契约。
DATA_HOME_DIRS = ("backend/domain/model", "backend/infra/config")
DATA_HOME_FILES = (
    "backend/modules/memory/models.py",
    "backend/modules/memory/api.py",
    "backend/modules/agent/models.py",
    "backend/modules/agent/api.py",
    "backend/modules/sessions/models.py",
    "backend/modules/sessions/api.py",
    "backend/modules/search/models.py",
    "backend/modules/retrieval/models.py",
    "backend/modules/vault/models.py",
    "backend/modules/updates/contracts.py",
    "backend/modules/updates/api.py",
    "backend/entries/http/models.py",
    "backend/bootstrap/conversation/models.py",
    "backend/shared/web_commands.py",
)
# 运行态对象：虽以 @dataclass 声明，但持有连接、缓存、索引、路径或配置默认值，随其所属层存放。
RUNTIME_DATA_CLASSES = {
    ("backend/bootstrap/lifecycle/setup.py", "SetupSession"),
    ("backend/infra/persistence/attachment_policy.py", "AttachmentPolicy"),
    ("backend/infra/persistence/attachments.py", "Attachment"),
    ("backend/infra/persistence/attachments.py", "AttachmentBatch"),
    ("backend/infra/persistence/database.py", "Unit"),
    ("backend/infra/persistence/separate_database.py", "SeparateDatabase"),
    ("backend/infra/persistence/work.py", "VaultWork"),
    ("backend/infra/system/hosts.py", "HostsResult"),
    ("backend/modules/retrieval/repo/vector.py", "_VectorIndex"),
    ("backend/modules/agent/service/memory_tools.py", "Recall"),
    ("backend/modules/agent/service/runtime.py", "TurnSettings"),
    ("backend/modules/memory/background/model.py", "RequestBudget"),
    ("backend/modules/memory/service/core.py", "MemorizeResult"),
    ("backend/modules/memory/repo/snapshot.py", "_Lookup"),
    ("backend/modules/memory/repo/snapshot.py", "_Records"),
    ("backend/modules/memory/repo/snapshot.py", "MemorySnapshot"),
    ("backend/modules/memory/repo/source_links.py", "SourceLinks"),
    ("backend/bootstrap/conversation/turns.py", "ConversationTurn"),
}
# 依赖图的底：无状态工具（错误基类与文案、UTC 时间、token 估算），不依赖 backend 内任何其他模块。
SHARED = "syvrio.backend.shared"
# 整图已知环检测放行清单，当前为空：出现新环一律视为违规。
ALLOWED_CYCLES: frozenset[tuple[str, ...]] = frozenset()


def _is_storage(path: Path) -> bool:
    """SQL/存储域：sqlite3 与 database 运行时工具的归属层（各模块 repo、
    搜索缓存、vault 存储域、后台事务装配点）。"""
    for prefix in (
        "memory/repo",
        "memory/background",
        "retrieval/repo",
        "sessions/repo",
        "search/repo",
        "vault/export.py",
        "vault/sync.py",
    ):
        if path.is_relative_to(ROOT / "backend/modules" / prefix):
            return True
    return False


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
    """返回（运行时导入, 仅类型检查导入），函数内延迟导入也计入运行时。"""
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

    typing_nodes: set[ast.AST] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            for statement in node.body:
                for sub in ast.walk(statement):
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        typing_nodes.add(sub)
                        collect(sub, typing)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node not in typing_nodes:
            collect(node, runtime)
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


def _import_group(name: str) -> str | None:
    """把导入名按最长前缀映射到架构组；返回 None 表示不参与组图。

    跳过：backend 之外的导入（syvrio.clients、标准库等）、裸包 syvrio.backend
    本身，以及映射之外的残留名（如 backend/__main__ 这类不入组的入口文件）。
    """
    if name == "syvrio.backend":
        return None
    if not name.startswith("syvrio.backend"):
        return None
    if name == "syvrio.backend.modules" or name.startswith("syvrio.backend.modules."):
        parts = name.split(".")
        return "modules." + parts[3] if len(parts) > 3 else "modules"
    for prefix, group in (
        ("syvrio.backend.domain.model", "domain.model"),
        ("syvrio.backend.domain", "domain"),
        ("syvrio.backend.infra.config", "infra.config"),
        ("syvrio.backend.infra.llm", "infra.llm"),
        ("syvrio.backend.infra", "infra"),
        ("syvrio.backend.bootstrap", "bootstrap"),
        ("syvrio.backend.entries", "entries"),
        ("syvrio.backend.main", "main"),
        ("syvrio.backend.shared", "shared"),
    ):
        if name == prefix or name.startswith(prefix + "."):
            return group
    return None


def _collect_cycles(graph: dict[str, set[str]]) -> set[tuple[str, ...]]:
    """枚举组图里的全部简单环，规范化为从最小组名开始的元组以便去重。"""
    found: set[tuple[str, ...]] = set()

    def normalize(cycle: tuple[str, ...]) -> tuple[str, ...]:
        i = cycle.index(min(cycle))
        return cycle[i:] + cycle[:i]

    for start in graph:
        stack = [(start, (start,), frozenset({start}))]
        while stack:
            node, path, seen = stack.pop()
            for nxt in sorted(graph.get(node, ())):
                if nxt == start:
                    if len(path) > 1:
                        found.add(normalize(path))
                elif nxt not in seen:
                    stack.append((nxt, (*path, nxt), seen | {nxt}))
    return found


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
    connection_homes = {
        "backend/bootstrap/conversation/channel.py",  # keep_wal_open：连接保活归属装配通道
        "backend/bootstrap/lifecycle/maintenance.py",  # database_path：维护任务探测库文件
    }
    paths = [
        p
        for name in (
            "backend/bootstrap",
            "backend/modules",
            "backend/domain/model",
            "backend/shared",
        )
        for p in (ROOT / name).rglob("*.py")
        # 各模块的 repo 与存储域是 SQL/事务归属层，均豁免。
        if not _is_storage(p)
        and p.relative_to(ROOT).as_posix().replace("\\", "/") not in connection_homes
    ]
    paths.extend(
        p
        for name in ("backend/entries/http", "backend/entries/local", "backend/entries/mcp")
        for p in (ROOT / name).rglob("*.py")
    )
    assert not _runtime_violations(paths, ("sqlite3", "syvrio.backend.infra.persistence.database"))
    assert not _violations(
        [ROOT / "backend/infra/llm/settings.py"],
        ("syvrio.backend.modules.memory",),
    )


def test_service_orchestration_never_touches_sqlite():
    """业务编排与落盘彻底解耦：编排层不得 import sqlite3，也不直接拿数据库连接。

    SQL 只准写在 infra.persistence 与各模块 repo 的存储模块里；编排构造/委托存储
    对象（编排 → infra 的批准依赖）不算碰 SQL。例外：后台事务装配点与连接管理
    文件（connection_homes）用 transaction()/keep_wal_open 声明工作单元边界。
    """
    connection_homes = {
        "backend/bootstrap/conversation/channel.py",
        "backend/bootstrap/lifecycle/maintenance.py",
    }
    service_paths = [
        path
        for package in ("backend/bootstrap", "backend/modules")
        for path in (ROOT / package).rglob("*.py")
        if not _is_storage(path)
        and path.relative_to(ROOT).as_posix().replace("\\", "/") not in connection_homes
    ]
    assert not (found := _violations(service_paths, ("sqlite3",))), found
    assert not (
        found := _runtime_violations(service_paths, ("syvrio.backend.infra.persistence.database",))
    ), found


def test_application_does_not_import_frontends():
    paths = [
        path
        for name in (
            "backend/bootstrap",
            "backend/modules",
            "backend/domain/model",
            "backend/shared",
        )
        for path in (ROOT / name).rglob("*.py")
        if path.name != "api.py"  # HTTP 端点层合法使用 fastapi/starlette。
    ]
    violations = _violations(paths, FORBIDDEN_APP)
    assert not violations, violations


def test_resident_backend_does_not_import_frontends():
    violations = _violations((ROOT / "backend").rglob("*.py"), ("syvrio.clients",))
    assert not violations, violations


def test_backend_import_graph_is_acyclic():
    """组级导入图不得成环：唯一放行口是 ALLOWED_CYCLES，出现新环一律视为违规。"""
    graph: dict[str, set[str]] = {}
    for path in (ROOT / "backend").rglob("*.py"):
        source = _import_group(_module_name(path, ROOT)[0])
        if source is None:
            continue
        runtime, _ = _typed_imports(path)
        for name in runtime:
            target = _import_group(name)
            if target is None or target == source:
                continue  # 组内互引与不参与组图的导入不成边。
            graph.setdefault(source, set()).add(target)
    offenders = [cycle for cycle in _collect_cycles(graph) if cycle not in ALLOWED_CYCLES]
    assert not offenders, [" -> ".join(cycle) for cycle in offenders]


def test_shared_is_a_leaf():
    """shared 是依赖图的底：不得引用 backend 内任何其他模块，也不碰数据库。"""
    paths = (ROOT / "backend/shared").rglob("*.py")
    found = [
        item
        for item in _violations(paths, ("syvrio.backend", "sqlite3"))
        if "domain.model" not in item  # 纯数据契约是比 shared 更底的层，允许引用。
        and not item.split(": ", 1)[-1].startswith(
            "syvrio.backend.shared."
        )  # 包内互引不是跨层依赖。
    ]
    assert not found, found


def test_protocols_live_only_in_interfaces():
    """接口（Protocol）单独一层：service 依赖它、infra 实现它，定义只准出现在 interfaces/。"""
    found = []
    for path in sorted((ROOT / "backend").rglob("*.py")):
        if path.name == "protocols.py" and (
            path.is_relative_to(ROOT / "backend/modules")
            or path.is_relative_to(ROOT / "backend/infra")
        ):
            continue  # 协议与实现/消费者同住，也是合法归宿。
        if path.name == "owner.py" and path.is_relative_to(ROOT / "backend/bootstrap"):
            continue  # 组装层的所有者协议。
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
                name,
                (
                    "syvrio.backend.domain.model",
                    SHARED,
                ),
            )
        )
        found.extend(
            f"{rel}: {name}" for name in typing if _foreign(name, ("syvrio.backend.domain.model",))
        )
    assert not found, found


def _foreign(name: str, allowed: tuple[str, ...]) -> bool:
    return name.startswith("syvrio.") and not _matches(name, allowed)


def test_interfaces_depend_only_on_model():
    """interfaces 只依赖 domain.model；对 service 的引用仅限类型检查块。"""
    found = []
    for path in sorted((ROOT / "backend/bootstrap/assembly").glob("owner.py")) + sorted(
        (ROOT / "backend/infra/llm").glob("protocols.py")
    ):
        runtime, typing = _typed_imports(path)
        rel = path.relative_to(ROOT).as_posix()
        found.extend(
            f"{rel}: {name}" for name in runtime if _foreign(name, ("syvrio.backend.domain.model",))
        )
        found.extend(
            f"{rel}: {name}"
            for name in typing
            if _foreign(name, ("syvrio.backend.domain.model", "syvrio.backend.bootstrap"))
        )
    assert not found, found


def test_infra_domain_and_shared_do_not_import_service_or_api():
    """依赖单向：infra、domain、shared 不得反向引用业务编排、入口层、装配根与客户端。"""
    forbidden = (
        "syvrio.backend.bootstrap",
        *BACKEND_HOST,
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
            "backend.bootstrap.conversation.channel",
            "backend.bootstrap.conversation.channels",
            "backend.bootstrap.assembly.composition",
            "backend.bootstrap.conversation.conversation",
            "backend.bootstrap.commands.commands",
            "backend.bootstrap.assembly.owner",
            "backend.bootstrap.commands.reflection",
            "backend.bootstrap.assembly.resident",
            "backend.bootstrap.conversation.scheduling",
            "backend.bootstrap.conversation.turns",
            # backend.domain.model（数据面，原 contracts 角色）允许：纯数据类。
            "backend.infra.config",
            "backend.infra.llm",
            "backend.infra.persistence",
            "backend.infra.security",
            "backend.entries.http.channel",
            "backend.entries.http.routes",
            "backend.entries.local.operations",
            "backend.modules.memory.service",
            "backend.modules.memory.repo",
            "backend.modules.memory.background",
            "backend.modules.memory.api",
            "backend.modules.memory.models",
            "backend.modules.agent.models",
            "backend.modules.agent.service",
            "backend.modules.agent.api",
            "backend.modules.sessions.models",
            "backend.modules.sessions.repo",
            "backend.modules.sessions.api",
            "backend.modules.search.models",
            "backend.modules.search.protocols",
            "backend.modules.search.repo",
            "backend.modules.search.service",
            "backend.modules.retrieval.models",
            "backend.modules.retrieval.protocols",
            "backend.modules.retrieval.repo",
            "backend.modules.vault.models",
            "backend.modules.vault.files",
            "backend.modules.vault.git",
            "backend.modules.vault.sync",
            "backend.modules.vault.export",
            "backend.modules.vault.commit_summary",
            "backend.modules.updates.activity",
            "backend.modules.updates.contracts",
            "backend.modules.updates.installer",
            "backend.modules.updates.service",
            "backend.modules.updates.worker",
            "backend.modules.updates.api",
            "backend.modules.jobs",
        )
    )
    assert not (found := _violations((ROOT / "clients").rglob("*.py"), forbidden)), found


def test_local_api_does_not_orchestrate_business_modules():
    """api.local 只做协议适配与契约转换：编排一律走 service（见 service/resident）。"""
    allowed = (
        "syvrio.backend.domain.model",
        "syvrio.backend.modules.memory",
        "syvrio.backend.modules.agent",
        "syvrio.backend.modules.sessions",
        "syvrio.backend.modules.search",
        "syvrio.backend.modules.retrieval",
        "syvrio.backend.modules.vault",
        "syvrio.backend.modules.updates",
        "syvrio.backend.modules.jobs",
        "syvrio.backend.bootstrap",
        "syvrio.backend.entries.local",
        "syvrio.backend.bootstrap.lifecycle.endpoint",  # 本地客户端的端点发现
        "syvrio.backend.shared.errors",  # 客户端错误码映射
        "syvrio.backend.infra.persistence.documents",  # 上传大小上限常量
    )
    violations = []
    for path in (ROOT / "backend/entries/local").rglob("*.py"):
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
    allowed = {
        "backend/bootstrap/conversation/channel.py",
    }
    found = []
    for package in ("backend/bootstrap", "backend/modules"):
        for path in sorted((ROOT / package).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel in allowed:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    found.extend(
                        f"{rel}:{node.lineno}" for a in node.names if a.name == "SessionStore"
                    )
    assert not found, found


def test_modules_export_through_the_facade():
    """模块之间与入口层只经门面交互：深层导入仅限 bootstrap 装配点。"""
    found = []
    for path in sorted((ROOT / "backend").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        module, is_package = _module_name(path, ROOT)
        deep: list[tuple[int, str]] = []
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                resolved = _resolve_from(node, module, is_package)
                if resolved.startswith("syvrio.backend.modules."):
                    deep.append((node.lineno, resolved))
            elif isinstance(node, ast.Import):
                # `import syvrio.backend.modules.<m>.<深层>` 与 From 形式同规。
                deep.extend(
                    (node.lineno, alias.name)
                    for alias in node.names
                    if alias.name.startswith("syvrio.backend.modules.")
                )
        for lineno, resolved in deep:
            parts = resolved.split(".")
            if len(parts) <= 4:
                continue
            owner = parts[3]
            if rel.startswith(f"backend/modules/{owner}/"):
                continue
            if rel.startswith("backend/bootstrap/"):
                continue  # bootstrap 是装配层，需要触达模块的具体组件（如更新器）。
            found.append(f"{rel}:{lineno} {resolved}")
    assert not found, found


def test_module_facades_export_resolvable_symbols():
    """门面 _EXPORTS 懒加载的每个符号都必须可解析，且与 __all__ 保持一致；业务门面不泄漏 .repo.* 实现。"""
    from importlib import import_module

    # retrieval / search 本身是检索引擎模块，其门面直接提供引擎/状态类；其余业务模块门面不得导出 .repo.*。
    repo_facade_allowed = {"retrieval", "search"}
    broken: list[str] = []
    checked = 0
    for init in sorted((ROOT / "backend/modules").glob("*/__init__.py")):
        mod_name = init.parent.name
        pkg_name = f"syvrio.backend.modules.{mod_name}"
        pkg = import_module(pkg_name)
        exports = getattr(pkg, "_EXPORTS", None)
        if not isinstance(exports, dict):
            continue
        checked += 1
        if getattr(pkg, "__all__", None) != sorted(exports):
            broken.append(f"{pkg_name}: __all__ 与 _EXPORTS 不一致")
        for name, target in exports.items():
            if mod_name not in repo_facade_allowed and target.startswith(".repo."):
                broken.append(f"{pkg_name}.{name}: 门面不应直接导出内部仓储 {target}")
            try:
                getattr(pkg, name)
            except Exception as exc:
                broken.append(f"{pkg_name}.{name}: {type(exc).__name__}: {exc}")
    assert checked > 0
    assert not broken, broken


def test_session_store_implements_the_gateway_contract():
    """具体存储与契约同步演进：契约新增方法而实现未跟上时立即暴露。"""
    from syvrio.backend.modules.sessions.protocols import SessionGateway
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    missing = [
        name
        for name, member in vars(SessionGateway).items()
        if not name.startswith("_") and callable(member) and not hasattr(SessionStore, name)
    ]
    assert not missing, missing


def test_modules_do_not_import_entries():
    """依赖单向：业务切片（含 api.py 与 TYPE_CHECKING 块）不得反向引用 entries 入口层。"""
    assert not (
        found := _violations((ROOT / "backend/modules").rglob("*.py"), ("syvrio.backend.entries",))
    ), found


def test_memory_does_not_manage_vault_git():
    forbidden = (
        "syvrio.backend.modules.vault.git",
        "syvrio.backend.modules.vault.sync",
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
        "backend/service/legal.py": ("import os\nfrom ..domain.model.app import TurnResult\n"),
        "backend/infra/sub/back.py": "from ...bootstrap.conversation.conversation import ConversationUseCases\n",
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
        [root / "backend/infra/sub/back.py"], ("syvrio.backend.bootstrap",), root
    )
    assert (
        core_violations
        and "syvrio.backend.bootstrap.conversation.conversation" in core_violations[0]
    )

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
        "    from ...modules.retrieval.protocols import SearchRecord\n"
        "from ...shared.time import utc_timestamp\n"
        "def load():\n"
        "    from ...infra.system.lease import discover\n",
        encoding="utf-8",
    )
    runtime, typing = _typed_imports(path, root)
    assert "syvrio.backend.shared.time" in runtime
    assert "syvrio.backend.infra.system.lease" in runtime
    assert "syvrio.backend.modules.retrieval.protocols" in typing
    assert "syvrio.backend.modules.retrieval.protocols" not in runtime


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
import syvrio.backend.infra.llm.settings
""",
        ],
        check=True,
        timeout=15,
    )


def test_application_imports_without_textual_or_app():
    import importlib

    for name in (
        "syvrio.backend.bootstrap",
        "syvrio.backend.bootstrap.conversation.conversation",
        "syvrio.backend.modules.memory",
        "syvrio.backend.modules.memory.service",
        "syvrio.backend.modules.agent.service.runtime",
        "syvrio.backend.infra.llm.settings",
        "syvrio.backend.bootstrap.commands.reflection",
        "syvrio.backend.domain.model.app",
        "syvrio.backend.bootstrap.assembly.owner",
        "syvrio.backend.infra.llm.protocols",
        "syvrio.backend.shared.command_catalog",
        "syvrio.backend.shared.web_commands",
        "syvrio.backend.bootstrap.commands.commands",
        "syvrio.backend.bootstrap.assembly.composition",
        "syvrio.backend.bootstrap.assembly.resident",
    ):
        importlib.import_module(name)


def test_client_command_catalog_does_not_initialize_agent_runtime():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from syvrio.backend.entries.local.contracts import SLASH_COMMANDS
from syvrio.backend.shared.command_catalog import SLASH_SUBCOMMANDS
assert SLASH_COMMANDS and SLASH_SUBCOMMANDS and "syvrio.backend.modules.agent.service.runtime" not in sys.modules
from syvrio.backend.bootstrap import ApplicationService
assert ApplicationService.__name__ == "ApplicationService"
""",
        ],
        check=True,
        timeout=15,
    )


def test_updater_does_not_hardcode_internal_module_paths():
    """旧版更新器校验新版安装时只能走公开 CLI / HTTP 契约，不得硬编码内部包路径。"""
    installer = ROOT / "backend" / "modules" / "updates" / "installer.py"
    tree = ast.parse(installer.read_text(encoding="utf-8"))
    forbidden = ("syvrio.app.", "syvrio.clients.", "syvrio.backend.")
    offenders = [
        f"installer.py:{node.lineno} {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(prefix in node.value for prefix in forbidden)
    ]
    assert not offenders, offenders
