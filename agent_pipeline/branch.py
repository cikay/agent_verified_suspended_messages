"""The git branch the pipeline works on: {feature file name}_{datetime}_agent-pipeline."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import PurePosixPath

from .config import PipelineStop
from .shell import bullets, git, log, run

SUFFIX = "agent-pipeline"


def guard_only_feature_changed(feature: str) -> None:
    """Stop the pipeline if there is any uncommitted change outside `feature`."""
    status = git(["status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"])
    paths = [entry[3:] for entry in status.split("\0") if entry]  # "XY path"
    others = [path for path in paths if path != feature]
    if others:
        raise PipelineStop(
            "there are other uncommitted changes",
            f"Only {feature} may have uncommitted changes. Commit, stash or discard these "
            "files, then run the pipeline again:\n\n" + bullets(others),
        )


def use_feature_branch(feature: str, now: datetime) -> str:
    """Create a branch for `feature` and switch to it. If you are on a branch of this
    feature already, for example after a stopped run, stay on it. Return the commit
    where the branch started."""
    name = PurePosixPath(feature).stem
    current = git(["branch", "--show-current"]).strip()
    if re.fullmatch(rf"{re.escape(name)}_\d{{8}}_\d{{6}}_{SUFFIX}", current):
        log(f"Continuing on branch {current}")
        return _branch_start(current)

    branch = f"{name}_{now:%Y%m%d_%H%M%S}_{SUFFIX}"
    run(["git", "switch", "-c", branch], check=True)
    start = git(["rev-parse", "HEAD"]).strip()
    # Remember the start in .git/config; git deletes this entry together with the branch.
    run(["git", "config", _start_key(branch), start], check=True)
    log(f"Created branch {branch}")
    return start


def _start_key(branch: str) -> str:
    return f"branch.{branch}.pipelineStart"


def _branch_start(branch: str) -> str:
    # The saved commit is not in a fresh clone. There, the branch starts where it left main.
    saved = git(["config", "--get", _start_key(branch)]).strip()
    start = git(["merge-base", saved or "main", "HEAD"]).strip()
    if not start:
        raise PipelineStop(f"could not find where the branch {branch} started")
    return start
