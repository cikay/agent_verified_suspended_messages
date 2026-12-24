"""The interface every pipeline stage implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class Run:
    """What every stage must know about this pipeline run."""

    feature: str               # the feature file to build: "features/pool.feature"
    baseline: str              # the commit the pipeline started from
    branch_start: str          # the commit the feature branch started from
    scenarios: dict[str, str]  # snapshot of all .feature files at the start


class Stage(ABC):
    title: str  # shown in the log when the stage starts

    def __init__(self, run: Run) -> None:
        self.feature = run.feature
        self.baseline = run.baseline
        self.branch_start = run.branch_start
        self.scenarios = run.scenarios

    @abstractmethod
    def execute(self) -> None:
        """Do the work and commit it, logging each step.
        Raise PipelineStop if the pipeline must not continue."""
