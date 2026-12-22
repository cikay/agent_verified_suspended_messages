"""Run a headless Claude agent, and the prompt parts all agents share.

Each stage keeps its own prompts next to the code that uses them."""

from __future__ import annotations

import json
import subprocess

from .config import REPO, PipelineStop
from .shell import log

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


def _describe_tool(block: dict) -> str:
    """The tool name and what it works on, e.g. "Edit features/steps/steps.py"."""
    args = block.get("input") or {}
    target = args.get("file_path") or args.get("command") or args.get("pattern") or ""
    target = str(target).replace(f"{REPO}/", "").split("\n")[0]
    return f"{block.get('name')} {target}".strip()[:200]


def claude(prompt: str) -> str:
    """Run a fresh headless Claude Code agent, streaming its progress to the log so a
    long run is visible instead of silent. Return its final result text."""
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json",
           "--verbose", "--dangerously-skip-permissions"]
    log(f"$ claude -p [{len(prompt)} chars] (streaming)")
    proc = subprocess.Popen(
        cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
    )
    session_id, result_text, is_error = None, "", False
    assert proc.stdout is not None
    for raw in proc.stdout:
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        if kind == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    print(f"    . {block['text'].strip()[:200]}", flush=True)
                elif block.get("type") == "tool_use":
                    print(f"    . tool: {_describe_tool(block)}", flush=True)
        elif kind == "result":
            session_id = event.get("session_id")
            is_error = bool(event.get("is_error"))
            result_text = event.get("result") or ""
    proc.wait()
    if session_id is None and proc.returncode != 0:
        raise PipelineStop(f"The Claude agent exited with code {proc.returncode}.")
    if is_error:
        log(f"Claude reported an error: {result_text[:500]}")
    else:
        log(f"Claude done (session {session_id}).")
    return result_text
