"""Logging, notifications, shell commands, read-only git helpers and the Postgres container."""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import UTC, datetime

from .config import REPO, PipelineStop


def log(msg: str) -> None:
    stamp = datetime.now(UTC).strftime("%H:%M:%S")
    print(f"[{stamp}] {msg}", flush=True)


def notify(message: str) -> None:
    title = "Suspended-messages pipeline"
    try:
        subprocess.run(
            ["osascript", "-e",
             f"display notification {json.dumps(message)} with title {json.dumps(title)}"],
            cwd=REPO, capture_output=True,
        )
    except Exception as exc:  # notifications are best-effort
        log(f"Could not send desktop notification: {exc}")


def run(
    cmd: list[str], *, check: bool = False, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Run a command in the repo. Return (returncode, combined output) and log it."""
    log(f"$ {' '.join(cmd)}")
    full_env = {**os.environ, **env} if env else None
    proc = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, env=full_env)
    out = (proc.stdout or "") + (proc.stderr or "")
    for line in out.rstrip().splitlines():
        print(f"    {line}", flush=True)
    if check and proc.returncode != 0:
        raise PipelineStop(f"Command failed ({proc.returncode}): {' '.join(cmd)}")
    return proc.returncode, out


def git(args: list[str]) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True).stdout


def head() -> str:
    return git(["rev-parse", "HEAD"]).strip()


def file_at(rev: str, path: str) -> str | None:
    proc = subprocess.run(
        ["git", "show", f"{rev}:{path}"], cwd=REPO, capture_output=True, text=True
    )
    return proc.stdout if proc.returncode == 0 else None


def bullets(items: list[str]) -> str:
    return "\n".join(f"- {i}" for i in items)


def ensure_postgres() -> None:
    log("Bringing up PostgreSQL via docker compose.")
    run(["docker", "compose", "up", "-d", "db"], check=True)
    for _ in range(30):
        rc, _ = run(
            ["docker", "compose", "exec", "-T", "db", "pg_isready", "-U", "app", "-d", "app"]
        )
        if rc == 0:
            log("PostgreSQL is ready.")
            return
        time.sleep(2)
    raise PipelineStop("PostgreSQL did not become ready in time.")
