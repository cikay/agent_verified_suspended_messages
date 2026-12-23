"""Hard rules the agents cannot bypass, and the only function that commits."""

from __future__ import annotations

import ast

from .config import REPO, PipelineStop
from .shell import bullets, file_at, git, head, log, run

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
        raise PipelineStop(
            "a .feature scenario changed",
            f"The {who} changed scenario files, so nothing was committed:\n\n"
            + bullets(changed),
        )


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


def changed_signatures_since(tests_commit: str) -> list[str]:
    """Functions under src/ whose signature changed or disappeared since the tests
    were committed. Added functions are allowed."""
    violations: list[str] = []
    tracked = git(["ls-tree", "-r", "--name-only", tests_commit, "--", "src"])
    for path in tracked.splitlines():
        if not path.endswith(".py"):
            continue
        old_src = file_at(tests_commit, path)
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
        old_src = file_at(baseline, path)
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
        raise PipelineStop("a .feature file was staged", bullets(staged_features))

    if not git(["diff", "--cached", "--name-only"]).strip():
        log("Nothing to commit.")
        return head()
    run(["git", "commit", "--no-verify", "-m", message], check=True)
    log(f"Committed {head()[:8]}: {message}")
    return head()
