"""Exercise release switching without touching the host's systemd manager or training data."""

import importlib.util
from pathlib import Path

import pytest

from chasqui.server.task_manager import TaskManager

spec = importlib.util.spec_from_file_location(
    "chasqui_update", Path(__file__).resolve().parents[1] / "deploy/update.py"
)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


@pytest.fixture
def releases(tmp_path, monkeypatch, store):
    root = tmp_path / "deployment"
    old, new = [root / "releases" / (letter * 40) for letter in "ab"]
    for release in (old, new):
        release.mkdir(parents=True)
        (release / "built").touch()
    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setenv("CHASQUI_DATA", str(store.files.root))
    updater.link("current", old)
    updater.link("healthy", old)
    return old, new


def test_build_before_switch_and_no_restart_on_unchanged_commit(releases, monkeypatch):
    old, new = releases
    calls = []
    monkeypatch.setattr(updater, "fetch", lambda: new.name)

    def build(sha):
        assert sha == new.name and updater.linked("current") == old
        calls.append("build")
        return new

    def restart(*args):
        assert args == ("systemctl", "--user", "restart", "chasqui-local.service")
        assert updater.linked("current") == new and updater.linked("healthy") == old
        calls.append("restart")

    monkeypatch.setattr(updater, "build", build)
    monkeypatch.setattr(updater, "run", restart)
    monkeypatch.setattr(updater, "verify", lambda release: calls.append(release.name))
    updater.update(False)
    updater.update(False)
    assert calls == ["build", "restart", new.name]
    assert updater.linked("healthy") == new and updater.linked("previous") == old


def test_unhealthy_release_restarts_previous(releases, monkeypatch):
    old, new = releases
    starts = []
    monkeypatch.setattr(updater, "run", lambda *args: starts.append(updater.linked("current")))

    def verify(release):
        if release == new:
            raise RuntimeError("bad build")

    monkeypatch.setattr(updater, "verify", verify)
    with pytest.raises(RuntimeError, match="bad build"):
        updater.activate(new)
    assert starts == [new, old]
    assert updater.linked("current") == updater.linked("healthy") == old


def test_busy_release_defers_and_queues_stay_closed_through_restart(releases, store, monkeypatch):
    old, new = releases
    manager = TaskManager(store, None, None, None)
    task = manager.submit("single")["task_id"]
    assert manager._claim_task()["task_id"] == task
    assert not updater.activate(new)
    assert updater.linked("current") == old
    with store.write() as conn:
        manager.transition(conn, task, "completed", "done")
    next_task = manager.submit("single")["task_id"]
    report = manager.submit("weekly_report")["task_id"]

    def verify(release):
        assert manager._claim_task() is None
        assert manager._claim_task(report=True) is None

    monkeypatch.setattr(updater, "run", lambda *args: None)
    monkeypatch.setattr(updater, "verify", verify)
    assert updater.activate(new)
    assert manager._claim_task()["task_id"] == next_task
    assert manager._claim_task(report=True)["task_id"] == report


def test_fetch_clears_stale_git_locks_before_and_after_timeout(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    root = tmp_path / "deployment"
    mirror = root / "repo.git"
    (mirror / "refs/heads").mkdir(parents=True)
    shallow_lock = mirror / "shallow.lock"
    main_lock = mirror / "refs/heads/main.lock"
    shallow_lock.write_text("stale")
    main_lock.write_text("stale")
    monkeypatch.setattr(updater, "ROOT", root)

    seen_locked = []

    def fake_run(*args, **kwargs):
        seen_locked.append((shallow_lock.exists(), main_lock.exists()))
        if "fetch" in args:
            return SimpleNamespace(stdout="")
        return SimpleNamespace(stdout="a" * 40 + "\n")

    monkeypatch.setattr(updater, "run", fake_run)
    assert updater.fetch() == "a" * 40
    assert seen_locked[0] == (False, False)

    def timeout_run(*args, **kwargs):
        if "fetch" in args:
            shallow_lock.write_text("interrupted")
            raise subprocess.TimeoutExpired(args, 180)
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(updater, "run", timeout_run)
    with pytest.raises(subprocess.TimeoutExpired):
        updater.fetch()
    assert not shallow_lock.exists()
