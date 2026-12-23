"""The interface every pipeline stage implements."""

from __future__ import annotations

from abc import ABC, abstractmethod


class Stage(ABC):
    title: str  # shown in the log when the stage starts

    def __init__(self, baseline: str) -> None:
        self.baseline = baseline  # the commit the pipeline started from

    @abstractmethod
    def execute(self) -> str:
        """Do the work and commit it. Return a one-line summary for the end of the log.
        Raise PipelineStop if the pipeline must not continue."""
