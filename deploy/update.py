"""Build and activate Git main for the Chasqui systemd user service (Linux)."""

import argparse
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import urlopen

ROOT = (Path.home() / ".local/share/chasqui-deploy").resolve()
SERVICE = "chasqui-local.service"


def run(*args, **options):
    return subprocess.run(args, check=True, **options)


def cached_uv(*args, env):
    # Use installed package caches when possible, while allowing new dependencies to resolve online.
    if subprocess.run(["uv", "--offline", *args], env=env, check=False).returncode != 0:
        run("uv", *args, env=env)


def link(name, release):
    pending = ROOT / (name + ".new")
    pending.unlink(missing_ok=True)
    pending.symlink_to(release, target_is_directory=True)
    pending.replace(ROOT / name)


def linked(name):
    path = ROOT / name
    return path.resolve(strict=True) if path.is_symlink() else None


def _clear_stale_git_locks(mirror: Path):
    # `fetch()` runs exclusively under `ROOT/update.lock`, so any leftover `.lock` files
    # in the private bare mirror come from a previously killed or timed-out `git fetch`.
    for lock_file in (mirror / "shallow.lock", mirror / "refs/heads/main.lock"):
        lock_file.unlink(missing_ok=True)


def fetch():
    mirror = ROOT / "repo.git"
    if not mirror.exists():
        run("git", "init", "--bare", mirror)
    _clear_stale_git_locks(mirror)
    url = os.environ.get("CHASQUI_REPO", "https://github.com/csonezp/chasqui.git")
    git = ["git", "--git-dir", mirror]
    fetch_timeout = int(os.environ.get("CHASQUI_FETCH_TIMEOUT", "180"))
    try:
        run(
            *git,
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            url,
            "+refs/heads/main:refs/heads/main",
            timeout=fetch_timeout,
        )
    except subprocess.TimeoutExpired:
        _clear_stale_git_locks(mirror)
        raise
    return run(
        *git, "rev-parse", "--verify", "refs/heads/main^{commit}", capture_output=True, text=True
    ).stdout.strip()


def build(sha):
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("invalid Git commit ID")
    release = ROOT / "releases" / sha
    if (release / "built").is_file():
        return release
    if release.exists():
        if release in (linked("current"), linked("healthy")):
            raise RuntimeError("incomplete active release")
        shutil.rmtree(release)
    source = release / "source"
    source.mkdir(parents=True)
    print(f"Building backend and frontend for {sha}", flush=True)
    with tempfile.TemporaryFile() as archive:
        run("git", "--git-dir", ROOT / "repo.git", "archive", sha, stdout=archive)
        archive.seek(0)
        run("tar", "-xf", "-", "-C", source, stdin=archive)
    venv = release / ".venv"
    python = venv / "bin/python"
    run("uv", "venv", "--python", os.environ.get("CHASQUI_BUILD_PYTHON", "3.12"), venv, cwd=release)
    # Keep the build/test environment independent from the service's data, credentials and frontend.
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHASQUI_")}
    with tempfile.TemporaryDirectory() as scratch:
        env.update(CHASQUI_DATA=scratch, CHASQUI_WEB=str(source / "web/dist"))
        cached_uv("build", "--wheel", "--python", python, "--out-dir", release / "dist", source, env=env)
        (wheel,) = (release / "dist").glob("*.whl")
        cached_uv("pip", "install", "--python", python, f"chasqui[dev] @ {wheel.as_uri()}", env=env)
        run("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund", cwd=source / "web", env=env)
        run("npm", "run", "build", cwd=source / "web", env=env)
        run(python, "-m", "pytest", "-q", cwd=source, env=env)
        run(
            python,
            "-c",
            "from chasqui.cli import main; from chasqui.feishu.render import font_diagnostics; "
            "info = font_diagnostics(); assert info['cjk_ready'], f'CJK font not ready: {info}'",
            cwd=release,
            env=env,
        )
    shutil.rmtree(source / "web/node_modules")
    (release / "built").touch()
    return release


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in {"src", "href"} and value and value.startswith("/assets/"):
                self.paths.add(value)


def verify(release):
    base = "http://127.0.0.1:" + os.environ.get("CHASQUI_PORT", "8080")
    dist = release / "source/web/dist"
    last = None
    for _ in range(30):
        try:
            pid = run(
                "systemctl",
                "--user",
                "show",
                SERVICE,
                "-p",
                "MainPID",
                "--value",
                capture_output=True,
                text=True,
            ).stdout.strip()
            if Path(f"/proc/{pid}/cwd").resolve(strict=True) != release / "source":
                raise ValueError("service is not running from candidate release")
            with urlopen(base + "/api/v1/health", timeout=2) as response:
                if json.load(response).get("status") != "ok":
                    raise ValueError("API is not healthy")
            with urlopen(base + "/", timeout=2) as response:
                index = response.read()
            if index != (dist / "index.html").read_bytes():
                raise ValueError("served index differs from build")
            assets = Assets()
            assets.feed(index.decode())
            if not assets.paths:
                raise ValueError("frontend build missing assets")
            for path in assets.paths:
                with urlopen(base + path, timeout=3) as response:
                    if response.read() != (dist / path.lstrip("/")).read_bytes():
                        raise ValueError(f"served asset differs from build: {path}")
            return
        except (OSError, ValueError) as exc:
            last = exc
            time.sleep(1)
    raise RuntimeError(f"release health check failed: {last}")


def activate(release):
    previous = linked("healthy")
    data = Path(os.environ["CHASQUI_DATA"]).resolve()
    data.mkdir(parents=True, exist_ok=True)
    with (data / ".deploy.lock").open("a") as gate:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Task claim in progress; switching on the next check", flush=True)
            return False
        db = data / "run_analyzer.db"
        if db.exists():
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                if conn.execute("SELECT 1 FROM background_tasks WHERE status='running' LIMIT 1").fetchone():
                    print("Tasks running; keeping the completed build for the next check", flush=True)
                    return False
        link("current", release)
        try:
            run("systemctl", "--user", "restart", SERVICE)
            verify(release)
        except Exception:
            if previous and previous != release:
                print(f"Rolling back to {previous.name}", flush=True)
                link("current", previous)
                run("systemctl", "--user", "restart", SERVICE)
                verify(previous)
            raise
        if previous and previous != release:
            link("previous", previous)
        link("healthy", release)
        print(f"Healthy release {release.name}", flush=True)
        return True


def update(prepare_only):
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another update is running", flush=True)
            return
        current = linked("current")
        # Recover an interruption between switching the symlink and recording health.
        if not prepare_only and current and current != linked("healthy") and not activate(current):
            return
        sha = fetch()
        if not prepare_only and linked("healthy") == ROOT / "releases" / sha:
            print(f"Already deployed {sha}", flush=True)
            return
        release = build(sha)
        if prepare_only or not activate(release):
            return
        keep = {release, linked("previous")}
        for path in release.parent.iterdir():
            if re.fullmatch(r"[a-f0-9]{40}", path.name) and path not in keep:
                shutil.rmtree(path)


if __name__ == "__main__":
    # Installed bootstrap stays available for rollback to a version predating the updater.
    # Later deployments run the updater from the most recently verified release.
    shipped = ROOT / "healthy/source/deploy/update.py"
    if Path(__file__).resolve() == ROOT / "update.py" and shipped.is_file():
        os.execv(sys.executable, [sys.executable, str(shipped), *sys.argv[1:]])
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prepare-only", action="store_true", help="build remote main without switching services"
    )
    update(parser.parse_args().prepare_only)
