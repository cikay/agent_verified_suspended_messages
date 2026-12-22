"""The pipeline stages, in the order they run."""

from .base import Stage
from .code_stage import CodeStage
from .quality_stage import QualityStage
from .tests_stage import TestsStage

__all__ = ["CodeStage", "QualityStage", "Stage", "TestsStage"]
