"""跨平台纯异步 ngrok 线路探针：TCP+TLS 握手延迟与公开健康检查。"""

from __future__ import annotations

import asyncio
import socket
import ssl
import time

import httpx

from syvrio.backend.infra.base.time import utc_timestamp

from .web_share import current_route_candidates, refresh_route_candidates


def _utc_now_iso() -> str:
    return utc_timestamp()


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    # 最近秩法：p50/p90 落回有序样本本身，避免小样本插值抖动。
    rank = max(1, int(pct * len(ordered) + 99) // 100)
    return ordered[min(len(ordered) - 1, rank - 1)]


def effective_ms(p50_ms: float | None, failure_rate: float) -> float | None:
    """按失败率折算有效延迟；全部失败或没测到延迟时视为不可用。"""
    if p50_ms is None or failure_rate >= 1.0:
        return None
    return round(p50_ms / max(0.2, 1.0 - failure_rate), 1)


async def _handshake(
    ip: str,
    port: int,
    host: str,
    ssl_ctx: ssl.SSLContext,
    timeout: float,
    stall_ms: float,
) -> tuple[float | None, bool]:
    started = time.perf_counter()
    writer = None
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, port, ssl=ssl_ctx, server_hostname=host),
            timeout=timeout,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return elapsed_ms, elapsed_ms > stall_ms
    except Exception:
        return None, False
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except Exception:
                pass


def _probe_ssl_context() -> ssl.SSLContext:
    """构造仅用于测量 TCP+TLS 握手耗时的上下文。

    ngrok Agent 接入点（connect.*.ngrok-agent.com:443）使用 ngrok 私有根证书，
    不在系统 WebPKI 信任链中；探针不发送任何凭据或业务数据，仅测握手延迟，
    实际隧道仍由 ngrok 客户端用内置根证书严格校验证书。
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def score_candidate(
    key: str,
    url: str,
    *,
    attempts_per_ip: int = 4,
    max_ips: int = 3,
    timeout: float = 2.5,
    stall_seconds: float = 0.8,
) -> dict:
    """解析节点 IPv4 并并发做 TCP+TLS 握手，返回可直接 JSON 序列化的评分字典。"""
    result = {
        "key": key,
        "url": url,
        "reachable": False,
        "p50_ms": None,
        "p90_ms": None,
        "effective_ms": None,
        "failure_rate": 0.0,
        "stall_rate": 0.0,
        "penalized_until": None,
        "error": "",
    }
    host, _, port_text = url.rpartition(":")
    if not host or not port_text.isdigit():
        result["failure_rate"] = 1.0
        result["error"] = f"Invalid endpoint: {url}"
        return result
    port = int(port_text)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except OSError as exc:
        result["failure_rate"] = 1.0
        result["error"] = f"DNS lookup failed: {exc}"
        return result
    ips = sorted({str(info[4][0]) for info in infos if info[4]})[: max(1, max_ips)]
    if not ips:
        result["failure_rate"] = 1.0
        result["error"] = "No IPv4 addresses resolved."
        return result
    ssl_ctx = _probe_ssl_context()
    attempts = max(1, attempts_per_ip)
    stall_ms = stall_seconds * 1000.0
    outcomes = await asyncio.gather(
        *(
            _handshake(ip, port, host, ssl_ctx, timeout, stall_ms)
            for ip in ips
            for _ in range(attempts)
        )
    )
    timings = [value for value, _ in outcomes if value is not None]
    total = len(outcomes)
    failures = total - len(timings)
    stalls = sum(1 for value, stalled in outcomes if value is not None and stalled)
    failure_rate = round(failures / total, 4) if total else 1.0
    stall_rate = round(stalls / total, 4) if total else 0.0
    p50 = round(_percentile(timings, 50), 1) if timings else None
    p90 = round(_percentile(timings, 90), 1) if timings else None
    result.update(
        {
            "reachable": bool(timings),
            "p50_ms": p50,
            "p90_ms": p90,
            "effective_ms": effective_ms(p50, failure_rate),
            "failure_rate": failure_rate,
            "stall_rate": stall_rate,
            "error": "" if timings else "All TLS probes failed.",
        }
    )
    return result


async def probe_candidates(
    candidates: tuple[tuple[str, str], ...] | None = None,
    *,
    attempts_per_ip: int = 4,
    max_ips: int = 3,
    timeout: float = 2.5,
    stall_seconds: float = 0.8,
    refresh_catalog: bool = True,
) -> list[dict]:
    """并发探测全部候选节点，并按可达性与有效延迟排序返回。"""
    if candidates is None:
        resolved = (
            await refresh_route_candidates(timeout=timeout)
            if refresh_catalog
            else current_route_candidates()
        )
    else:
        resolved = candidates
    results = await asyncio.gather(
        *(
            score_candidate(
                key,
                url,
                attempts_per_ip=attempts_per_ip,
                max_ips=max_ips,
                timeout=timeout,
                stall_seconds=stall_seconds,
            )
            for key, url in resolved
        )
    )
    return sorted(
        results,
        key=lambda item: (
            not item["reachable"],
            item["effective_ms"] if item["effective_ms"] is not None else 99999,
            item["p90_ms"] if item["p90_ms"] is not None else 99999,
            item["failure_rate"],
        ),
    )


async def probe_public_health(
    domain: str,
    *,
    count: int = 3,
    timeout: float = 6.0,
    slow_seconds: float = 4.0,
) -> dict:
    """通过 ngrok 放行路径探测公开端点可用性，返回延迟分位与检查时间。"""
    host = (domain or "").strip()
    probes = max(0, count)
    checked_at = _utc_now_iso()
    if not host or probes == 0:
        return {
            "ok": False,
            "probes": probes,
            "failures": probes,
            "p50_s": 0.0,
            "p90_s": 0.0,
            "checked_at": checked_at,
        }
    url = f"https://{host}/manifest.webmanifest"
    durations: list[float] = []
    failures = 0
    async with httpx.AsyncClient(
        trust_env=False, timeout=timeout, follow_redirects=False
    ) as client:

        async def one() -> None:
            nonlocal failures
            started = time.perf_counter()
            try:
                response = await client.get(url)
                elapsed = time.perf_counter() - started
                if response.status_code in (200, 302):
                    durations.append(elapsed)
                else:
                    failures += 1
            except Exception:
                failures += 1

        await asyncio.gather(*(one() for _ in range(probes)))
    p50 = round(_percentile(durations, 50), 3) if durations else 0.0
    p90 = round(_percentile(durations, 90), 3) if durations else 0.0
    return {
        "ok": failures == 0 and len(durations) == probes and p90 <= slow_seconds,
        "probes": probes,
        "failures": failures,
        "p50_s": p50,
        "p90_s": p90,
        "checked_at": checked_at,
    }
