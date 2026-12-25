import argparse
import os
import sys

import uvicorn

from chasqui.config import Files
from chasqui.server.auth import AuthManager

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def validate_bind(host: str, allow_insecure_lan: bool, files: Files | None = None):
    if host in LOOPBACK_HOSTS or allow_insecure_lan:
        return
    auth = AuthManager(files or Files())
    if not auth.is_enabled():
        raise SystemExit(
            "安全拒绝启动：监听非回环地址（"
            + host
            + "）前，请先在本地 127.0.0.1 启动并在「系统设置 → 系统」开启单用户访问密码，"
            "或仅在完全受信任内网显式传入 --allow-insecure-lan。"
        )


def main():
    parser = argparse.ArgumentParser(prog="chasqui")
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--host", default=os.getenv("CHASQUI_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("CHASQUI_PORT", "8080")))
    parser.add_argument(
        "--allow-insecure-lan",
        action="store_true",
        default=os.getenv("CHASQUI_ALLOW_INSECURE_LAN", "").lower() in {"1", "true", "yes"},
    )
    args = parser.parse_args()
    try:
        validate_bind(args.host, args.allow_insecure_lan)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        raise
    uvicorn.run(
        "chasqui.server.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        workers=1,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
