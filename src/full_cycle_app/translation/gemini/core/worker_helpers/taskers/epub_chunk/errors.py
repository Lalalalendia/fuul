from __future__ import annotations

from full_cycle_app.translation.gemini.api.errors import ValidationFailedError


class DeterministicGateRepairRequiredError(ValidationFailedError):
    def __init__(self, message, translated_html, gate_findings, marked_translated_html=None):
        # Переносит clean/marked candidate и deterministic findings из sync finalize в async local-repair path.
        super().__init__(message)
        self.translated_html = translated_html
        self.gate_findings = gate_findings
        self.marked_translated_html = marked_translated_html
