import json
import socket
import time
from pathlib import Path

import pytest
from ec2bench.runs import create_run, watch

LOCK = ".driver.lock"


def _fake_git(root: Path, *args: str) -> str:
    del root, args
    return ""


def _write_local_manifest(path: Path) -> None:
    (path / "manifest.json").write_text(json.dumps({"driver": {"host": socket.gethostname()}}))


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


def test_watch_ends_when_the_local_driver_exits_without_a_summary(tmp_path: Path) -> None:
    _write_local_manifest(tmp_path)
    (tmp_path / LOCK).touch()
    start = time.monotonic()
    assert watch(str(tmp_path), 1) == 1
    assert time.monotonic() - start < 0.5


def test_watch_keeps_the_summary_when_the_driver_has_exited(tmp_path: Path) -> None:
    _write_local_manifest(tmp_path)
    (tmp_path / LOCK).touch()
    (tmp_path / "summary.json").touch()
    start = time.monotonic()
    assert watch(str(tmp_path), 1) == 0
    assert time.monotonic() - start < 0.5


def test_watch_ignores_a_driver_on_another_host(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({"driver": {"host": "remote-host.invalid"}}))
    (tmp_path / LOCK).touch()
    start = time.monotonic()
    assert watch(str(tmp_path), 1) == 1
    assert time.monotonic() - start >= 0.5


def test_watch_ignores_a_manifest_without_driver_information(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({"run_id": "old"}))
    (tmp_path / LOCK).touch()
    start = time.monotonic()
    assert watch(str(tmp_path), 1) == 1
    assert time.monotonic() - start >= 0.5


def test_watch_ignores_a_local_driver_without_a_lock_file(tmp_path: Path) -> None:
    _write_local_manifest(tmp_path)
    start = time.monotonic()
    assert watch(str(tmp_path), 1) == 1
    assert time.monotonic() - start >= 0.5


def test_watch_waits_for_a_live_local_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ec2bench.runs.git", _fake_git)
    path, _ = create_run(tmp_path, "live", [], {})
    start = time.monotonic()
    assert watch(str(path), 1) == 1
    assert time.monotonic() - start >= 0.5
