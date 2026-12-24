"""Local feature-driven agent pipeline.

You start it by hand for one feature file, which may be committed or not:

    pipenv run pipeline features/pool.feature

It drives separate headless Claude Code agents:

    check_models  -> says if the existing tables and fields are enough (changes nothing)
    write_tests   -> behave steps + stub functions (body: raise NotImplementedError)
    code_feature  -> fills the function bodies

and gates them with real checks (ruff, behave, pytest, mutmut on a real Postgres).

main() stops at once if any file other than the feature file has uncommitted changes. It
creates the branch {feature file name}_{datetime}_agent-pipeline, or stays on the current
branch if it is already such a branch for this feature file. Then it runs four stages
(see stages/) and commits the feature file:

    1. ModelsStage gives the scenarios with a missing step to the models agent. If they
       need a table or field that does not exist, the pipeline stops and tells you.
    2. TestsStage gives the scenarios with a missing step to the test agent,
       until they fail with NotImplementedError; commit the tests + stubs.
    3. CodeStage gives everything that does not pass to the code agent, until behave +
       pytest pass; commit the code. If all pass already, no agent runs.
    4. QualityStage runs ruff, the tests, and mutmut on all code changed in the
       branch; the mutant agent strengthens weak tests, or the pipeline stops and asks you.

Hard rules enforced here, not merely asked of the agents:
  * No commit happens if a *.feature scenario file changed since the start.
  * The models agent may not change any file.
  * The test agent may only ADD step definitions and stubs; it may not rewrite or
    delete business code that was already implemented.
  * The code agent may not change a function signature the tests call.
  * The pipeline never pushes and never opens a PR.

Every tool runs through `pipenv run`. The terminal shows only short steps;
if the pipeline stops, it also shows why. No log file is written.
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from .branch import guard_only_feature_changed, use_feature_branch
from .config import LOCK, PIPELINE_DIR, REPO, PipelineStop
from .guards import commit_feature, snapshot_scenarios
from .shell import ensure_postgres, head, log, notify
from .stages import CodeStage, ModelsStage, QualityStage, Run, TestsStage

STAGES = [ModelsStage, TestsStage, CodeStage, QualityStage]  # the order they run in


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


def feature_path(arg: str) -> str:
    """Check the command line argument. Return the path as behave and git write it."""
    path = Path(arg).resolve()
    if path.suffix != ".feature" or not path.is_file():
        raise argparse.ArgumentTypeError(f"{arg} is not an existing .feature file")
    if not path.is_relative_to(REPO / "features"):
        raise argparse.ArgumentTypeError(f"{arg} is not in the features/ folder")
    return path.relative_to(REPO).as_posix()


def main() -> int:
    parser = argparse.ArgumentParser(prog="pipenv run pipeline", description="Build a feature.")
    parser.add_argument("feature", type=feature_path, help="for example features/pool.feature")
    feature = parser.parse_args().feature

    PIPELINE_DIR.mkdir(exist_ok=True)
    if not acquire_lock():
        return 1

    try:
        guard_only_feature_changed(feature)
        ensure_postgres()
        this_run = Run(
            feature,
            baseline=head(),
            branch_start=use_feature_branch(feature, datetime.now()),
            scenarios=snapshot_scenarios(),  # as they are now: the fixed, approved state
        )

        for number, stage_class in enumerate(STAGES, start=1):
            log(f"Stage {number}/{len(STAGES)}: {stage_class.title}")
            stage_class(this_run).execute()

        if commit_feature(feature, this_run.scenarios):
            log(f"Committed {feature}")
        log("Pipeline finished. Review the commits, then push")
        notify("Pipeline finished. Review the commits, then push.")
        return 0
    except PipelineStop as stopped:
        log(f"\nSTOPPED: {stopped}\n\n{stopped.details}".rstrip())
        notify(f"Pipeline stopped: {stopped}")
        return 1
    except KeyboardInterrupt:
        log("\nSTOPPED: you pressed Ctrl+C")
        return 1
    except Exception:  # last-resort guard: show the whole error, there is no log file
        log(f"\nUNEXPECTED ERROR:\n{traceback.format_exc()}")
        notify("Pipeline crashed; see the terminal.")
        return 1
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
