"""Local feature-driven agent pipeline.

The git post-commit hook starts this when a commit adds to a features/*.feature file.
It drives two separate headless Claude Code agents:

    write_tests   -> behave steps + stub functions (body: raise NotImplementedError)
    code_feature  -> fills the function bodies

and gates them with real checks (ruff, behave, pytest, mutmut on a real Postgres).

main() runs three stages (see stages/):

    1. TestsStage runs behave on all scenarios. The ones with a missing step go to the
       test agent, until they fail with NotImplementedError; commit the tests + stubs.
    2. CodeStage gives everything that does not pass to the code agent, until behave +
       pytest pass; commit the code. If all pass already, no agent runs.
    3. QualityStage runs ruff, the tests and mutmut; the mutant agent strengthens weak
       tests, or the pipeline stops and asks you.

Hard rules enforced here, not merely asked of the agents:
  * No commit happens if a *.feature scenario file changed since the start.
  * The test agent may only ADD step definitions and stubs; it may not rewrite or
    delete business code that was already implemented.
  * The code agent may not change a function signature the tests call.
  * The pipeline never pushes and never opens a PR.

Every tool runs through `pipenv run`. Output goes to stdout. The hook shows
it in the terminal and saves a copy in .pipeline/run.log.
"""

from __future__ import annotations

import os
import sys

from .config import LOCK, PIPELINE_DIR, REPO, PipelineStop
from .shell import bullets, ensure_postgres, head, log, notify
from .stages import CodeStage, QualityStage, TestsStage

STAGES = [TestsStage, CodeStage, QualityStage]  # the order they run in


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
        if not any((REPO / "features").rglob("*.feature")):
            log("The project has no .feature file. Nothing to do.")
            return 0

        ensure_postgres()

        summaries = []
        for number, stage_class in enumerate(STAGES, start=1):
            log(f"===== Stage {number}/{len(STAGES)}: {stage_class.title} =====")
            summaries.append(stage_class(baseline).execute())

        log("Pipeline finished successfully.\n\n" + bullets(summaries)
            + "\n\nReview the commits, then push yourself. Nothing was pushed.\n")
        notify("Pipeline finished. Review the commits, then push.")
        return 0
    except PipelineStop as stopped:
        log(f"STOPPED: {stopped}\n\n{stopped.details}\n")
        notify(f"Pipeline stopped: {stopped}")
        return 1
    except Exception as exc:  # noqa: BLE001 - last-resort guard for a background run
        log(f"UNEXPECTED ERROR: {exc!r}")
        notify("Pipeline crashed; see .pipeline/run.log.")
        return 1
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
