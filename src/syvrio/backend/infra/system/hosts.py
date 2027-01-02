"""私有网页客户端可选的本地主机名到回环地址映射。

先备份系统 hosts 文件，再追加一行映射。保留 DNS 配置和端口设置。
进程无权写入 hosts 时，提供手工操作说明。
网页服务继续只监听回环地址，浏览器通过映射的主机名访问。
"""

from __future__ import annotations

import ipaddress
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HostsResult:
    domain: str
    ip: str
    path: Path
    changed: bool
    backup: Path | None = None
    message: str = ""


DEFAULT_DOMAIN = "syvrio.local"
LOOPBACK = "127.0.0.1"

# 只接受主机名，排除协议、端口、路径、通配符和 IP 字面值。
DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)


def normalize_domain(value: str) -> str:
    domain = value.strip().lower().rstrip(".")
    if not DOMAIN_RE.fullmatch(domain):
        raise ValueError(
            "Domain must be a plain hostname such as syvrio.local "
            "(no scheme, port, path or IP address)."
        )
    # 纯数字标签也符合主机名语法，需要额外排除 IP 字面值。
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        raise ValueError("An IP address is not a domain; use a hostname such as syvrio.local.")
    return domain


def hosts_path() -> Path:
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        return Path(root) / "System32" / "drivers" / "etc" / "hosts"
    return Path("/etc/hosts")


def mapping_line(domain: str, ip: str = LOOPBACK) -> str:
    return f"{ip}\t{normalize_domain(domain)}"


def _active_rows(text: str) -> list[tuple[str, list[str]]]:
    rows: list[tuple[str, list[str]]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        rows.append((parts[0], parts[1:]))
    return rows


def ensure_hosts_mapping(
    domain: str, ip: str = LOOPBACK, *, path: Path | None = None
) -> HostsResult:
    """仅追加一次 ip domain，保留其他映射。"""
    domain = normalize_domain(domain)
    target = path or hosts_path()
    try:
        data = target.read_bytes()
    except OSError as exc:
        return HostsResult(
            domain,
            ip,
            target,
            False,
            message=f"Cannot read the hosts file ({exc}). Add manually: {mapping_line(domain, ip)}",
        )
    for address, names in _active_rows(data.decode("utf-8", errors="replace")):
        if domain in names:
            if address == ip:
                return HostsResult(domain, ip, target, False, message="Already mapped.")
            return HostsResult(
                domain,
                ip,
                target,
                False,
                message=f"{domain} is already mapped to {address}; resolve that entry manually.",
            )
    separator = "\r\n" if b"\r\n" in data else "\n"
    prefix = "" if data.endswith((b"\n", b"\r")) else separator
    payload = (prefix + mapping_line(domain, ip) + separator).encode("ascii")
    backup = target.with_name(target.name + ".syvrio-backup")
    try:
        backup.write_bytes(data)
        with target.open("ab") as handle:
            handle.write(payload)
    except PermissionError:
        return HostsResult(
            domain,
            ip,
            target,
            False,
            message="Administrator/root permission is required to edit the hosts file. "
            f"Add manually: {mapping_line(domain, ip)}",
        )
    except OSError as exc:
        return HostsResult(
            domain,
            ip,
            target,
            False,
            message=f"Could not update the hosts file ({exc}). "
            f"Add manually: {mapping_line(domain, ip)}",
        )
    return HostsResult(
        domain,
        ip,
        target,
        True,
        backup,
        message=f"Mapped {domain} -> {ip} (backup: {backup.name}).",
    )


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """优先用同目录临时文件原子替换；权限不足或跨设备时回退为直接写盘。"""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=f".{target.name}.", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_path, target.stat().st_mode & 0o777)
        except OSError:
            pass
        os.replace(temp_path, target)
        temp_path = None
    except OSError:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
        target.write_bytes(data)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def remove_hosts_mapping(
    domain: str, ip: str = LOOPBACK, *, path: Path | None = None
) -> HostsResult:
    """移除匹配的 ip domain 映射；同行其他主机名保留，其余内容原样保留。"""
    domain = normalize_domain(domain)
    target = path or hosts_path()
    try:
        data = target.read_bytes()
    except OSError as exc:
        return HostsResult(
            domain, ip, target, False, message=f"Cannot read the hosts file ({exc})."
        )
    lines = data.splitlines(keepends=True)
    kept: list[bytes] = []
    removed = False
    for line in lines:
        text = line.decode("utf-8", errors="replace")
        newline = ""
        body = text
        if body.endswith("\r\n"):
            newline, body = "\r\n", body[:-2]
        elif body.endswith(("\n", "\r")):
            newline, body = body[-1], body[:-1]
        if "#" in body:
            code, comment = body.split("#", 1)
            comment_part = f"#{comment}"
        else:
            code, comment_part = body, ""
        active = code.strip().split()
        if len(active) >= 2 and active[0] == ip and domain in active[1:]:
            removed = True
            remaining = [name for name in active[1:] if name != domain]
            if remaining:
                leading = code[: len(code) - len(code.lstrip())]
                trailing = code[len(code.rstrip()) :]
                separator = "\t" if "\t" in code else " "
                rewritten = (
                    f"{leading}{ip}{separator}{separator.join(remaining)}{trailing}"
                    f"{comment_part}{newline}"
                )
                kept.append(rewritten.encode("utf-8"))
            continue
        kept.append(line)
    if not removed:
        return HostsResult(domain, ip, target, False, message="No matching mapping found.")
    backup = target.with_name(target.name + ".syvrio-backup")
    try:
        backup.write_bytes(data)
        _atomic_write_bytes(target, b"".join(kept))
    except PermissionError:
        return HostsResult(
            domain,
            ip,
            target,
            False,
            message="Administrator/root permission is required to edit the hosts file.",
        )
    except OSError as exc:
        return HostsResult(
            domain, ip, target, False, message=f"Could not update the hosts file ({exc})."
        )
    return HostsResult(
        domain,
        ip,
        target,
        True,
        backup,
        message=f"Removed {domain} -> {ip} (backup: {backup.name}).",
    )
