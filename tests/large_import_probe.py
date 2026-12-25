"""Opt-in end-to-end streaming probe; uses only generated data and a loopback model."""

import argparse
import io
import json
import os
import resource
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
from conftest import export_zip


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--size-mib", type=int, default=1024, choices=range(1, 4097), metavar="1..4096")
    size = parser.parse_args().size_mib
    with tempfile.TemporaryDirectory(prefix="chasqui-volume-") as scratch:
        if shutil.disk_usage(scratch).free < (size * 2 + 256) * 1024**2:
            raise SystemExit("临时磁盘空间不足，不启动压测")
        target = Path(scratch) / "synthetic.zip"
        with (
            zipfile.ZipFile(target, "w", allowZip64=True) as outer,
            zipfile.ZipFile(io.BytesIO(export_zip())) as original,
        ):
            for name in original.namelist():
                outer.writestr(name, original.read(name))
            with outer.open("non-activity/archive.bin", "w", force_zip64=True) as ballast:
                chunk = bytes(1024**2)
                for _ in range(size):
                    ballast.write(chunk)
        fixture = Path(__file__).with_name("serve_browser_fixture.py")
        with socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.1", 0))
            second.bind(("127.0.0.1", 0))
            port, model_port = first.getsockname()[1], second.getsockname()[1]
        nonce = uuid4().hex
        origin = f"http://127.0.0.1:{port}"
        service = subprocess.Popen(
            [sys.executable, str(fixture)],
            env={
                **os.environ,
                "CHASQUI_TEST_NONCE": nonce,
                "CHASQUI_TEST_PORT": str(port),
                "CHASQUI_TEST_MODEL_PORT": str(model_port),
            },
        )
        try:
            with httpx.Client(base_url=origin + "/api/v1", timeout=180, trust_env=False) as client:
                for _ in range(150):
                    if service.poll() is not None:
                        raise RuntimeError("临时服务未启动；请检查测试端口")
                    try:
                        if client.get(origin + "/__fixture_identity__").text == nonce:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("临时服务启动超时")
                client.put(
                    "/settings/ai",
                    json={
                        "providers": {
                            "llm_api": {
                                "base_url": f"http://127.0.0.1:{model_port}/v1",
                                "model": "local-fixture",
                                "cooldown_s": 0,
                            }
                        }
                    },
                ).raise_for_status()
                started = time.monotonic()
                with target.open("rb") as archive:
                    response = client.post(
                        "/imports/zip", content=archive, headers={"Content-Type": "application/zip"}
                    )
                response.raise_for_status()
                accepted = time.monotonic()
                identity = response.json()["task_id"]
                for _ in range(600):
                    task = client.get("/tasks/" + identity).json()
                    if task["status"] not in {"queued", "running"}:
                        break
                    time.sleep(0.1)
                if task["status"] != "completed" or client.get("/bootstrap").json()["activity_count"] != 1:
                    raise RuntimeError("合成大包未完成导入：" + task["status"])
                elapsed = time.monotonic() - accepted
        finally:
            service.terminate()
            service.wait(timeout=20)
        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        print(
            json.dumps(
                {
                    "archive_bytes": target.stat().st_size,
                    "upload_seconds": round(accepted - started, 2),
                    "after_accept_seconds": round(elapsed, 2),
                    "server_peak_rss_mib": round(rss / (1024**2 if sys.platform == "darwin" else 1024), 1),
                    "activities": 1,
                    "provider": "loopback fixture",
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
