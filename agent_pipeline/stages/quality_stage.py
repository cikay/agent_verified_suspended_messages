"""Stage 3: ruff, the full test suite and mutation tests."""

from __future__ import annotations

import json
import shutil

from ..agents import AUTONOMY, RULES, claude
from ..checks import run_tests
from ..config import (
    LIVING_MUTANT_STATUSES,
    MAX_ATTEMPTS,
    MUTANT_DECISION,
    PIPENV,
    REPO,
    PipelineStop,
)
from ..guards import commit, guard_scenarios_unchanged
from ..shell import bullets, git, log, run
from .base import Stage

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


def _mutant_to_file(mutant_name: str) -> str:
    # "infrastructure.db.session.x_get_session__mutmut_1" -> "src/infrastructure/db/session.py"
    module = mutant_name.split(".x_")[0]
    return "src/" + module.replace(".", "/") + ".py"


class QualityStage(Stage):
    title = "quality checks"

    def execute(self) -> str:
        """Run ruff + tests, then mutmut. Let the mutant agent strengthen weak tests, or stop
        and ask the user."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            log(f"Quality attempt {attempt}/{MAX_ATTEMPTS}. Running ruff.")
            self.run_lint()
            failures = run_tests()
            if failures:
                raise PipelineStop("tests failed at the quality check", bullets(failures))
            scoped = self.changed_src_files()
            log("Running mutmut: it breaks the code on purpose and checks that a test fails. "
                f"Changed files: {', '.join(scoped) or '(none)'}")
            living = self.check_survived_mutants(scoped)
            if not living:
                log("No mutant survived. The tests are strong enough.")
                files = ", ".join(scoped) or "(none)"
                return f"Quality: checks passed. No mutant survived in: {files}."
            log(f"{len(living)} mutant(s) survived, so no test noticed the change:")
            for name, status, f in living:
                log(f"  {f} :: {name} :: {status}")
            survivors = bullets([f"{f} :: {name} :: {status}" for name, status, f in living])
            if attempt == MAX_ATTEMPTS:
                raise PipelineStop(
                    "surviving mutants",
                    "Mutants still survive after 3 attempts:\n\n" + survivors,
                )
            decision = self.review_survived_mutants(living)
            guard_scenarios_unchanged(self.baseline, "mutant agent")
            if decision.get("action") == "needs_human":
                questions = decision.get("questions") or ["(the agent recorded no question)"]
                raise PipelineStop(
                    "needs your decision",
                    "Some surviving mutants point to rules in no scenario. I invented "
                    "nothing. Please answer:\n\n" + bullets(questions)
                    + "\n\nSurviving mutants:\n\n" + survivors,
                )
            log("The mutant agent finished. Committing the stronger tests, then checking again.")
            commit("test: strengthen tests to kill surviving mutants",
                   self.baseline, ["features", "tests"])

    def run_lint(self) -> None:
        """Run ruff; stop the pipeline if it fails."""
        rc, _ = run([*PIPENV, "ruff", "check", "."])
        if rc != 0:
            raise PipelineStop("ruff failed", "ruff reported problems; see the output above.")

    def changed_src_files(self) -> list[str]:
        """Source files this run changed, so mutmut only judges what this run produced."""
        files = set()
        for line in git(["diff", "--name-only", self.baseline, "--", "src"]).splitlines():
            if line.endswith(".py"):
                files.add(line)
        for line in git(["ls-files", "--others", "--exclude-standard", "src"]).splitlines():
            if line.endswith(".py"):
                files.add(line)
        return sorted(files)

    def check_survived_mutants(self, scoped_files: list[str]) -> list[tuple[str, str, str]]:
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

    def review_survived_mutants(self, living: list[tuple[str, str, str]]) -> dict:
        """MUTANT agent: strengthen weak tests or record questions. Return its decision."""
        MUTANT_DECISION.unlink(missing_ok=True)
        listing = "\n".join(f"  - {f} :: {name} :: {status}" for name, status, f in living)
        log("Passing them to the mutant agent: strengthen the test, or ask you a question.")
        claude(PROMPT_REVIEW_MUTANTS.format(autonomy=AUTONOMY, rules=RULES, mutants=listing))
        if MUTANT_DECISION.exists():
            try:
                return json.loads(MUTANT_DECISION.read_text())
            except json.JSONDecodeError:
                pass
        return {}
