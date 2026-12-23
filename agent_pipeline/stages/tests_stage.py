"""Stage 1: scenario tests that fail with NotImplementedError."""

from __future__ import annotations

from ..agents import AUTONOMY, RULES, claude
from ..checks import ScenarioResult, Status, run_scenario_tests
from ..config import MAX_ATTEMPTS, PipelineStop
from ..guards import commit, existing_code_changed_since
from ..shell import bullets, log
from .base import Stage

PROMPT_WRITE_TESTS = """\
{autonomy}
You are the TEST agent in an automated pipeline. Work only in this repository.

{rules}

These scenarios have at least one step with no definition yet (feature file:line, and
the first missing step):
{missing}

This feature may already be partly implemented. You are ADDING coverage for these
scenarios only. You MUST NOT disturb code that already works.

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


class TestsStage(Stage):
    title = "scenario tests"

    def execute(self) -> str:
        """Let the test agent write the missing tests and fix them until each one fails
        with NotImplementedError, then commit. Other scenarios are not its job: they pass
        already, or their code is what must change."""
        missing = [r for r in run_scenario_tests() if r.status == Status.MISSING]
        if not missing:
            log("No scenario is missing a test. The test agent is not needed.")
            # Saves step files an earlier, stopped run left behind.
            commit("test: add step definitions", self.baseline, ["features"])
            return "Tests: no scenario was missing a test."

        self.write_tests(missing)
        log("The test agent finished writing. Running the tests again to check them.")
        wrong = self.find_wrong_tests(missing)

        for attempt in range(1, MAX_ATTEMPTS + 1):
            if not wrong:
                break
            log(f"Some new tests are not correct yet. Fix attempt {attempt}/{MAX_ATTEMPTS}.")
            self.fix_wrong_tests(wrong)
            log("The test agent finished fixing. Running the tests again to check them.")
            wrong = self.find_wrong_tests(missing)

        if wrong:
            raise PipelineStop(
                "tests could not be verified",
                f"These tests are still wrong after {MAX_ATTEMPTS} fix attempts:\n\n"
                + bullets([str(r) for r in wrong]),
            )

        self.guard_existing_code_unchanged()
        log("All new tests are ready: they fail with NotImplementedError. Committing them.")
        sha = commit(
            "test: add step definitions and NotImplementedError stubs",
            self.baseline, ["features", "src", "tests"],
        )
        return f"Tests: {len(missing)} new scenario test(s) written (commit {sha[:8]})."

    def find_wrong_tests(self, new: list[ScenarioResult]) -> list[ScenarioResult]:
        """Run behave and return the new tests that do not fail with NotImplementedError.
        A new test that passes is wrong too: its code is not written yet."""
        new_locations = {r.location for r in new}
        wrong = [r for r in run_scenario_tests()
                 if r.location in new_locations and r.status != Status.NOT_CODED]
        for result in wrong:
            if result.status == Status.PASSED:
                result.reason = "passed, but it must first fail with NotImplementedError"
        return wrong

    def write_tests(self, missing: list[ScenarioResult]) -> None:
        """TEST agent: write step definitions and stubs for the missing scenarios."""
        listing = bullets([str(r) for r in missing])
        log(f"{len(missing)} scenario(s) have no complete test. Passing them to the test "
            f"agent to write:\n{listing}")
        claude(PROMPT_WRITE_TESTS.format(autonomy=AUTONOMY, rules=RULES, missing=listing))

    def fix_wrong_tests(self, wrong: list[ScenarioResult]) -> None:
        """TEST agent again: fix the tests that did not reach a stub."""
        listing = bullets([str(r) for r in wrong])
        log(f"Passing {len(wrong)} test(s) to the test agent to fix:\n{listing}")
        claude(PROMPT_FIX_TESTS.format(autonomy=AUTONOMY, wrong=listing))

    def guard_existing_code_unchanged(self) -> None:
        """Stop the pipeline if the test agent changed code that was already implemented.
        Behave cannot see this, because it only sees behaviour."""
        changed = existing_code_changed_since(self.baseline)
        if changed:
            raise PipelineStop(
                "the test agent changed existing code",
                "The test agent may only add new step definitions and new "
                "NotImplementedError stubs. It modified or removed code that was "
                "already implemented:\n\n" + bullets(changed),
            )
