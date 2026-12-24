"""在真实容器引擎中验证镜像、健康状态、加密凭据与重建后的数据保留。

用法：python scripts/smoke_container.py [--engine docker|podman|nerdctl] [--keep]
仅使用合成数据，不读取本机 Vault、配置或 API Key。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "syvrio-container-smoke"
VOLUME_NAMES = ("data", "config", "runtime", "credentials")
BASE = "http://127.0.0.1:18746"
READ_CREDENTIAL = (
    "from syvrio.backend.infra.config import read_api_key; print(read_api_key('DEEPSEEK_API_KEY'))"
)


def run(engine: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [engine, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8"
    )
    if check and result.returncode:
        raise RuntimeError(f"{engine} {' '.join(args)}\n{result.stdout}\n{result.stderr}")
    return result


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def post(url: str, body: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 200
        return json.load(response)


def remove_container(engine: str) -> None:
    run(engine, "rm", "--force", NAME, check=False)


def volumes() -> dict[str, str]:
    return {name: f"{NAME}-{name}" for name in VOLUME_NAMES}


def launch(engine: str) -> None:
    run(
        engine,
        "run",
        "--detach",
        "--name",
        NAME,
        "--publish",
        "18746:8746",
        *(
            item
            for name, volume in volumes().items()
            for item in ("--volume", f"{volume}:/var/lib/syvrio/{name}")
        ),
        "syvrio:smoke",
    )


def wait_ready(engine: str) -> None:
    for _ in range(90):
        time.sleep(1)
        state = run(engine, "inspect", "--format", "{{json .State}}", NAME)
        status = json.loads(state.stdout)
        if status.get("Health", {}).get("Status") == "healthy":
            assert get(f"{BASE}/api/health")["static_ready"] is True
            return
        if not status.get("Running"):
            raise RuntimeError("Container stopped before becoming healthy.")
    raise RuntimeError("Container did not become healthy within 90 seconds.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default="docker", choices=("docker", "podman", "nerdctl"))
    parser.add_argument("--keep", action="store_true", help="保留测试镜像、容器和命名卷")
    args = parser.parse_args()
    engine = args.engine
    if not shutil.which(engine):
        raise SystemExit(f"{engine} is not installed or not available on PATH.")
    try:
        remove_container(engine)
        run(engine, "build", "--file", "docker/Dockerfile", "--tag", "syvrio:smoke", ".")
        for volume in volumes().values():
            run(engine, "volume", "rm", "--force", volume, check=False)
        launch(engine)
        wait_ready(engine)
        with urllib.request.urlopen(f"{BASE}/", timeout=5) as response:
            assert b'div id="root"' in response.read()
        saved = post(
            f"{BASE}/api/settings/providers/deepseek",
            {"action": "set_key", "api_key": "synthetic-container-key"},
        )
        assert saved["ok"] is True
        credential = run(
            engine,
            "exec",
            NAME,
            "python",
            "-c",
            "from syvrio.backend.infra.security.encrypted_store import credential_path; "
            "print(credential_path('DEEPSEEK_API_KEY'))",
        ).stdout.strip()
        raw = run(engine, "exec", NAME, "cat", credential).stdout.encode()
        assert b"synthetic-container-key" not in raw
        identity = run(engine, "exec", NAME, "python", "-c", READ_CREDENTIAL).stdout.strip()
        assert identity == "synthetic-container-key", (
            "Encrypted credential is not readable through CLI"
        )
        first_key = run(
            engine, "exec", NAME, "cat", "/var/lib/syvrio/credentials/.master.key"
        ).stdout
        assert len(first_key.strip()) == 64
        memory_id = "0123456789abcdef0123456789abcdef"
        saved = post(
            f"{BASE}/api/memories",
            {
                "topic": "container-smoke",
                "text": "Synthetic container persistence check",
                "request_id": memory_id,
                "confirmed": True,
            },
        )
        assert saved["id"] == f"mem-{memory_id}"
        run(engine, "stop", "--time", "60", NAME)
        remove_container(engine)
        launch(engine)
        wait_ready(engine)
        assert get(f"{BASE}/api/memories/mem-{memory_id}")["text"] == (
            "Synthetic container persistence check"
        )
        second_key = run(
            engine, "exec", NAME, "cat", "/var/lib/syvrio/credentials/.master.key"
        ).stdout
        assert first_key == second_key
        restored = run(engine, "exec", NAME, "python", "-c", READ_CREDENTIAL).stdout.strip()
        assert restored == "synthetic-container-key"
        print(
            "Container smoke passed: healthy Web, encrypted credential round-trip, "
            "graceful recreation, persistent memory and stable encryption key."
        )
    finally:
        if not args.keep:
            # 失败诊断只含路径权限与后端日志，不读取主密钥或 API Key 内容。
            print(run(engine, "logs", "--tail", "120", NAME, check=False).stdout)
            print(run(engine, "logs", "--tail", "120", NAME, check=False).stderr)
            print(
                run(
                    engine,
                    "exec",
                    NAME,
                    "sh",
                    "-c",
                    "ls -ld /var/lib/syvrio /var/lib/syvrio/credentials /var/lib/syvrio/credentials/.master.key; id; env | grep '^SYVRIO_CREDENTIAL' | sed 's/=.*$/=<set>/'",
                    check=False,
                ).stdout
            )
            remove_container(engine)
            for volume in volumes().values():
                run(engine, "volume", "rm", "--force", volume, check=False)
            run(engine, "image", "rm", "syvrio:smoke", check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
