#!/usr/bin/env python3
"""Local feature-driven agent pipeline.

The git post-commit hook starts this when a commit changes features/*.feature.
It drives two separate headless Claude Code agents:

    write_tests   -> behave steps + stub functions (body: raise NotImplementedError)
    code_feature  -> fills the function bodies

and gates them with real checks (ruff, behave, pytest, mutmut on a real Postgres).

main() runs three loops, top to bottom:

    1-2. run_scenario_tests on the newly added/changed scenarios only; if any is
         missing/wrong, write_tests (or fix_wrong_tests) until they fail with
         NotImplementedError; commit the tests + stubs. Checking first makes a re-run
         resumable, and running only new scenarios keeps already-implemented ones green.
    3.   code_feature, then run_tests (the full suite) until behave + pytest pass;
         commit the code.
    4-5. run_lint + run_tests, then check_survived_mutants; let the mutant agent
         strengthen weak tests, or stop and ask you.

Hard rules enforced here, not merely asked of the agents:
  * No commit happens if a *.feature scenario file changed since the start.
  * The test agent may only ADD step definitions and stubs; it may not rewrite or
    delete business code that was already implemented.
  * The code agent may not change a function signature the tests call.
  * The pipeline never pushes and never opens a PR.

Every tool runs through `pipenv run`. Output goes to stdout, which the hook
redirects to .pipeline/run.log.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

REPO = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO / "scripts"
PIPELINE_DIR = REPO / ".pipeline"
REPORT = PIPELINE_DIR / "report.md"
LOCK = PIPELINE_DIR / "pipeline.lock"
BEHAVE_JSON = PIPELINE_DIR / "behave.json"
MUTANT_DECISION = PIPELINE_DIR / "mutant_decision.json"

MAX_ATTEMPTS = 3
PIPENV = ["pipenv", "run"]

# A mutant with one of these statuses lived through the tests: a test weakness.
LIVING_MUTANT_STATUSES = {"survived", "no tests"}


class PipelineStop(Exception):
    """Raised to stop the pipeline early. A report is written first."""


# --------------------------------------------------------------------------- #
# Small helpers: logging, shell, git, formatting
# --------------------------------------------------------------------------- #

def log(msg: str) -> None:
    stamp = datetime.now(UTC).strftime("%H:%M:%S")
    print(f"[{stamp}] {msg}", flush=True)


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


def has_parent(commit: str) -> bool:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", f"{commit}^"], cwd=REPO, capture_output=True, text=True
    )
    return proc.returncode == 0


def bullets(items: list[str]) -> str:
    return "\n".join(f"- {i}" for i in items)


def stop(status: str, body: str) -> PipelineStop:
    """Write a report and return a PipelineStop to raise."""
    write_report(status, body)
    return PipelineStop(status)


# --------------------------------------------------------------------------- #
# Feature-file safety (the scenarios are the user's; agents never change them)
# --------------------------------------------------------------------------- #

def changed_feature_files(baseline: str) -> list[str]:
    """*.feature files that differ from `baseline` in the working tree, plus any new
    untracked ones. Step files under features/steps/ are allowed to change."""
    changed = set()
    for line in git(["diff", "--name-only", baseline, "--", "features"]).splitlines():
        if line.endswith(".feature"):
            changed.add(line)
    for line in git(["ls-files", "--others", "--exclude-standard", "features"]).splitlines():
        if line.endswith(".feature"):
            changed.add(line)
    return sorted(changed)


def guard_scenarios_unchanged(baseline: str, who: str) -> None:
    """Stop the pipeline if any scenario file changed since `baseline`."""
    changed = changed_feature_files(baseline)
    if changed:
        raise stop(
            "STOPPED - a .feature scenario changed",
            f"The {who} changed scenario files, so nothing was committed:\n\n"
            + bullets(changed),
        )


def feature_files_in_commit(commit: str) -> list[str]:
    """.feature files touched by the triggering commit (handles the root commit)."""
    if has_parent(commit):
        names = git(["diff", "--name-only", f"{commit}^", commit, "--", "features"])
    else:
        names = git(["show", "--name-only", "--pretty=format:", commit])
    return sorted({n for n in names.splitlines() if n.endswith(".feature")})


def feature_files_in_last_feature_commit() -> list[str]:
    """.feature files from the most recent commit that touched any. Used to resume
    when HEAD is now a pipeline commit (test/code) on top of the trigger."""
    sha = git(["log", "-1", "--format=%H", "--", "*.feature"]).strip()
    return feature_files_in_commit(sha) if sha else []


# --------------------------------------------------------------------------- #
# Signature safety (the code agent must not change a test-facing signature)
# --------------------------------------------------------------------------- #

def _signatures(source: str) -> dict[str, str]:
    """Map qualified function name -> its argument signature string."""
    out: dict[str, str] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return out

    stack: list[str] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[".".join([*stack, child.name])] = ast.unparse(child.args)
                stack.append(child.name)
                walk(child)
                stack.pop()
            elif isinstance(child, ast.ClassDef):
                stack.append(child.name)
                walk(child)
                stack.pop()
            else:
                walk(child)

    walk(tree)
    return out


def _file_at(rev: str, path: str) -> str | None:
    proc = subprocess.run(
        ["git", "show", f"{rev}:{path}"], cwd=REPO, capture_output=True, text=True
    )
    return proc.stdout if proc.returncode == 0 else None


def changed_signatures_since(tests_commit: str) -> list[str]:
    """Functions under src/ whose signature changed or disappeared since the tests
    were committed. Added functions are allowed."""
    violations: list[str] = []
    tracked = git(["ls-tree", "-r", "--name-only", tests_commit, "--", "src"])
    for path in tracked.splitlines():
        if not path.endswith(".py"):
            continue
        old_src = _file_at(tests_commit, path)
        if old_src is None:
            continue
        old = _signatures(old_src)
        working = REPO / path
        new = _signatures(working.read_text()) if working.exists() else {}
        for name, sig in old.items():
            if name not in new:
                violations.append(f"{path}: {name} was removed")
            elif new[name] != sig:
                violations.append(f"{path}: {name}({sig}) -> ({new[name]})")
    return violations


def _function_bodies(source: str) -> dict[str, str]:
    """Map qualified function name -> normalized source of its body. A nested function
    is not listed on its own: the enclosing function's body text already contains it,
    so a change inside it still shows up as a change to the enclosing body."""
    out: dict[str, str] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return out

    stack: list[str] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = ".".join([*stack, child.name])
                out[qual] = "\n".join(ast.unparse(stmt) for stmt in child.body)
                # Do not recurse into the body: its text already includes any nested def.
            elif isinstance(child, ast.ClassDef):
                stack.append(child.name)
                walk(child)
                stack.pop()
            else:
                walk(child)

    walk(tree)
    return out


def existing_code_changed_since(baseline: str) -> list[str]:
    """Functions under src/ that existed at `baseline` but whose body changed, or that
    were removed. Brand-new functions are allowed. This enforces that the TEST agent
    only ADDS new step definitions and new NotImplementedError stubs - it must never
    rewrite or delete business code that was already implemented."""
    violations: list[str] = []
    tracked = git(["ls-tree", "-r", "--name-only", baseline, "--", "src"])
    for path in tracked.splitlines():
        if not path.endswith(".py"):
            continue
        old_src = _file_at(baseline, path)
        if old_src is None:
            continue
        old = _function_bodies(old_src)
        working = REPO / path
        new = _function_bodies(working.read_text()) if working.exists() else {}
        for name in old:
            if name not in new:
                violations.append(f"{path}: {name} was removed")
            elif new[name] != old[name]:
                violations.append(f"{path}: {name} body was modified")
    return violations


# --------------------------------------------------------------------------- #
# Changed source files (so mutmut only judges what this run produced)
# --------------------------------------------------------------------------- #

def changed_src_files(baseline: str) -> list[str]:
    files = set()
    for line in git(["diff", "--name-only", baseline, "--", "src"]).splitlines():
        if line.endswith(".py"):
            files.add(line)
    for line in git(["ls-files", "--others", "--exclude-standard", "src"]).splitlines():
        if line.endswith(".py"):
            files.add(line)
    return sorted(files)


def _mutant_to_file(mutant_name: str) -> str:
    # "app.db.session.x_get_session__mutmut_1" -> "src/app/db/session.py"
    module = mutant_name.split(".x_")[0]
    return "src/" + module.replace(".", "/") + ".py"


# --------------------------------------------------------------------------- #
# The single commit gate
# --------------------------------------------------------------------------- #

def commit(message: str, baseline_scenarios: str, paths: list[str]) -> str:
    """Stage `paths` and commit, but only after proving no scenario file changed and
    none is staged. Returns the new commit hash. --no-verify + the inherited
    PIPELINE_RUNNING flag stop the post-commit hook from re-triggering."""
    guard_scenarios_unchanged(baseline_scenarios, "pipeline")
    run(["git", "add", *paths])

    staged = git(["diff", "--cached", "--name-only"]).splitlines()
    staged_features = [n for n in staged if n.endswith(".feature")]
    if staged_features:
        run(["git", "reset", "HEAD", "--", *staged_features])
        raise stop("STOPPED - a .feature file was staged", bullets(staged_features))

    if not git(["diff", "--cached", "--name-only"]).strip():
        log("Nothing to commit.")
        return head()
    run(["git", "commit", "--no-verify", "-m", message], check=True)
    log(f"Committed {head()[:8]}: {message}")
    return head()


# --------------------------------------------------------------------------- #
# Headless Claude agents
# --------------------------------------------------------------------------- #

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
                    print(f"    . tool: {block.get('name')}", flush=True)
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


# --------------------------------------------------------------------------- #
# Agent prompts
# --------------------------------------------------------------------------- #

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

PROMPT_WRITE_TESTS = """\
{autonomy}
You are the TEST agent in an automated pipeline. Work only in this repository.

{rules}

These .feature files were just added or changed:
{features}

This feature may already be partly implemented. You are ADDING coverage for the new or
changed scenarios only. You MUST NOT disturb code that already works.

Do ALL of this, as files on disk:

1. THE MAIN DELIVERABLE: in features/steps/ write a behave step definition for EVERY
   Given/When/Then step in those scenarios. Use @given/@when/@then whose text matches
   the scenario wording (behave placeholders like "{{amount}}" are fine). If even one
   step has no matching definition, behave marks the scenario "undefined" and the run
   fails. Add missing step definitions in features/steps/ (features/steps/steps.py is
   only a placeholder). Reuse the step definitions that already exist; do not rewrite them.
2. Steps drive the app through the FastAPI TestClient (the HTTP API). A `Given` step
   may seed the database directly only when there is no API for it.
3. For any behaviour the steps call that does not exist yet, add the FastAPI route and
   wire it to a NEW internal function whose body is EXACTLY:

       raise NotImplementedError

   No logic, no return value: only the signature and that one line.
4. DO NOT TOUCH EXISTING CODE. Never modify or delete the body of a function under src/
   that is already implemented, and never change an existing function's signature. You
   may only ADD new functions (as stubs) and new routes. If a function already has a
   real body, leave it exactly as it is - rewriting it to `raise NotImplementedError`
   would destroy working code and the pipeline will stop and reject your work.
5. Do NOT edit any .feature file. Do NOT write business logic.

Before you stop, run `pipenv run behave` yourself. The new scenarios must FAIL by
reaching a NotImplementedError stub through the API - not "undefined", not passing, not
any other error (NameError, ImportError, TypeError...). Any scenario that already passed
must still pass.
"""

PROMPT_FIX_TESTS = """\
{autonomy}
You are the TEST agent again, same repository. Some tests are wrong.

A correct test FAILS by reaching a `raise NotImplementedError` stub through the
FastAPI TestClient. Fix these:

{wrong}

Notes:
- "undefined (missing) step" means no @given/@when/@then text matches that scenario
  step. Add the missing step definition in features/steps/.
- Do NOT edit any .feature file, do NOT add business logic, keep stub bodies exactly
  `raise NotImplementedError`.
- DO NOT modify or delete any function under src/ that is already implemented, and do
  not change existing step definitions. Only ADD what is missing. Rewriting working
  code will be rejected by the pipeline.

Before you stop, run `pipenv run behave` and confirm every listed scenario now fails
with NotImplementedError.
"""

PROMPT_CODE_FEATURE = """\
{autonomy}
You are the CODE agent. Another agent already wrote the tests and stub functions.
Work only in this repository.

{rules}

Your job: replace every `raise NotImplementedError` with a real body so that BOTH
`pipenv run behave` and `pipenv run pytest` pass against the real PostgreSQL. Create
new modules under src/ as needed.

Hard limits:
- Do NOT change anything under features/ (neither .feature scenarios nor step files).
- Do NOT change any function signature the tests call. You may add new helpers.
- Keep money/pool as Decimal/NUMERIC, use the controllable clock, and make
  "take from pool + lower quota" a single atomic DB operation.

Run behave and pytest yourself until both are green before you stop.
"""

PROMPT_REVIEW_MUTANTS = """\
{autonomy}
You are the MUTATION-TESTING agent. `mutmut` found mutants that survived: either a
test is too weak, or a rule is in no scenario. Work only in this repository.

{rules}

Surviving mutants (file :: mutant :: status):
{mutants}

For EACH surviving mutant, decide:
  (a) The rule IS in a scenario but the test is weak -> strengthen the test (edit
      features/steps/ or tests/, NEVER a .feature file) so it kills the mutant.
  (b) The rule is NOT in any scenario -> DO NOT invent it and DO NOT change code;
      record a question for the human.

Then write .pipeline/mutant_decision.json as exactly one of:

  {{"action": "strengthened", "questions": []}}
  {{"action": "needs_human", "questions": ["<one question per uncovered mutant>"]}}

Use "needs_human" if any mutant needs a human decision.
"""


# --------------------------------------------------------------------------- #
# Workers: write_tests / run_scenario_tests / code_feature / run_tests /
#          check_survived_mutants / review_survived_mutants
# --------------------------------------------------------------------------- #

@dataclass
class Verdict:
    name: str
    ok: bool          # True = fails with NotImplementedError (what we want in step 2)
    reason: str


def write_tests(feature_files: list[str]) -> None:
    """TEST agent: write step definitions and NotImplementedError stubs."""
    log("Writing tests (test agent).")
    claude(PROMPT_WRITE_TESTS.format(
        autonomy=AUTONOMY, rules=RULES, features=bullets(feature_files)
    ))


def fix_wrong_tests(wrong: list[Verdict]) -> None:
    """TEST agent again: fix the tests that did not reach a stub."""
    listing = "\n".join(f"  - {v.name}: {v.reason}" for v in wrong)
    log(f"Asking the test agent to fix {len(wrong)} wrong test(s).")
    claude(PROMPT_FIX_TESTS.format(autonomy=AUTONOMY, wrong=listing))


def _parse_scenarios(text: str) -> list[tuple[int, str]]:
    """For each scenario in a feature file, return (1-based header line, normalized
    block). A scenario runs from its 'Scenario'/'Scenario Outline' header to the next
    header or EOF. Blank and comment lines are dropped and each line is stripped, so a
    cosmetic edit does not read as a different scenario."""
    starts = ("scenario:", "scenario outline:", "scenario template:")
    lines = text.splitlines()
    heads = [i for i, ln in enumerate(lines) if ln.strip().lower().startswith(starts)]
    blocks: list[tuple[int, str]] = []
    for idx, start in enumerate(heads):
        end = heads[idx + 1] if idx + 1 < len(heads) else len(lines)
        body = [
            ln.strip() for ln in lines[start:end]
            if ln.strip() and not ln.strip().startswith("#")
        ]
        blocks.append((start + 1, "\n".join(body)))
    return blocks


def new_scenario_targets(feature_files: list[str]) -> list[str]:
    """behave targets for the scenarios the latest feature commit actually added or
    changed, as 'path:line'. Only these need to be red-first; scenarios already covered
    by existing code should stay green and are not re-run here. Falls back to the whole
    file when there is no earlier version to compare against, or nothing looks new."""
    feature_commit = git(["log", "-1", "--format=%H", "--", "*.feature"]).strip()
    base = f"{feature_commit}^" if feature_commit and has_parent(feature_commit) else None
    targets: list[str] = []
    for path in feature_files:
        working = REPO / path
        if not working.exists():
            continue
        old_src = _file_at(base, path) if base else None
        if old_src is None:
            targets.append(path)  # brand-new feature file: every scenario is new
            continue
        old_blocks = {block for _, block in _parse_scenarios(old_src)}
        new_lines = [line for line, block in _parse_scenarios(working.read_text())
                     if block not in old_blocks]
        if new_lines:
            targets.extend(f"{path}:{line}" for line in new_lines)
        else:
            targets.append(path)  # nothing detected as new: run the whole file to be safe
    return targets or list(feature_files)


def run_scenario_tests(feature_files: list[str]) -> list[Verdict]:
    """Run behave over the newly added/changed scenarios and classify each one. A
    scenario is OK only if it fails by reaching a NotImplementedError stub."""
    targets = new_scenario_targets(feature_files)
    log("Running behave on the new scenarios: " + ", ".join(targets))
    # Use our own formatter: behave's stock JSON formatter records error_message only
    # for assertion failures, so a NotImplementedError (Status.error) would reach the
    # classifier with no message and be misread as a different error.
    run(
        [*PIPENV, "behave",
         "-f", "behave_json_plus:JSONPlusFormatter", "-o", str(BEHAVE_JSON),
         "--no-summary", *targets],
        env={"PYTHONPATH": str(SCRIPTS_DIR)},
    )
    try:
        data = json.loads(BEHAVE_JSON.read_text())
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise PipelineStop(f"Could not read behave JSON: {exc}") from exc
    return classify_scenarios(data)


def classify_scenarios(behave_data: list) -> list[Verdict]:
    verdicts: list[Verdict] = []
    for feature in behave_data:
        for element in feature.get("elements", []):
            if element.get("type") != "scenario":
                continue
            verdicts.append(_classify_one(element))
    return verdicts


def _classify_one(element: dict) -> Verdict:
    name = element.get("name", "<unnamed>")
    hit_notimpl = other_error = undefined = False
    for step in element.get("steps", []):
        result = step.get("result") or {}
        status = result.get("status")
        if status in ("failed", "error"):
            message = " ".join(result.get("error_message") or [])
            if "NotImplementedError" in message:
                hit_notimpl = True
            else:
                other_error = True
        elif status == "undefined":
            undefined = True
    if other_error:
        return Verdict(name, False, "failed with a non-NotImplementedError error")
    if undefined:
        return Verdict(name, False, "has an undefined (missing) step")
    if hit_notimpl:
        return Verdict(name, True, "reaches NotImplementedError")
    if element.get("status") == "passed":
        return Verdict(name, False, "passed (does not reach the real function)")
    return Verdict(name, False, f"unexpected status: {element.get('status')}")


def code_feature() -> None:
    """CODE agent: fill the function bodies."""
    log("Coding the feature (code agent).")
    claude(PROMPT_CODE_FEATURE.format(autonomy=AUTONOMY, rules=RULES))


def run_tests() -> bool:
    """Run behave + pytest, expecting both to pass. Return True if both are green."""
    rc_behave, _ = run([*PIPENV, "behave"])
    rc_pytest, _ = run([*PIPENV, "pytest", "-q"])
    log(f"behave exit={rc_behave}, pytest exit={rc_pytest}")
    return rc_behave == 0 and rc_pytest == 0


def run_lint() -> None:
    """Run ruff; stop the pipeline if it fails."""
    rc, _ = run([*PIPENV, "ruff", "check", "."])
    if rc != 0:
        raise stop("STOPPED - ruff failed", "ruff reported problems; see .pipeline/run.log.")


def check_survived_mutants(scoped_files: list[str]) -> list[tuple[str, str, str]]:
    """Run mutmut and return living mutants (name, status, file) limited to the files
    this run changed. Clearing `mutants/` first forces a fresh evaluation."""
    if not scoped_files:
        return []
    shutil.rmtree(REPO / "mutants", ignore_errors=True)
    run([*PIPENV, "mutmut", "run"])          # exit code varies; read results explicitly
    _, results = run([*PIPENV, "mutmut", "results"])

    scope = set(scoped_files)
    living: list[tuple[str, str, str]] = []
    for line in results.splitlines():
        line = line.strip()
        if ":" not in line or "__mutmut_" not in line:
            continue
        name, _, status = line.partition(":")
        name, status = name.strip(), status.strip()
        if status in LIVING_MUTANT_STATUSES and _mutant_to_file(name) in scope:
            living.append((name, status, _mutant_to_file(name)))
    return living


def review_survived_mutants(living: list[tuple[str, str, str]]) -> dict:
    """MUTANT agent: strengthen weak tests or record questions. Return its decision."""
    MUTANT_DECISION.unlink(missing_ok=True)
    listing = "\n".join(f"  - {f} :: {name} :: {status}" for name, status, f in living)
    log("Reviewing survived mutants (mutant agent).")
    claude(PROMPT_REVIEW_MUTANTS.format(autonomy=AUTONOMY, rules=RULES, mutants=listing))
    if MUTANT_DECISION.exists():
        try:
            return json.loads(MUTANT_DECISION.read_text())
        except json.JSONDecodeError:
            pass
    return {}


# --------------------------------------------------------------------------- #
# Environment: Postgres, reporting, notification, lock
# --------------------------------------------------------------------------- #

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


_report_written = False


def write_report(status: str, body: str) -> None:
    global _report_written
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    REPORT.write_text(f"# Pipeline report\n\n**Status:** {status}  \n**When:** {stamp}\n\n{body}\n")
    _report_written = True
    log(f"Report written to {REPORT}")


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


def acquire_lock() -> bool:
    if LOCK.exists():
        try:
            os.kill(int(LOCK.read_text().strip()), 0)
            log(f"Another pipeline (pid {LOCK.read_text().strip()}) is running. Exiting.")
            return False
        except (ValueError, ProcessLookupError, PermissionError):
            log("Found a stale lock; taking over.")
    LOCK.write_text(str(os.getpid()))
    return True


def release_lock() -> None:
    LOCK.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def final_report(summary: str, feature_files: list[str], baseline: str) -> None:
    signatures = changed_signatures_since(baseline)
    body = (
        f"{summary}\n\n"
        "## Tests\n"
        f"Scenarios covered from: {', '.join(feature_files)}\n"
        "Step definitions are under `features/steps/`.\n\n"
        "## Function signatures the tests call\n"
        + (bullets(signatures) if signatures else "- (none detected)")
        + "\n\n## Next\nReview the tests, signatures and code, then push yourself. "
        "The pipeline did not push and opened no PR."
    )
    write_report("DONE", body)


def main() -> int:
    PIPELINE_DIR.mkdir(exist_ok=True)
    if os.environ.get("PIPELINE_RUNNING") == "1":
        log("PIPELINE_RUNNING set; refusing to recurse.")
        return 0
    os.environ["PIPELINE_RUNNING"] = "1"
    if not acquire_lock():
        return 0

    baseline = head()  # the scenarios here are the fixed, approved state
    log(f"Pipeline started at commit {baseline[:8]}.")
    try:
        feature_files = feature_files_in_commit(baseline)
        if not feature_files:
            # HEAD is a pipeline commit (resume) or a manual re-run: fall back to the
            # most recent feature-changing commit.
            feature_files = feature_files_in_last_feature_commit()
            if feature_files:
                log("No feature change in HEAD; resuming the most recent feature work.")
        if not feature_files:
            log("No .feature files to work on. Nothing to do.")
            return 0
        log("Feature files:\n  " + "\n  ".join(feature_files))

        ensure_postgres()

        # 1-2. Make sure the scenario tests exist and fail with NotImplementedError.
        #      Checking first means a re-run does not redo the slow test agent when the
        #      tests are already in place.
        tests_commit = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            log(f"Checking the scenario tests (attempt {attempt}/{MAX_ATTEMPTS}).")
            verdicts = run_scenario_tests(feature_files)
            for v in verdicts:
                log(f"  [{'OK ' if v.ok else 'BAD'}] {v.name} - {v.reason}")
            if not verdicts:
                raise PipelineStop("behave reported no scenarios; cannot verify the tests.")
            wrong = [v for v in verdicts if not v.ok]
            if not wrong:
                # The test agent may only add new stubs; it must not rewrite or delete
                # business code that was already implemented. Behave cannot see this
                # (we only run the new scenarios), so enforce it here before committing.
                gutted = existing_code_changed_since(baseline)
                if gutted:
                    raise stop(
                        "STOPPED - the test agent changed existing code",
                        "The test agent may only add new step definitions and new "
                        "NotImplementedError stubs. It modified or removed code that was "
                        "already implemented:\n\n" + bullets(gutted),
                    )
                log("New scenarios fail with NotImplementedError. Committing tests + stubs.")
                tests_commit = commit(
                    "test: add step definitions and NotImplementedError stubs",
                    baseline, ["features", "src", "tests"],
                )
                break
            if attempt == MAX_ATTEMPTS:
                raise stop(
                    "STOPPED - tests could not be verified",
                    "These tests are still wrong after 3 attempts:\n\n"
                    + bullets([f"**{v.name}** - {v.reason}" for v in wrong]),
                )
            # First attempt with missing/wrong tests: write them. Later attempts: fix.
            if attempt == 1:
                write_tests(feature_files)
            else:
                fix_wrong_tests(wrong)

        # 3. Write the code, then run the tests, until behave + pytest pass.
        for attempt in range(1, MAX_ATTEMPTS + 1):
            log(f"Writing the code (attempt {attempt}/{MAX_ATTEMPTS}).")
            code_feature()
            guard_scenarios_unchanged(baseline, "code agent")
            violations = changed_signatures_since(tests_commit)
            if violations:
                raise stop(
                    "STOPPED - a test-facing signature changed",
                    "The code agent changed a function signature the tests use:\n\n"
                    + bullets(violations),
                )
            if run_tests():
                log("behave and pytest are green. Committing code.")
                commit("feat: implement function bodies to pass the scenarios",
                       baseline, ["src", "tests"])
                break
            if attempt == MAX_ATTEMPTS:
                raise stop(
                    "STOPPED - tests still failing after the code agent",
                    "behave and/or pytest still fail after 3 attempts; see .pipeline/run.log.",
                )

        # 4-5. ruff + tests, then mutmut. Let the mutant agent strengthen or ask you.
        summary = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            log(f"Quality checks (attempt {attempt}/{MAX_ATTEMPTS}).")
            run_lint()
            if not run_tests():
                raise stop("STOPPED - behave/pytest failed at the quality check",
                           "See .pipeline/run.log for the output.")
            scoped = changed_src_files(baseline)
            log(f"Running mutmut on the changed files: {scoped or '(none)'}")
            living = check_survived_mutants(scoped)
            if not living:
                summary = f"Checks passed. No mutant survived in: {', '.join(scoped) or '(none)'}."
                break
            for name, status, f in living:
                log(f"  survived: {f} :: {name} :: {status}")
            if attempt == MAX_ATTEMPTS:
                raise stop(
                    "STOPPED - surviving mutants",
                    "Mutants still survive after 3 attempts:\n\n"
                    + bullets([f"`{f}` :: `{name}` :: {status}" for name, status, f in living]),
                )
            decision = review_survived_mutants(living)
            guard_scenarios_unchanged(baseline, "mutant agent")
            if decision.get("action") == "needs_human":
                questions = decision.get("questions") or ["(the agent recorded no question)"]
                raise stop(
                    "STOPPED - needs your decision",
                    "Some surviving mutants point to rules in no scenario. I invented "
                    "nothing. Please answer:\n\n" + bullets(questions)
                    + "\n\nSurviving mutants:\n\n"
                    + bullets([f"`{f}` :: `{name}` :: {status}" for name, status, f in living]),
                )
            commit("test: strengthen tests to kill surviving mutants",
                   baseline, ["features", "tests"])

        final_report(summary, feature_files, baseline)
        log("Pipeline finished successfully.")
        notify("Pipeline finished. Review .pipeline/report.md, then push.")
        return 0
    except PipelineStop as stopped:
        log(f"STOP: {stopped}")
        if not _report_written:  # a raw stop (not via stop()) left no report
            write_report("STOPPED", str(stopped))
        notify(f"Pipeline stopped: {stopped}")
        return 1
    except Exception as exc:  # noqa: BLE001 - last-resort guard for a background run
        log(f"UNEXPECTED ERROR: {exc!r}")
        write_report("STOPPED - unexpected error", f"```\n{exc!r}\n```\nSee .pipeline/run.log.")
        notify("Pipeline crashed; see .pipeline/run.log.")
        return 1
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
