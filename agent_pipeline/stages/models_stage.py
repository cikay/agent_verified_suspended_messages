"""Stage 1: check that the existing tables and fields are enough for the new scenarios."""

from __future__ import annotations

import re

from ..agents import claude_decision
from ..checks import ScenarioResult, find_missing_tests
from ..config import PipelineStop
from ..guards import changed_paths, snapshot_files
from ..shell import bullets, head, step
from .base import Stage

PROMPT_CHECK_MODELS = """\
You run headless (claude -p): no human can answer you. Do NOT ask questions.
You are the MODELS agent in an automated pipeline. Work only in this repository.

Before writing tests, check whether the scenarios can be built with the
existing tables and fields. If not, change nothing and stop. Report which
scenario needs which missing information.

These are the scenarios to check (feature file:line, and the first missing step):
{missing}

The tables and fields are in src/infrastructure/db/models/ and migrations/versions/.
Another agent writes the tests later. You only check: never create, edit or delete a
file, and never commit.

Your answer has two fields:
- "state": exactly one of
  - "buildable": the existing tables and fields are enough for every scenario.
  - "missing_models": at least one scenario needs a new table. Use this also when other
    scenarios only need new fields.
  - "missing_fields": no new table is needed, but an existing table needs a new field.
- "missing": empty for "buildable". Else one entry per missing model, and one per missing
  field of an existing model:
  - "model": the model name without "Model", for example "User".
  - "is_new": true if the model does not exist yet, false if it only needs a new field.
  - "fields": the missing field names only, no types and no explanation.
  - "scenarios": the names of ALL scenarios that need it. Name a Scenario Outline once,
    without its example number.
"""

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "state": {"type": "string", "enum": ["buildable", "missing_models", "missing_fields"]},
        "missing": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "model": {"type": "string"},
                    "is_new": {"type": "boolean"},
                    "fields": {"type": "array", "items": {"type": "string"}},
                    "scenarios": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["model", "is_new", "fields", "scenarios"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["state", "missing"],
    "additionalProperties": False,
}

# Why the pipeline stops, and what you must do, for each state that is not buildable.
STOP_TEXTS = {
    "missing_models": ("the scenarios need new models", "Add the models and a migration"),
    "missing_fields": (
        "the existing models need new fields", "Add the fields to the models and a migration"
    ),
}


def describe_missing(missing: list[dict]) -> str:
    """List the scenarios under the model or field they need, new models first."""
    groups: dict[tuple, tuple[dict, dict]] = {}  # the inner dicts are used as ordered sets
    for item in missing:
        # A new model is one group, also when the agent lists its fields one by one.
        key = (item["model"], None if item["is_new"] else tuple(item["fields"]))
        fields, scenarios = groups.setdefault(key, ({}, {}))
        fields.update(dict.fromkeys(item["fields"]))
        # behave names each example "Name -- @1.2 ..."; show the scenario only once.
        names = (re.sub(r" -- @\d+\.\d+.*", "", name) for name in item["scenarios"])
        scenarios.update(dict.fromkeys(names))

    texts = []
    for (model, old_fields), (fields, scenarios) in sorted(
        groups.items(), key=lambda group: group[0][1] is not None
    ):
        names = ", ".join(fields)
        if old_fields is None:
            title = f"The following need a new {model} model" + (f" ({names})" if names else "")
        else:
            title = f"The following need a new field in the {model} model ({names})"
        texts.append("\n".join([f"{title}:", *(f"  - {name}" for name in scenarios)]))
    return "\n\n".join(texts)


class ModelsStage(Stage):
    title = "Models"

    def execute(self) -> None:
        """Let the models agent check the scenarios that have no tests yet. Stop the
        pipeline if they need a table or field that does not exist. This stage never
        commits."""
        step("Running scenarios to find new ones")
        new = find_missing_tests(self.feature)
        if not new:
            step("No new scenario to check. Moving to the next stage")
            return

        step(f"{len(new)} new scenario(s). Calling the models agent to check the tables and fields")
        before = snapshot_files()
        decision = self.check_models(new)
        if head() != self.baseline:
            raise PipelineStop(
                "the models agent made a commit",
                f"It may only check. Review the commits after {self.baseline[:7]}.",
            )
        changed = changed_paths(before, snapshot_files())
        if changed:
            raise PipelineStop(
                "the models agent changed files",
                "It may only check, not change anything. Review these files:\n\n"
                + bullets(changed),
            )

        state, missing = decision.get("state"), decision.get("missing")
        if state in STOP_TEXTS:
            reason, to_do = STOP_TEXTS[state]
            raise PipelineStop(
                reason,
                (describe_missing(missing) if missing else "The agent did not say what is missing.")
                + f"\n\n{to_do}, commit them, then run the pipeline again:\n"
                f"pipenv run pipeline {self.feature}",
            )
        if state != "buildable" or missing:  # no clear yes: do not go on
            raise PipelineStop(
                "the models agent gave no clear decision", f"Its answer: {decision or 'none'}"
            )
        step("The existing tables and fields are enough. Moving to the next stage")

    def check_models(self, new: list[ScenarioResult]) -> dict:
        """MODELS agent: compare the scenarios with the models. Return its decision."""
        listing = bullets([str(r) for r in new])
        return claude_decision(PROMPT_CHECK_MODELS.format(missing=listing), DECISION_SCHEMA)
