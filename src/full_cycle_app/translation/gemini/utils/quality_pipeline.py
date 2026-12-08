# -*- coding: utf-8 -*-
QUALITY_REPORT_TASK_TYPES = {'epub', 'epub_batch', 'epub_chunk', 'repair_verify_task'}
TRANSLATION_TASK_TYPES = {'epub', 'epub_batch', 'epub_chunk'}
SEMANTIC_AUDIT_TASK_TYPES = {'epub', 'epub_batch'}
QUALITY_REQUEST_RESERVE = 1
def new_translation_budget_status(task_type: str | None, reserve: int, remaining: int | None, active_task_count: int = 0, base_request_cost: int = 1, global_reserve: int = 0) -> tuple[bool, int | None, int]:
    # Резервирует provider starts для каждой уже claim-нутой chain плюс quality/debt runway.
    if task_type not in TRANSLATION_TASK_TYPES or remaining is None:
        return True, remaining, 0
    reserve = max(0, int(reserve or 0)) if task_type in SEMANTIC_AUDIT_TASK_TYPES else 0
    global_reserve = max(0, int(global_reserve or 0))
    base_request_cost = max(1, int(base_request_cost or 1))
    chain_cost = base_request_cost + reserve
    required = chain_cost * (max(0, active_task_count) + 1) + global_reserve
    return remaining >= required, remaining, required
def configure_quality_pipeline(settings: dict, first_task_type: str | None) -> dict:
    # Включает deterministic/report quality по умолчанию, оставляя semantic LLM audit явным opt-in.
    is_real_epub = first_task_type in QUALITY_REPORT_TASK_TYPES and settings.get('provider') != 'dry_run'
    if not is_real_epub:
        settings.setdefault('semantic_audit_enabled', False)
        settings.setdefault('targeted_repair_enabled', False)
        settings.setdefault('quality_report_enabled', False)
        settings['quality_request_reserve'] = 0
        return settings
    settings.setdefault('quality_report_enabled', True)
    if first_task_type == 'repair_verify_task':
        settings.setdefault('semantic_audit_enabled', True)
        settings.setdefault('targeted_repair_enabled', True)
        settings['quality_request_reserve'] = 0
        return settings
    if first_task_type not in SEMANTIC_AUDIT_TASK_TYPES:
        settings.setdefault('semantic_audit_enabled', False)
        settings['targeted_repair_enabled'] = False
        settings['quality_request_reserve'] = 0
        return settings
    semantic_enabled = bool(settings.setdefault('semantic_audit_enabled', False))
    if semantic_enabled:
        settings['targeted_repair_enabled'] = False
        settings['quality_request_reserve'] = QUALITY_REQUEST_RESERVE
    else:
        settings['targeted_repair_enabled'] = False
        settings['quality_request_reserve'] = 0
    return settings