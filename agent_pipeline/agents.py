"""Run a headless Claude agent, and the prompt parts all agents share.

Each stage keeps its own prompts next to the code that uses them."""

from __future__ import annotations

import json
import subprocess

from .config import REPO, PipelineStop
from .shell import OUTPUT_LIMIT, step, still_working

RULES = """\
Project rules you MUST follow (from CLAUDE.md):
- NEVER change any file in features/*.feature. These scenarios are fixed.
- Step definitions call the HTTP API through the FastAPI TestClient, not internal
  functions. Exception: a `Given` step may set up state directly in the database
  ONLY when there is no API for it (e.g. setting the pool amount).
- Tests run against a real PostgreSQL (DATABASE_URL points at the Docker db), never SQLite.
- Store money and pool values as NUMERIC / Decimal. Never use float.
- Do not read the current time directly. Use a clock the tests can control.
- Taking from the pool and lowering a user's quota must be ONE atomic database operation.
"""

AUTONOMY = """\
You run headless (claude -p): no human can answer you. Do NOT write a plan, do NOT
ask questions, and do NOT wait for approval. Make every file edit yourself now and
keep working until the task is fully done - when you stop, the work is already on
disk. Run the checks yourself and confirm they say what is required before you stop.
"""


def claude(prompt: str) -> str:
    """Run a fresh headless Claude Code agent. Return its final result text."""
    return _run_agent(prompt).get("result") or ""


def claude_decision(prompt: str, schema: dict) -> dict:
    """Run a fresh agent that answers with JSON matching `schema`. Return the answer,
    or {} if it gave none."""
    return _run_agent(prompt, "--json-schema", json.dumps(schema)).get("structured_output") or {}


def _run_agent(prompt: str, *options: str) -> dict:
    """Run the agent and return the JSON that the Claude CLI prints."""
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--dangerously-skip-permissions",
           *options]
    with still_working():
        proc = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise PipelineStop(
            f"The Claude agent gave no result (exit code {proc.returncode}).",
            (proc.stdout + proc.stderr)[-OUTPUT_LIMIT:],
        ) from exc
    if result.get("is_error"):
        step(f"The agent reported an error: {(result.get('result') or '')[:500]}")
    return result
