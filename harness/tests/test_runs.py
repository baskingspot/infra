import errno
import fcntl
import json
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from ec2bench import runs
from ec2bench.runs import create_run, watch

LOCK = ".driver.lock"
CHILD = """
import fcntl
import sys

lock = open(sys.argv[1], "a")
fcntl.flock(lock, fcntl.LOCK_EX)
print("ready", flush=True)
sys.stdin.readline()
"""


def _fake_git(root: Path, *args: str) -> str:
    del root, args
    return ""


def _write_local_manifest(path: Path) -> None:
    (path / "manifest.json").write_text(json.dumps({"driver": {"host": socket.gethostname()}}))


def _fail_sleep(seconds: float) -> None:
    del seconds
    pytest.fail("watch slept unexpectedly")


def _summary_on_sleep(path: Path, slept: list[float]) -> Callable[[float], None]:
    def sleep(seconds: float) -> None:
        slept.append(seconds)
        (path / "summary.json").touch()

    return sleep


def _flock_unsupported(fd: int, operation: int) -> None:
    del fd, operation
    raise OSError(errno.ENOLCK, "no locks")


def test_watch_returns_when_the_summary_appears(tmp_path: Path) -> None:
    (tmp_path / "summary.json").touch()
    assert watch(str(tmp_path), 10) == 0


def test_watch_stops_at_the_deadline(tmp_path: Path) -> None:
    start = time.monotonic()
    assert watch(str(tmp_path), 1) == 1
    assert time.monotonic() - start < 10


def test_create_run_records_the_local_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ec2bench.runs.git", _fake_git)
    path, manifest = create_run(tmp_path, "label", [], {})
    assert manifest["driver"] == {"host": socket.gethostname()}
    assert (path / LOCK).exists()


def test_watch_ends_when_the_local_driver_exits_without_a_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_local_manifest(tmp_path)
    (tmp_path / LOCK).touch()
    monkeypatch.setattr(time, "sleep", _fail_sleep)
    assert watch(str(tmp_path), 60) == 1


def test_watch_keeps_the_summary_when_the_driver_has_exited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_local_manifest(tmp_path)
    (tmp_path / LOCK).touch()
    (tmp_path / "summary.json").touch()
    monkeypatch.setattr(time, "sleep", _fail_sleep)
    assert watch(str(tmp_path), 60) == 0


def test_watch_ignores_a_driver_on_another_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({"driver": {"host": "remote-host.invalid"}}))
    (tmp_path / LOCK).touch()
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", _summary_on_sleep(tmp_path, slept))
    assert watch(str(tmp_path), 60) == 0
    assert len(slept) == 1


def test_watch_ignores_a_manifest_without_driver_information(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({"run_id": "old"}))
    (tmp_path / LOCK).touch()
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", _summary_on_sleep(tmp_path, slept))
    assert watch(str(tmp_path), 60) == 0
    assert len(slept) == 1


def test_watch_ignores_a_local_driver_without_a_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_local_manifest(tmp_path)
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", _summary_on_sleep(tmp_path, slept))
    assert watch(str(tmp_path), 60) == 0
    assert len(slept) == 1


def test_watch_falls_back_when_flock_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_local_manifest(tmp_path)
    (tmp_path / LOCK).touch()
    monkeypatch.setattr(fcntl, "flock", _flock_unsupported)
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", _summary_on_sleep(tmp_path, slept))
    assert watch(str(tmp_path), 60) == 0
    assert len(slept) == 1


def test_create_run_still_works_when_flock_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ec2bench.runs.git", _fake_git)
    monkeypatch.setattr(fcntl, "flock", _flock_unsupported)
    path, manifest = create_run(tmp_path, "nolock", [], {})
    assert "driver" not in manifest
    assert (path / "manifest.json").exists()
    assert path not in getattr(runs, "_DRIVER_LOCKS", {})


def test_create_run_releases_lock_when_manifest_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ec2bench.runs.git", _fake_git)

    def fail_write(path: Path, manifest: dict[str, object]) -> None:
        del path, manifest
        raise OSError("disk full")

    monkeypatch.setattr("ec2bench.runs.write_manifest", fail_write)
    results = tmp_path / "runs"
    with pytest.raises(OSError, match="disk full"):
        create_run(tmp_path, "fail", [], {}, results_dir=results)
    run = next(results.iterdir())
    assert run not in getattr(runs, "_DRIVER_LOCKS", {})
    with (run / LOCK).open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_watch_waits_for_a_live_local_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ec2bench.runs.git", _fake_git)
    path, _ = create_run(tmp_path, "live", [], {})
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", _summary_on_sleep(path, slept))
    assert watch(str(path), 60) == 0
    assert len(slept) == 1


def test_watch_sees_a_child_hold_and_release_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_local_manifest(tmp_path)
    child = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", CHILD, str(tmp_path / LOCK)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        assert child.stdin is not None
        stdout = child.stdout
        stdin = child.stdin
        assert stdout.readline().strip() == "ready"
        slept = 0

        def sleep(seconds: float) -> None:
            nonlocal slept
            del seconds
            slept += 1
            if slept > 1:
                pytest.fail("watch slept after the child released the lock")
            stdin.write("exit\n")
            stdin.flush()
            child.wait(timeout=5)

        monkeypatch.setattr(time, "sleep", sleep)
        assert watch(str(tmp_path), 60) == 1
        assert slept == 1
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
