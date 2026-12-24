"""Hard rules the agents cannot bypass, and the only functions that commit."""

from __future__ import annotations

import ast
import hashlib

from .config import REPO, PipelineStop
from .shell import bullets, file_at, git, run

# --------------------------------------------------------------------------- #
# Feature-file safety (the scenarios are the user's; agents never change them)
# --------------------------------------------------------------------------- #

def snapshot_scenarios() -> dict[str, str]:
    """The content hash of every *.feature file, committed or not."""
    return {path: digest for path, digest in snapshot_files().items() if path.endswith(".feature")}


def guard_scenarios_unchanged(scenarios: dict[str, str], who: str) -> None:
    """Stop the pipeline if any scenario file changed since the `scenarios` snapshot."""
    changed = changed_paths(scenarios, snapshot_scenarios())
    if changed:
        raise PipelineStop(
            "a .feature scenario changed",
            f"The {who} changed scenario files, so nothing was committed:\n\n"
            + bullets(changed),
        )


# --------------------------------------------------------------------------- #
# Read-only safety (the models agent must not change any file)
# --------------------------------------------------------------------------- #

def snapshot_files() -> dict[str, str]:
    """Map every file git does not ignore -> a hash of its content. Unlike a git diff,
    this also works when you have uncommitted changes of your own."""
    listed = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"])
    return {
        path: hashlib.sha256((REPO / path).read_bytes()).hexdigest()
        for path in listed.split("\0")
        if path and (REPO / path).is_file()
    }


def changed_paths(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Files added, changed or deleted between two snapshots."""
    return sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))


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
# The only two functions that commit
# --------------------------------------------------------------------------- #

def commit(message: str, scenarios: dict[str, str], paths: list[str]) -> None:
    """Commit what changed in `paths`, but only after proving no scenario file changed.
    Your .feature files are left out: commit_feature() commits yours at the end."""
    guard_scenarios_unchanged(scenarios, "pipeline")
    _commit_only(message, [*paths, ":(exclude)*.feature"])


def commit_feature(feature: str, scenarios: dict[str, str]) -> bool:
    """Commit the feature file of this run. False if it was committed already."""
    guard_scenarios_unchanged(scenarios, "pipeline")
    verb = "add" if file_at("HEAD", feature) is None else "update"
    return _commit_only(f"feat: {verb} scenarios in {feature}", [feature])


def _commit_only(message: str, pathspecs: list[str]) -> bool:
    """Commit the changes in `pathspecs`. Other files you staged stay staged and are not
    in the commit. Return False if there was nothing to commit."""
    run(["git", "add", "--", *pathspecs], check=True)
    staged = git(["diff", "--cached", "--name-only", "--no-renames", "-z", "--", *pathspecs])
    files = [path for path in staged.split("\0") if path]
    if not files:
        return False
    run(["git", "commit", "--no-verify", "-m", message, "--only", "--", *files], check=True)
    return True
