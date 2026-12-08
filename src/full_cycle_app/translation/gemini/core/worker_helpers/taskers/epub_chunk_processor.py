# -*- coding: utf-8 -*-
import hashlib
import os
import json
import re
from .base_processor import BaseTaskProcessor
from full_cycle_app.translation.gemini.api.errors import ContentFilterError, PartialGenerationError, ProvenanceConflictError, RequestBudgetExceededError, TranslationDebtDeferredError, TranslationValidationRecoveryExhaustedError, ValidationFailedError
from full_cycle_app.translation.gemini.utils.text import clean_translation_output_artifacts, is_content_effectively_empty, clean_html_content, prettify_html, validate_html_structure
from full_cycle_app.translation.gemini.utils.translation_gates import blocking_gate_message, run_translation_gates
from full_cycle_app.translation.gemini.utils.targeted_repair import run_deterministic_targeted_repair_if_needed
from full_cycle_app.translation.gemini.core.request_packing import adaptive_translation_target
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_provider_chunk
from full_cycle_app.translation.gemini.core.translation_units import (
    apply_debt_segments, assert_coverage_scope, build_coverage_provenance, build_missing_debts, build_render_plan, build_source_atoms,
    coverage_from_json, coverage_to_json, normalize_coverage_provenance, reconcile_coverage_response, RenderDebt,
)
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import (
    LOCAL_REPAIR_RATIO_MIN_UNITS,
    MAX_LOCAL_REPAIR_SOURCE_CHARS,
    MAX_LOCAL_REPAIR_SOURCE_RATIO,
    MAX_LOCAL_REPAIR_WINDOWS,
    MAX_PROVIDER_TRANSLATION_UNITS,
    MIN_CHUNK_SLOT_RATIO_SOURCE_CHARS,
    MIN_CHUNK_SLOT_TRANSLATION_RATIO,
    analyze_translation_unit_alignment,
    build_translation_provenance,
    build_translation_unit_repair_plan,
    estimate_translation_request_count,
    is_translation_unit_meaningful,
    merge_retry_translations,
    rebuild_source_dom_from_complete_tsegs,
    rebuild_source_dom_from_unit_translations,
    split_html_for_retry,
    split_html_for_unit_target,
    strip_source_boilerplate,
    strip_translation_unit_markers,
    validate_chunk_completeness,
    validate_translation_completeness,
)
from .epub_chunk.errors import DeterministicGateRepairRequiredError
from .epub_chunk.coverage import CoverageOperations
from .epub_chunk.units import UnitsOperations
from .epub_chunk.translation import TranslationOperations
from .epub_chunk.repair import RepairOperations
from .epub_chunk.provider import ProviderOperations

class EpubChunkProcessor(CoverageOperations, UnitsOperations, TranslationOperations, RepairOperations, ProviderOperations, BaseTaskProcessor):
    MAX_COMPLETENESS_SPLIT_DEPTH = 1
    MAX_PROACTIVE_TRANSLATION_UNITS = MAX_PROVIDER_TRANSLATION_UNITS
    async def execute(self, task_info, use_stream=True):
        # Переводит один EPUB chunk и читает legacy partial либо recovery checkpoint из хвоста payload.
        task_id, task_payload = task_info
        self._task_info = task_info
        extra_payload = task_payload[8] if len(task_payload) > 8 else None
        recovery_metadata = extra_payload if isinstance(extra_payload, dict) else {}
        recovery_checkpoint = recovery_metadata.get('recovery_checkpoint') if recovery_metadata else None
        partial_translation = extra_payload if isinstance(extra_payload, str) else recovery_metadata.get('partial_translation')
        base_payload = task_payload[:8]
        _, epub_path, chapter_path, chunk_content, chunk_index, total_chunks, prefix, suffix = base_payload
        is_retry = extra_payload is not None
        log_prefix = f"{os.path.basename(chapter_path)} [{chunk_index + 1}/{total_chunks}]" + (" [Попытка 2+]" if is_retry else "")
        content_to_translate_for_api = chunk_content
        if not chunk_content.lower().strip().startswith('<body'):
            content_to_translate_for_api = "<body>" + content_to_translate_for_api
        if not chunk_content.lower().strip().endswith('</body>'):
            content_to_translate_for_api = content_to_translate_for_api + "</body>"
        final_restored_html = await self.translate_complete_content(
            content_to_translate_for_api,
            chapter_path,
            log_prefix,
            use_stream,
            partial_translation=partial_translation,
            depth=0,
            recovery_checkpoint=recovery_checkpoint,
        )
        result_payload = ((task_id, tuple(base_payload)), final_restored_html)
        return result_payload, True, 'SUCCESS', "Успешно"
    def _emit_advisory_gate_findings(self, gate_findings, log_prefix):
        # Сводит advisory QA findings в одно событие, сохраняя полный structured список в diagnostics.
        advisory = [finding for finding in gate_findings if isinstance(finding, dict) and not finding.get('blocking')]
        if not advisory:
            return
        sample = [f"{finding.get('code', 'QA')}: {finding.get('message', '')}" for finding in advisory[:5]]
        suffix = f"; ещё {len(advisory) - len(sample)}" if len(advisory) > len(sample) else ''
        self.worker._post_event('log_message', {
            'message': f"[QA-WARN] {log_prefix}: {len(advisory)} замечаний: {'; '.join(sample)}{suffix}",
            'qa_finding_count': len(advisory),
            'qa_findings': advisory,
        })
