"""Stage 2: fill the function bodies until behave and pytest pass."""

from __future__ import annotations

from ..agents import AUTONOMY, RULES, claude
from ..checks import run_tests
from ..config import MAX_ATTEMPTS, PipelineStop
from ..guards import changed_signatures_since, commit, guard_scenarios_unchanged
from ..shell import bullets, head, log
from .base import Stage

PROMPT_CODE_FEATURE = """\
{autonomy}
You are the CODE agent. Another agent already wrote the tests and stub functions.
Work only in this repository.

{rules}

These tests do not pass yet:
{failures}

Your job: write the code so that BOTH `pipenv run behave` and `pipenv run pytest` pass
against the real PostgreSQL. Create new modules under src/ as needed.
- "NOT CODED": the test reaches a `raise NotImplementedError` stub. Replace every such
  stub with a real body.
- "FAILED": the test runs but the existing code does not do what the scenario says.
  Change that code to match the scenario.

Hard limits:
- Do NOT change anything under features/ (neither .feature scenarios nor step files).
- Do NOT change any function signature the tests call. You may add new helpers.
- Keep money/pool as Decimal/NUMERIC, use the controllable clock, and make
  "take from pool + lower quota" a single atomic DB operation.

Run behave and pytest yourself until both are green before you stop.
"""

COMMIT_MESSAGE = "feat: implement function bodies to pass the scenarios"


class CodeStage(Stage):
    title = "feature code"

    def execute(self) -> str:
        """Let the code agent work until behave + pytest pass, then commit the code."""
        failures = run_tests()
        if not failures:
            log("The code is already complete. The code agent is not needed.")
            # Saves finished code an earlier, stopped run left behind.
            commit(COMMIT_MESSAGE, self.baseline, ["src", "tests"])
            return "Code: all tests passed already, nothing to write."

        tests_commit = head()  # the tests stage has just committed
        for attempt in range(1, MAX_ATTEMPTS + 1):
            log(f"Code attempt {attempt}/{MAX_ATTEMPTS}.")
            self.code_feature(failures)
            guard_scenarios_unchanged(self.baseline, "code agent")
            self.guard_signatures_unchanged(tests_commit)
            log("The code agent finished. Scenarios and signatures are unchanged.")
            failures = run_tests()
            if not failures:
                log("Committing the code.")
                sha = commit(COMMIT_MESSAGE, self.baseline, ["src", "tests"])
                return f"Code: behave and pytest pass (commit {sha[:8]})."

        raise PipelineStop(
            "tests still failing after the code agent",
            f"These still fail after {MAX_ATTEMPTS} attempts:\n\n" + bullets(failures),
        )

    def code_feature(self, failures: list[str]) -> None:
        """CODE agent: write the code that makes the failing tests pass."""
        listing = bullets(failures)
        log(f"Passing these to the code agent to write the code:\n{listing}")
        claude(PROMPT_CODE_FEATURE.format(autonomy=AUTONOMY, rules=RULES, failures=listing))

    def guard_signatures_unchanged(self, tests_commit: str) -> None:
        """Stop the pipeline if the code agent changed a signature the tests call."""
        violations = changed_signatures_since(tests_commit)
        if violations:
            raise PipelineStop(
                "a test-facing signature changed",
                "The code agent changed a function signature the tests use:\n\n"
                + bullets(violations),
            )
