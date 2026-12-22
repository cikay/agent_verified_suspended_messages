"""Paths and settings shared by every pipeline module."""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO / ".pipeline"
LOCK = PIPELINE_DIR / "pipeline.lock"
BEHAVE_JSON = PIPELINE_DIR / "behave.json"
MUTANT_DECISION = PIPELINE_DIR / "mutant_decision.json"

MAX_ATTEMPTS = 3
PIPENV = ["pipenv", "run"]

# A mutant with one of these statuses lived through the tests: a test weakness.
LIVING_MUTANT_STATUSES = {"survived", "no tests"}


class PipelineStop(Exception):
    """Raised to stop the pipeline early. main() prints the reason and the details."""

    def __init__(self, reason: str, details: str = "") -> None:
        super().__init__(reason)
        self.details = details
