"""Stage 3: fill the function bodies until behave and pytest pass."""

from __future__ import annotations

from ..agents import AUTONOMY, RULES, claude
from ..checks import run_tests
from ..config import MAX_ATTEMPTS, PipelineStop
from ..guards import changed_signatures_since, commit, guard_scenarios_unchanged
from ..shell import bullets, head, step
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
- Build only the tests listed above. Scenarios of other .feature files that have a missing
  step or reach a stub are not your job; they may stay red.
- Do NOT change any function signature the tests call. You may add new helpers.
- Keep money/pool as Decimal/NUMERIC, use the controllable clock, and make
  "take from pool + lower quota" a single atomic DB operation.

Run behave and pytest yourself until every test listed above passes
and no other test is newly broken before you stop.
"""

COMMIT_MESSAGE = "feat: implement function bodies to pass the scenarios"


class CodeStage(Stage):
    title = "Code"

    def execute(self) -> None:
        """Let the code agent work until behave + pytest pass, then commit the code."""
        step("Running all tests to find missing code")
        failures = run_tests(self.feature)
        if not failures:
            step("All tests pass already. Moving to the next stage")
            return

        tests_commit = head()  # the tests stage has just committed
        for attempt in range(1, MAX_ATTEMPTS + 1):
            step(f"{len(failures)} check(s) do not pass. Calling the code agent "
                 f"(attempt {attempt}/{MAX_ATTEMPTS})")
            self.code_feature(failures)
            guard_scenarios_unchanged(self.scenarios, "code agent")
            self.guard_signatures_unchanged(tests_commit)
            step("Code is written. Running all tests")
            failures = run_tests(self.feature)
            if not failures:
                commit(COMMIT_MESSAGE, self.scenarios, ["src", "tests"])
                step("All tests pass. Moving to the next stage")
                return

        raise PipelineStop(
            "tests still failing after the code agent",
            f"These still fail after {MAX_ATTEMPTS} attempts:\n\n" + bullets(failures),
        )

    def code_feature(self, failures: list[str]) -> None:
        """CODE agent: write the code that makes the failing tests pass."""
        listing = bullets(failures)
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
