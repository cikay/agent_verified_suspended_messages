"""Run the tests (behave and pytest) and say what each result means."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum

from .config import BEHAVE_JSON, PIPENV, REPO, PipelineStop
from .shell import OUTPUT_LIMIT, run


class Status(StrEnum):
    MISSING = "MISSING"      # a step has no definition: the test agent must write it
    NOT_CODED = "NOT CODED"  # reaches a NotImplementedError stub: the test is ready
    PASSED = "PASSED"
    FAILED = "FAILED"        # any other error


@dataclass
class ScenarioResult:
    name: str
    location: str  # "features/pool.feature:12"
    status: Status
    reason: str = ""

    @property
    def file(self) -> str:
        return self.location.rpartition(":")[0]

    def __str__(self) -> str:
        text = f"{self.name} ({self.location})"
        return f"{text} - {self.reason}" if self.reason else text


def run_scenario_tests() -> list[ScenarioResult]:
    """Run behave on every scenario and return the results."""
    BEHAVE_JSON.unlink(missing_ok=True)  # never read the result of an older run
    # Our own formatter: see behave_json_plus.py for what the stock one leaves out.
    _, output = run(
        [*PIPENV, "behave",
         "-f", "agent_pipeline.behave_json_plus:JSONPlusFormatter", "-o", str(BEHAVE_JSON),
         "--no-summary"],
        env={"PYTHONPATH": str(REPO)},
    )
    try:
        data = json.loads(BEHAVE_JSON.read_text())
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise PipelineStop(
            "could not read the behave result", f"{exc}\n\n{output[-OUTPUT_LIMIT:]}"
        ) from exc
    results = classify_scenarios(data)
    if not results:
        raise PipelineStop(
            "behave ran no scenario; cannot check the tests", output[-OUTPUT_LIMIT:]
        )
    return results


def classify_scenarios(behave_data: list) -> list[ScenarioResult]:
    return [
        _classify_one(element)
        for feature in behave_data
        for element in feature.get("elements", [])
        if element.get("type") == "scenario" and element.get("status") != "skipped"
    ]


def _error_line(error_message: str | list[str]) -> str:
    """The one line of a behave error that says what went wrong. behave gives a string
    for a one-line message and a list of lines for a traceback."""
    lines = [error_message] if isinstance(error_message, str) else error_message
    lines = [ln for ln in lines if ln.strip() and not ln.startswith((" ", "Traceback"))]
    errors = [ln for ln in lines if "Error" in ln.split(":")[0] or ln.startswith("ASSERT")]
    return (errors or lines or ["(no error text)"])[-1].strip()[:300]


def _classify_one(element: dict) -> ScenarioResult:
    missing = not_coded = failed = ""
    for step in element.get("steps", []):
        result = step.get("result") or {}
        step_text = f'"{step.get("keyword", "").strip()} {step.get("name", "")}"'
        if result.get("status") == "undefined":
            missing = missing or f"undefined (missing) step: {step_text}"
        elif result.get("status") in ("failed", "error"):
            message = result.get("error_message") or []
            if "NotImplementedError" in "".join(message):
                not_coded = f"{step_text} reaches NotImplementedError"
            else:
                failed = f"{step_text} failed with: {_error_line(message)}"

    if missing:  # first: without the step there is no complete test to judge
        status, reason = Status.MISSING, missing
    elif failed:
        status, reason = Status.FAILED, failed
    elif not_coded:
        status, reason = Status.NOT_CODED, not_coded
    elif element.get("status") == "passed":
        status, reason = Status.PASSED, ""
    else:
        status, reason = Status.FAILED, f"unexpected behave status: {element.get('status')}"
    name = element.get("name") or "<unnamed>"
    return ScenarioResult(name.strip(), element.get("location", ""), status, reason)


def find_missing_tests(feature: str) -> list[ScenarioResult]:
    """The scenarios of `feature` that have at least one step with no definition."""
    return [r for r in run_scenario_tests() if r.file == feature and r.status == Status.MISSING]


def run_tests(feature: str) -> list[str]:
    """Run every behave scenario and pytest. Return what failed; empty = all passed.
    Scenarios of other feature files that are not built yet are not a failure: this run
    only builds `feature`. If they were built before, they must still pass."""
    not_built = (Status.MISSING, Status.NOT_CODED)
    failures = [
        f"[{r.status}] {r}" for r in run_scenario_tests()
        if r.status != Status.PASSED and (r.file == feature or r.status not in not_built)
    ]
    code, output = run([*PIPENV, "pytest", "-q"])
    if code != 0:
        failures.append("pytest failed. The end of its output:\n" + output[-OUTPUT_LIMIT:])
    return failures
