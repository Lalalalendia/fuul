from __future__ import annotations

import inspect

from full_cycle_app.translation.gemini.utils.run_diagnostics import RunDiagnostics


def test_quality_guard_telemetry_counts_transport_savings_and_quality_rejections() -> None:
    # Агрегирует provider packs, items и contamination/scope события без нового API-запроса или отдельной очереди.
    diagnostics = RunDiagnostics.__new__(RunDiagnostics)
    diagnostics._calls = {
        1: {
            "provider_started": True,
            "annotations": [
                {
                    "stage": "request_pack",
                    "decision": "translation_pack",
                    "details": {"pack_kind": "translation", "job_count": 2, "atom_count": 12, "source_chars": 1000, "contamination_suspect_items": 1},
                },
                {"stage": "scope_validation", "decision": "fail_closed_scope_mismatch", "details": {}},
            ],
        },
        2: {
            "provider_started": True,
            "annotations": [
                {
                    "stage": "request_pack",
                    "decision": "batched_recovery",
                    "details": {
                        "pack_kind": "completeness", "job_count": 4, "accepted_jobs": 3, "failed_jobs": 1,
                        "contamination_suspect_jobs": 1,
                        "rejection_reason_counts": {"CONTEXT_ECHO": 2},
                        "debt_evidence": [
                            {"debt_id": "d1", "completeness_stabilization": {"strategy": "bounded_neighbor_retranslation"}},
                            {"debt_id": "d2", "phase_shift_window": {"strategy": "bounded_structural_phase_shift_window"}},
                        ],
                    },
                }
            ],
        },
        3: {"provider_started": False, "annotations": []},
    }
    metrics = diagnostics._quality_guard_telemetry_unlocked()
    assert metrics == {
        "translation_pack_requests": 1,
        "translation_pack_items": 2,
        "translation_pack_atoms": 12,
        "translation_pack_source_chars": 1000,
        "translation_scope_mismatches": 1,
        "translation_contamination_suspect_items": 1,
        "repair_pack_requests": 1,
        "repair_pack_items": 4,
        "repair_accepted_items": 3,
        "repair_rejected_items": 1,
        "repair_contamination_suspect_items": 1,
        "repair_context_echo_items": 2,
        "completeness_stabilized_items": 1,
        "structural_phase_shift_window_items": 1,
    }


def test_summary_exposes_quality_guard_telemetry_next_to_existing_packing_metrics() -> None:
    # Защищает observability contract, по которому можно сравнивать RPD cost и quality guard цену после выката.
    source = inspect.getsource(RunDiagnostics.summary_snapshot)
    assert "'packing_telemetry': self._packing_telemetry_unlocked()" in source
    assert "'quality_guard_telemetry': self._quality_guard_telemetry_unlocked()" in source
