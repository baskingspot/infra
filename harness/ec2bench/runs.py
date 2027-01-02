"""Run directories and provenance."""

import fcntl
import json
import re
import socket
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, timeout=60
    ).stdout.strip()


LABEL = re.compile(r"[A-Za-z0-9_-]+")


def validate_label(label: str) -> None:
    """Fail before any work (for example a launch) that a bad label would waste."""
    if not LABEL.fullmatch(label):
        raise ValueError("Run label must contain only letters, numbers, underscores, or hyphens")


DRIVER_LOCK = ".driver.lock"
_DRIVER_LOCKS: dict[Path, Any] = {}


def _acquire_driver_lock(path: Path) -> Any | None:
    try:
        lock = (path / DRIVER_LOCK).open("a")
    except OSError:
        return None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def _local_driver_dead(run: Path) -> bool:
    try:
        data = json.loads((run / "manifest.json").read_text())
    except OSError, ValueError:
        return False
    if not isinstance(data, dict):
        return False
    driver = data.get("driver")
    if not isinstance(driver, dict) or driver.get("host") != socket.gethostname():
        return False
    try:
        with (run / DRIVER_LOCK).open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                # The driver holds the lock, or the lock can not be checked.
                return False
            return True
    except OSError:
        return False


def create_run(
    root: Path,
    label: str,
    targets: list[str],
    instances: dict[str, str],
    *,
    results_dir: Path | None = None,
) -> tuple[Path, dict[str, Any]]:
    validate_label(label)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + label
    path = (results_dir or root / "bench-results") / run_id
    path.mkdir(parents=True)  # Refuse to overwrite another run in the same second.
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "command": sys.argv,
        "targets": targets,
        "instances": instances,
        "git": {
            "head": git(root, "rev-parse", "HEAD"),
            "status": git(root, "status", "--porcelain"),
            "diff": git(root, "diff", "HEAD", "--binary"),
        },
    }
    lock = _acquire_driver_lock(path)
    if lock is not None:
        manifest["driver"] = {"host": socket.gethostname()}
    try:
        write_manifest(path, manifest)
    except BaseException:
        if lock is not None:
            lock.close()
        raise
    if lock is not None:
        _DRIVER_LOCKS[path] = lock  # Keep the handle open for the driver lifetime.
    return path, manifest


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    (path / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def watch(path: str, timeout_s: int) -> int:
    """Wait for the run at path to finish. Returns 0 when summary.json exists.

    summary.json appears when the analysis is done. The loop checks the
    summary, the local driver lock in manifest.json, and the deadline every
    minute. A local driver that released its lock with no summary means the
    run ended in 1. Manifests from another host, without driver information, or
    without a lock file fall back to the summary and the deadline.
    """
    import time
    from pathlib import Path

    deadline = time.time() + timeout_s
    run = Path(path)
    summary = run / "summary.json"
    while True:
        if summary.exists():
            return 0
        if _local_driver_dead(run):
            # The driver may have written the summary just before it exited.
            return 0 if summary.exists() else 1
        remaining = deadline - time.time()
        if remaining <= 0:
            return 1
        time.sleep(min(60, remaining))
