"""Logging, notifications, shell commands, read-only git helpers and the Postgres container."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from .config import REPO, PipelineStop

OUTPUT_LIMIT = 3000  # characters of a command's output to show when it fails


def log(msg: str) -> None:
    print(msg, flush=True)


def step(msg: str) -> None:
    """Log one step of the current stage."""
    log(f"   {msg}")


@contextmanager
def still_working() -> Iterator[None]:
    """Show "still working (N min)" while a long command runs. A terminal gets one line
    that updates in place and disappears at the end; other outputs get a line a minute."""
    done = threading.Event()
    in_place = sys.stdout.isatty()

    def show() -> None:
        minutes = 0
        while not done.wait(60):
            minutes += 1
            text = f"   still working ({minutes} min)"
            print(f"\r{text}" if in_place else text, end="" if in_place else "\n", flush=True)
        if in_place and minutes:
            print("\r\033[K", end="", flush=True)  # clear the line

    thread = threading.Thread(target=show, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def notify(message: str) -> None:
    title = "Suspended-messages pipeline"
    try:
        subprocess.run(
            ["osascript", "-e",
             f"display notification {json.dumps(message)} with title {json.dumps(title)}"],
            cwd=REPO, capture_output=True,
        )
    except Exception as exc:  # notifications are best-effort
        step(f"Could not send desktop notification: {exc}")


def run(
    cmd: list[str], *, check: bool = False, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Run a command in the repo. Return (returncode, combined output). It prints
    nothing: with `check`, a failure stops the pipeline and shows the output."""
    full_env = {**os.environ, **env} if env else None
    proc = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, env=full_env)
    out = (proc.stdout or "") + (proc.stderr or "")
    if check and proc.returncode != 0:
        raise PipelineStop(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}", out[-OUTPUT_LIMIT:]
        )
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
    log("Starting PostgreSQL")
    try:  # a stuck Docker never answers, so do not wait for it forever
        subprocess.run(["docker", "info"], cwd=REPO, capture_output=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise PipelineStop(
            "Docker does not answer", "Restart Docker Desktop, then run the pipeline again."
        ) from exc
    with still_working():
        run(["docker", "compose", "up", "-d", "db"], check=True)
    for _ in range(30):
        rc, output = run(
            ["docker", "compose", "exec", "-T", "db", "pg_isready", "-U", "app", "-d", "app"]
        )
        if rc == 0:
            return
        time.sleep(2)
    raise PipelineStop("PostgreSQL did not become ready in time.", output[-OUTPUT_LIMIT:])
