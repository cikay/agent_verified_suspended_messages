"""behave JSON formatter that records error_message for EVERY failing step.

The stock behave 1.3.3 JSON formatter (behave/formatter/json.py) writes a step's
error_message only when the step status is exactly ``Status.failed`` (an assertion
failure). A step that raises any other exception - for example ``NotImplementedError``
re-raised through the FastAPI TestClient - gets ``Status.error``, so behave sets
``step.error_message`` on the model but the JSON formatter drops it. The result in
the JSON is a bare ``{"status": "error"}`` with no text.

The pipeline classifies each scenario by looking for ``"NotImplementedError"`` in that
message, so it needs the message for error / hook_error steps too, not just assertion
failures. This subclass adds it back.

The stock formatter also hides a missing step that comes after a failing step: behave
marks it ``undefined`` but never sends a result for it. This subclass records it, so a
half-written test is not taken for a finished one.
"""
from __future__ import annotations

from behave.formatter.json import JSONFormatter


class JSONPlusFormatter(JSONFormatter):
    name = "json.plus"
    description = "JSON dump of test run, with error_message for all failing steps"

    def result(self, step):
        # Let the stock formatter write the step result (and error_message for the
        # Status.failed case it already handles), then fill in the message for any
        # other failing status it skipped.
        super().result(step)
        idx = self._step_index - 1  # super() already advanced past this step
        result_element = self.current_feature_element["steps"][idx]["result"]
        if "error_message" not in result_element and step.error_message:
            message = step.error_message
            if self.split_text_into_lines and "\n" in message:
                message = message.splitlines()
            result_element["error_message"] = message

    def finish_current_scenario(self):
        super().finish_current_scenario()
        if not self.current_scenario:
            return
        elements = self.current_feature_element["steps"]
        for element, step in zip(elements, self.current_scenario.all_steps, strict=False):
            if "result" not in element and "undefined" in step.status.name:
                element["result"] = {"status": "undefined", "duration": 0}
