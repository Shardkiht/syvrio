from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from packaging.specifiers import InvalidSpecifier, SpecifierSet

from syvrio.backend.infra.base.errors import SyvrioError

from ...infra.persistence.locking import VaultLock
from .models import ProgressCallback, UpdateProgress

PYPI = "https://pypi.org/pypi/syvrio/json"
# 升级到稳定版时也识别旧版已安装的候选版本。
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:rc(\d+))?")
# 受管单元自行停止的 TimeoutStopSec 为 5 分钟，须等足该时限再判定失败。
STOP_TIMEOUT = 360
# 热启动可能要先初始化或补做记忆任务，然后 /api/health 才会响应。
STARTUP_SECONDS = 120


def _report(
    callback: ProgressCallback | None,
    stage: str,
    message: str,
    downloaded: int | None = None,
    total: int | None = None,
) -> None:
    if callback is not None:
        try:
            callback(UpdateProgress(stage, message, downloaded, total))
        except Exception:
            # 展示端断开或状态文件无法写入，都不能中断交接。
            logging.getLogger(__name__).debug("Update progress delivery failed", exc_info=True)


class UpdateError(SyvrioError, ValueError):
    """附带出错阶段的更新异常。"""

    def __init__(self, stage: str, detail: str):
        super().__init__(f"{stage} failed: {detail}")
        self.stage = stage


def _stable_channel(channel: str) -> str:
    if channel != "stable":
        raise UpdateError("config", "Use the stable PyPI channel or omit channel.")
    return channel


def has_managed_service(config_path: Path) -> bool:
    if not config_path.is_file():
        return False
    try:
        with config_path.open("rb") as file:
            data = tomllib.load(file)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    section = data.get("update")
    return isinstance(section, dict) and bool(section.get("service"))


def config_options(config_path: Path) -> tuple:
    with config_path.open("rb") as file:
        data = tomllib.load(file)
    section = data.get("update")
    if not isinstance(section, dict) or not section.get("service"):
        raise UpdateError("config", "service.toml 缺少 [update].service，请先配置受管理的服务。")
    return (
        _stable_channel(section.get("channel", "stable")),
        section["service"],
        section.get("port", 8746),
        section.get("python") or None,
        section.get("uv") or None,
    )


def check_release(client: httpx.Client, installed: str, channel: str) -> tuple[str, dict] | None:
    response = client.get(PYPI)
    response.raise_for_status()
    return select_release(response.json()["releases"], installed, channel)


def select_release(releases: dict, current: str, channel: str) -> tuple[str, dict] | None:
    def key(version: str) -> tuple[int, ...] | None:
        match = VERSION.fullmatch(version)
        if match is None:
            return None
        major, minor, patch, rc = match.groups()
        return int(major), int(minor), int(patch), int(rc) if rc is not None else -1

    installed = key(current)
    if installed is None:
        raise ValueError(f"Unsupported installed version: {current}")
    _stable_channel(channel)
    candidates = []
    for version, files in releases.items():
        order = key(version)
        if order is None or order[-1] != -1:
            continue
        if order[:3] < installed[:3] or (order[:3] == installed[:3] and installed[-1] == -1):
            continue
        filename = f"syvrio-{version}-py3-none-any.whl"
        for file in files:
            if file.get("filename") == filename and not file.get("yanked", False):
                candidates.append((order, version, file))
    if not candidates:
        return None
    _, version, wheel = max(candidates, key=lambda item: item[0])
    return version, wheel


def _satisfies(version: tuple[int, int, int], requires_python: str | None) -> bool:
    """下载 wheel 前按发行包的 Requires-Python 检查版本。"""
    try:
        allowed = SpecifierSet(requires_python or "")
    except InvalidSpecifier as exc:
        raise UpdateError("interpreter", f"Invalid Requires-Python: {requires_python!r}") from exc
    return allowed.contains(".".join(map(str, version)))


def _probe(candidate: Path) -> tuple[int, int, int] | None:
    """独立运行解释器，返回主版本、次版本和修订号。"""
    try:
        output = subprocess.run(
            (
                str(candidate),
                "-I",
                "-c",
                "import sys; print('{}.{}.{}'.format(*sys.version_info[:3]))",
            ),
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", output)
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def _base_candidates(base: Path, version: str, *, windows: bool | None = None) -> list[Path]:
    """按平台布局定位虚拟环境所依赖的基础 Python 解释器。"""
    if os.name == "nt" if windows is None else windows:
        return [base / "python.exe", base / "Scripts" / "python.exe"]
    return [base / "bin" / f"python{version}"]


def _interpreter(python: str | None, requires_python: str | None) -> str:
    """为新虚拟环境选择本地解释器，禁止 uv 下载解释器。"""
    if python:
        candidates = [Path(python).expanduser()]
    elif sys.prefix == sys.base_prefix:
        candidates = [Path(sys.executable)]
    else:
        # 更新器在上一版本的虚拟环境内运行。用该环境的基础解释器创建新环境，
        # 避免复用旧虚拟环境本身。
        version = f"{sys.version_info[0]}.{sys.version_info[1]}"
        candidates = [*_base_candidates(Path(sys.base_prefix), version), Path(sys.executable)]
    prefix = Path(sys.prefix).resolve()
    attempts = []
    for candidate in candidates:
        # 虚拟环境中的 Python 符号链接可解析到基础解释器，而 --copies 生成的副本仍在旧环境内，
        # 不能用作新环境的基础解释器。
        candidate = candidate.resolve()
        if sys.prefix != sys.base_prefix and candidate.is_relative_to(prefix):
            attempts.append(f"{candidate} is inside the running venv")
            continue
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            attempts.append(f"{candidate} is missing or not executable")
            continue
        found = _probe(candidate)
        if found is None:
            attempts.append(f"{candidate} failed to run")
        elif not _satisfies(found, requires_python):
            attempts.append(
                f"{candidate} is {'.'.join(map(str, found))}, requires {requires_python}"
            )
        else:
            return str(candidate)
    raise UpdateError(
        "interpreter",
        "no usable local Python interpreter for the new environment ("
        + "; ".join(attempts)
        + '); install Python >= 3.12 locally or set python = "..." in the update config; '
        "interpreter downloads are disabled",
    )


def _detail(error: subprocess.CalledProcessError) -> str:
    output = " ".join(((error.stderr or "") + " " + (error.stdout or "")).split())
    return output[-200:] or f"exit code {error.returncode}"


def _download(
    client: httpx.Client, wheel: dict, target: Path, on_progress: ProgressCallback | None = None
) -> None:
    url = urlsplit(wheel["url"])
    digest = wheel["digests"]["sha256"]
    if url.scheme != "https" or url.netloc != "files.pythonhosted.org":
        raise ValueError("Unexpected PyPI wheel host.")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("PyPI wheel has no valid SHA-256 digest.")
    checksum = hashlib.sha256()
    message = f"Downloading {target.name}"
    total = wheel.get("size")
    if type(total) is not int or total <= 0:
        total = None
    _report(on_progress, "download", message, 0, total)
    with client.stream("GET", url.geturl()) as response, target.open("wb") as output:
        response.raise_for_status()
        if total is None and response.headers.get("content-encoding", "identity") == "identity":
            try:
                length = int(response.headers.get("content-length", "0"))
            except ValueError:
                length = 0
            total = length if length > 0 else None
        size = 0
        last_reported = 0
        last_update = time.monotonic()
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > 50 * 1024 * 1024:
                raise ValueError("PyPI wheel exceeds the download limit.")
            checksum.update(chunk)
            output.write(chunk)
            if total is not None and size > total:
                total = None
            now = time.monotonic()
            if now - last_update >= 0.3:
                _report(on_progress, "download", message, size, total)
                last_update, last_reported = now, size
        if total is not None and size != total:
            _report(on_progress, "download", message, size)
        elif size != last_reported:
            _report(on_progress, "download", message, size, total)
    _report(on_progress, "checksum", "Verifying the wheel's SHA-256 checksum")
    if checksum.hexdigest() != digest:
        raise ValueError("PyPI wheel checksum mismatch.")


def _run(*args: str, timeout: int = 120, env: dict[str, str] | None = None) -> str:
    environment = {**os.environ, **env} if env else None
    return subprocess.run(
        args, check=True, timeout=timeout, capture_output=True, text=True, env=environment
    ).stdout.strip()


def _switch(link: Path, executable: Path) -> None:
    with tempfile.TemporaryDirectory(dir=link.parent) as temp:
        candidate = Path(temp) / "next"
        candidate.symlink_to(executable)
        os.replace(candidate, link)


def _healthy(client: httpx.Client, url: str, version: str, seconds: int = 20) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            response = client.get(url, timeout=2)
            data = response.json()
            if (
                response.is_success
                and data.get("status") == "ok"
                and data.get("version") == version
                and data.get("static_ready") is True
            ):
                return True
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
        time.sleep(0.5)
    return False


def _uv(uv: str | None) -> str:
    """下载前一次性确定 uv 的路径，避免结果取决于调用方后续的 PATH。"""
    if uv:
        candidate = Path(uv).expanduser()
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise UpdateError("uv", f"{candidate} is missing or not executable")
        return str(candidate)
    if shutil.which("uv") is None:
        raise UpdateError(
            "uv",
            "uv not found on PATH; run the update from an environment that provides uv "
            '(a login shell or a sourced dev env) or set uv = "..." in the update config',
        )
    return "uv"


def _wheel_extras(wheel_path: Path) -> set[str] | None:
    """读取已下载 wheel 的 Provides-Extra 元数据；无法读取时返回 None 由调用方保守透传。"""
    if not wheel_path.is_file():
        return None
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            metadata = next(
                (name for name in archive.namelist() if name.endswith(".dist-info/METADATA")),
                None,
            )
            if metadata is None:
                return None
            text = archive.read(metadata).decode("utf-8", errors="replace")
    except (OSError, zipfile.BadZipFile):
        return None
    extras: set[str] = set()
    for line in text.splitlines():
        if not line:
            break
        key, sep, value = line.partition(":")
        if sep and key.lower() == "provides-extra":
            normalized = re.sub(r"[-_.]+", "-", value.strip()).lower()
            if normalized:
                extras.add(normalized)
    return extras


def _install(
    client: httpx.Client,
    root: Path,
    version: str,
    wheel: dict,
    python: str | None = None,
    uv: str | None = None,
    on_progress: ProgressCallback | None = None,
) -> Path:
    # 下载前先核验 uv 和解释器，避免下载后才发现缺少工具。
    _report(on_progress, "prepare", f"Preparing to install Syvrio {version}")
    command = _uv(uv)
    interpreter = _interpreter(python, wheel.get("requires_python"))
    versions = root / "versions"
    versions.mkdir(exist_ok=True)
    # 虚拟环境入口脚本记录绝对路径，因此必须保留构建时的位置。
    environment = Path(tempfile.mkdtemp(prefix=f"{version}-", dir=versions))
    try:
        with tempfile.TemporaryDirectory(dir=root) as temp:
            target = Path(temp) / wheel["filename"]
            try:
                _download(client, wheel, target, on_progress)
            except (httpx.HTTPError, OSError, ValueError) as error:
                raise UpdateError("download", f"{wheel['filename']}: {error}") from error
            # 指定本地解释器并设置 --no-python-downloads 和对应环境变量，确保各 uv 步骤只使用本机 Python。
            # 旧实现固定指定 3.12，在仅安装 3.13 的主机上曾因此卡住 120 秒。
            no_downloads = {"UV_PYTHON_DOWNLOADS": "never"}
            _report(on_progress, "venv", "Creating the Python environment")
            try:
                _run(
                    command,
                    "venv",
                    "--no-python-downloads",
                    "--python",
                    interpreter,
                    str(environment),
                    env=no_downloads,
                )
            except subprocess.TimeoutExpired as error:
                raise UpdateError("venv", f"uv venv timed out after {error.timeout} s") from error
            except subprocess.CalledProcessError as error:
                raise UpdateError("venv", f"uv venv failed: {_detail(error)}") from error
            venv_python = environment / "bin" / "python"
            _report(on_progress, "install", f"Installing Syvrio {version} and its dependencies")
            try:
                requirement = str(target)
                previous_python = (root / "current").resolve().with_name("python")
                if previous_python.is_file():
                    # 从受管安装恢复已装的可选依赖，即使执行升级的 CLI 来自其他环境。
                    detected = _run(
                        str(previous_python),
                        "-I",
                        "-c",
                        "from importlib.util import find_spec; "
                        "print(','.join(e for m,e in [('fastembed','local-embed'),"
                        "('markitdown','documents')] if find_spec(m)))",
                    )
                    extras = [item for item in detected.split(",") if item]
                    supported = _wheel_extras(target)
                    if supported is not None:
                        extras = [item for item in extras if item in supported]
                    if extras:
                        requirement = f"syvrio[{','.join(extras)}] @ {target.as_uri()}"
                _run(
                    command,
                    "pip",
                    "install",
                    "--python",
                    str(venv_python),
                    requirement,
                    timeout=300,
                    env=no_downloads,
                )
            except subprocess.TimeoutExpired as error:
                raise UpdateError(
                    "install", f"uv pip install timed out after {error.timeout} s"
                ) from error
            except subprocess.CalledProcessError as error:
                raise UpdateError("install", f"uv pip install failed: {_detail(error)}") from error
        executable = environment / "bin" / "syvrio"
        _report(on_progress, "verify", "Verifying the executable and Web assets")
        try:
            output = _run(str(executable), "--version")
            if output != f"Syvrio {version}":
                raise UpdateError(
                    "verify", f"the executable reports {output!r}, expected Syvrio {version}"
                )
            # 由新版本自带的公开 CLI 自检入口校验自身打包资源，避免旧更新器硬编码内部包路径。
            _run(str(executable), "update", "--verify-install")
        except subprocess.TimeoutExpired as error:
            raise UpdateError(
                "verify",
                f"the installed environment is broken: verification timed out after {error.timeout} s",
            ) from error
        except subprocess.CalledProcessError as error:
            raise UpdateError(
                "verify", f"the installed environment is broken: {_detail(error)}"
            ) from error
        return executable
    except BaseException:
        shutil.rmtree(environment, ignore_errors=True)
        raise


def _service_state(unit: str) -> str:
    result = subprocess.run(
        ("systemctl", "--user", "is-active", unit),
        check=False,
        timeout=30,
        capture_output=True,
        text=True,
    )
    return (result.stdout or result.stderr or "unknown").strip() or "unknown"


def _stop_service(unit: str) -> None:
    """请求停止单元并确认已经停止，否则中止更新。"""
    try:
        _run("systemctl", "--user", "stop", unit, timeout=STOP_TIMEOUT)
        return
    except subprocess.SubprocessError:
        pass
    # 停止任务可能尚未结束，单元自身的停止超时为 5 分钟。
    # 等状态稳定后再切换，避免在即将退出的单元上更换版本。
    deadline = time.monotonic() + 60
    while True:
        try:
            state = _service_state(unit)
        except (OSError, subprocess.SubprocessError) as error:
            raise UpdateError(
                "stop", f"could not confirm the state of {unit}: {error}; nothing was changed"
            ) from error
        if state in {"inactive", "failed"}:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(2)
    # 尚未确认停止时，单元仍可能自行退出。保留旧链接，将后续决定交给操作者。
    raise UpdateError(
        "stop",
        f"{unit} still reports {state!r} after a failed stop command, so the stop is "
        f"unconfirmed and the update was aborted; the unit may stop on its own later. "
        f"Check systemctl --user is-active {unit} and start it again if needed.",
    )


def update(
    root: Path,
    channel: str,
    unit: str,
    port: int,
    python: str | None = None,
    uv: str | None = None,
    *,
    expected_version: str | None = None,
    on_progress: ProgressCallback | None = None,
    prepare_restart: Callable[[httpx.Client, int, ExitStack], Callable[[], None] | None]
    | None = None,
) -> str:
    """更新已配置的 systemd 用户服务所指向的可执行文件。"""
    link = root / "current"
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+\.service", unit) or unit.startswith("-"):
        raise ValueError("Update requires an explicit systemd user service name.")
    if not 1 <= port <= 65535:
        raise ValueError("Invalid Web health port.")
    if not link.is_symlink():
        raise ValueError(f"Set up the managed Web service and executable symlink at {link} first.")
    _report(on_progress, "preflight", "Checking the managed installation")
    with VaultLock(root / "update.lock"), httpx.Client(timeout=20, follow_redirects=False) as pypi:
        previous = link.resolve(strict=True)
        output = _run(str(previous), "--version")
        if not output.startswith("Syvrio "):
            raise ValueError("The current executable is not a Syvrio installation.")
        installed = output.removeprefix("Syvrio ")
        if expected_version == installed:
            return f"Syvrio {installed} is already installed."
        _report(on_progress, "check", f"Checking PyPI for updates to Syvrio {installed}")
        release = check_release(pypi, installed, channel)
        if expected_version is not None and (not release or release[0] != expected_version):
            raise UpdateError("version", "The available version changed; check for updates again.")
        if release is None:
            return f"Syvrio {installed} is up to date."
        version, wheel = release
        # 在旧服务继续处理请求期间构建并校验。
        new = _install(pypi, root, version, wheel, python, uv, on_progress)
        new_environment = new.parent.parent

        def discard_install() -> None:
            # 新环境仅由本次更新创建。确认 current 不再指向它后才清理，
            # 保留旧版本、current 以及其他已有环境。
            try:
                if not link.resolve(strict=True).is_relative_to(new_environment):
                    shutil.rmtree(new_environment, ignore_errors=True)
            except OSError:
                pass

        service = ("systemctl", "--user")
        url = f"http://127.0.0.1:{port}/api/health"
        with httpx.Client(trust_env=False) as local, ExitStack() as cleanup:
            _report(on_progress, "pre_restart", "Checking the running service before restart")
            if not _healthy(local, url, installed):
                discard_install()
                raise ValueError("The existing Web service is not healthy for this installation.")
            try:
                finish_stop = prepare_restart(local, port, cleanup) if prepare_restart else None
                _report(on_progress, "stop", "Stopping the current service")
                _stop_service(unit)
            except BaseException:
                discard_install()
                raise
            try:
                if finish_stop:
                    finish_stop()
                try:
                    _report(on_progress, "switch", f"Switching to Syvrio {version}")
                    _switch(link, new)
                except OSError as error:
                    raise UpdateError("switch", f"could not repoint {link}: {error}") from error
                try:
                    _report(on_progress, "start", "Starting the updated service")
                    _run(*service, "start", unit)
                except subprocess.TimeoutExpired as error:
                    raise UpdateError(
                        "start", f"systemctl start timed out after {error.timeout} s"
                    ) from error
                except subprocess.CalledProcessError as error:
                    raise UpdateError(
                        "start", f"systemctl start failed: {_detail(error)}"
                    ) from error
                _report(on_progress, "health", "Waiting for the updated Web service to be ready")
                if not _healthy(local, url, version, seconds=STARTUP_SECONDS):
                    raise UpdateError(
                        "health",
                        f"Syvrio {version} did not pass the Web health check within {STARTUP_SECONDS} s",
                    )
            except BaseException as error:
                _report(on_progress, "rollback", f"Restoring Syvrio {installed}")
                try:
                    # 切换失败时，可能仍选中旧可执行文件。再次更改链接前先检查实际目标。
                    try:
                        current = link.resolve(strict=True)
                    except (OSError, RuntimeError) as state_error:
                        raise UpdateError(
                            "rollback",
                            f"cannot resolve current executable {link}: {state_error}",
                        ) from state_error
                    if current == new:
                        # 已选中新版可执行文件，先停止它再恢复旧版。
                        _stop_service(unit)
                        _switch(link, previous)
                    elif current != previous:
                        raise UpdateError(
                            "rollback",
                            f"{link} points to unexpected executable {current}; "
                            "refusing to overwrite it",
                        )
                    # 已指向旧目标，无需再次写入链接。
                    _run(*service, "start", unit)
                    if not _healthy(local, url, installed, seconds=STARTUP_SECONDS):
                        raise UpdateError(
                            "health", f"the restored Syvrio {installed} failed its Web health check"
                        ) from None
                except (
                    UpdateError,
                    OSError,
                    subprocess.SubprocessError,
                    RuntimeError,
                    KeyboardInterrupt,
                    SystemExit,
                ) as rollback:
                    raise UpdateError(
                        "rollback",
                        f"the update failed ({error}) and restoring Syvrio {installed} also failed "
                        f"({rollback}); check {link} (expected {previous}) "
                        f"and start {unit} manually",
                    ) from error
                # 回滚成功后，current 已重新指向旧版本。此时新环境不再被引用，可安全清理。
                discard_install()
                raise UpdateError(
                    "restored", f"Update failed; restored Syvrio {installed}."
                ) from error
    return f"Updated Syvrio {installed} → {version}."
