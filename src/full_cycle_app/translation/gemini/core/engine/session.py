from __future__ import annotations

from ...api.managers import ApiKeyManager
from ...utils.async_helpers import BoundedDaemonExecutor
from ...core.chunk_assembler import ChunkAssembler
from ...utils.run_diagnostics import RunDiagnostics
from ...api import config as api_config
from ...utils.session_preflight import build_session_preflight
from ...utils.semantic_preflight import merge_session_ledger
from ..prepared_chapter import clear_prepared_chapter_cache
from ...utils.quality_pipeline import configure_quality_pipeline
from ..prepared_chapter import prepared_chapter_cache_metrics
import sqlite3
import uuid
from ...utils.quality_report import write_quality_report


class SessionOperations:
    def _enqueue_pending_repair_verifications(self) -> int:
        # Идемпотентно добавляет durable pending candidates как priority service tasks текущей project session.
        quality_store = getattr(self.project_manager, 'quality_store', None)
        if quality_store is None or not self.task_manager:
            return 0
        existing_ids = set(self._scheduled_repair_candidate_ids)
        for _, payload in self._pending_task_infos():
            if payload and payload[0] == 'repair_verify_task' and len(payload) > 1:
                try:
                    existing_ids.add(int(payload[1]))
                except (TypeError, ValueError):
                    continue
        tasks = []
        for candidate in quality_store.list_repair_candidates(status='pending'):
            candidate_id = int(candidate['candidate_id'])
            if candidate_id not in existing_ids:
                tasks.append(('repair_verify_task', candidate_id))
                existing_ids.add(candidate_id)
        if tasks:
            self.task_manager.add_priority_tasks(tasks)
        self._scheduled_repair_candidate_ids = existing_ids
        return len(tasks)


    def _apply_effective_project_glossary(self, settings: dict, task_type: str | None) -> None:
        # Собирает единый project-registry glossary/non-terms snapshot до session preflight и provider-вызовов.
        supported = {'epub', 'epub_batch', 'epub_chunk', 'glossary_batch_task', 'chapter_context_task', 'repair_verify_task'}
        if task_type not in supported or (task_type != 'glossary_batch_task' and settings.get('glossary_enabled') is False):
            return
        builder = getattr(self.settings_manager, 'build_effective_glossary_context', None)
        if not callable(builder):
            return
        output_folder = settings.get('output_folder') or getattr(self.project_manager, 'project_folder', None)
        if not output_folder:
            return
        local_loader = getattr(self.project_manager, 'load_project_glossary', None)
        local_glossary = local_loader() if callable(local_loader) else settings.get('full_glossary_data')
        effective_glossary, effective_non_terms = builder(output_folder, local_glossary)
        session_ledger = settings.get('semantic_session_ledger')
        if task_type != 'glossary_batch_task' and isinstance(session_ledger, dict):
            effective_glossary = merge_session_ledger(effective_glossary, session_ledger)
        settings['output_folder'] = output_folder
        settings['full_glossary_data'] = effective_glossary
        settings['effective_non_terms'] = effective_non_terms
        settings['glossary_source'] = 'project_registry+semantic_session' if isinstance(session_ledger, dict) and session_ledger.get('bindings') else 'project_registry'


    def _record_session_task_result(self, data: dict) -> None:
        # Фиксирует terminal task и chapter outcome, не считая каждый успешный chunk отдельной завершенной главой.
        task_info = data.get('task_info')
        if not isinstance(task_info, tuple) or len(task_info) != 2:
            return
        task_id, task_payload = task_info
        task_type = task_payload[0] if task_payload else None
        success = bool(data.get('success'))
        self._session_task_results[str(task_id)] = {
            'task_id': str(task_id),
            'task_type': task_type,
            'payload': task_payload,
            'success': success,
            'status': data.get('error_type'),
            'message': data.get('message'),
        }
        chapter_paths = self._task_chapter_paths(task_payload, self.project_manager)
        status_type = data.get('error_type')
        if task_type in {'epub', 'epub_batch'}:
            if success:
                for chapter_path in chapter_paths:
                    self._session_chapter_results[chapter_path] = 'completed'
            elif status_type != 'SPLIT_FOR_RETRY':
                for chapter_path in chapter_paths:
                    self._session_chapter_results[chapter_path] = 'failed'
        elif task_type == 'epub_chunk' and not success and status_type != 'SPLIT_FOR_RETRY':
            for chapter_path in chapter_paths:
                self._session_chapter_results[chapter_path] = 'failed'


    def _build_session_outcome(self, reason: str) -> dict:
        # Собирает независимые execution и quality итоги без объявления непроверенного текста полностью успешным.
        initial_translation_tasks = {
            task_id: payload for task_id, payload in self._session_initial_tasks.items()
            if payload and payload[0] not in {'repair_verify_task', 'hello_task'}
        }
        terminal_translation = [
            result for result in self._session_task_results.values()
            if result.get('task_type') not in {'repair_verify_task', 'hello_task'}
        ]
        chapter_session = any(
            payload and payload[0] in {'epub', 'epub_batch', 'epub_chunk'}
            for payload in initial_translation_tasks.values()
        )
        if chapter_session:
            total_tasks = len(self.session_chapter_paths)
            chapter_results = dict(self._session_chapter_results)
            durable_getter = getattr(self.task_manager, 'get_chapter_execution_statuses', None)
            if callable(durable_getter):
                try:
                    durable_results = durable_getter(self.session_chapter_paths)
                except (sqlite3.Error, TypeError, ValueError):
                    durable_results = {}
                for path, status in durable_results.items():
                    chapter_results[path] = status
            completed_tasks = sum(chapter_results.get(path) == 'completed' for path in self.session_chapter_paths)
            failed_tasks = sum(chapter_results.get(path) == 'failed' for path in self.session_chapter_paths)
            assembly_pending_tasks = sum(chapter_results.get(path) == 'awaiting_assembly' for path in self.session_chapter_paths)
        else:
            # Service/legacy flows may enqueue deterministic follow-up tasks after the
            # session starts (historically glossary canonization did this). Never emit
            # impossible summaries such as total=1, completed=2.
            total_tasks = max(len(initial_translation_tasks), len(terminal_translation))
            completed_tasks = sum(1 for result in terminal_translation if result.get('success'))
            failed_tasks = sum(1 for result in terminal_translation if not result.get('success'))
            assembly_pending_tasks = 0
        unfinished_tasks = max(0, total_tasks - completed_tasks - failed_tasks)
        lowered_reason = (reason or '').casefold()
        if 'отмен' in lowered_reason or 'останов' in lowered_reason:
            execution_status = 'cancelled'
        elif failed_tasks and completed_tasks:
            execution_status = 'partial'
        elif failed_tasks:
            execution_status = 'failed'
        elif unfinished_tasks:
            execution_status = 'incomplete'
        elif total_tasks:
            execution_status = 'completed'
        else:
            execution_status = 'not_applicable'
        queue_snapshot = self.task_manager.get_execution_summary() if self.task_manager and hasattr(self.task_manager, 'get_execution_summary') else {}
        execution = {
            'status': execution_status,
            'chapter_session': bool(chapter_session),
            'translation_task_count': total_tasks,
            'translation_completed_count': completed_tasks,
            'translation_failed_count': failed_tasks,
            'translation_unfinished_count': unfinished_tasks,
            'assembly_pending_count': assembly_pending_tasks,
            'chapter_count': len(self.session_chapter_paths),
            'queue_snapshot': queue_snapshot,
        }
        quality = {'overall_status': 'not_enabled', 'requested_chapter_count': len(self.session_chapter_paths)}
        quality_store = getattr(self.project_manager, 'quality_store', None)
        if quality_store and self.session_settings.get('quality_report_enabled', False):
            try:
                quality = quality_store.build_session_quality_summary(self.session_chapter_paths)
            except (sqlite3.Error, ValueError, TypeError, RuntimeError) as error:
                quality = {
                    'overall_status': 'error',
                    'requested_chapter_count': len(self.session_chapter_paths),
                    'error': f'{type(error).__name__}: {error}',
                }
        execution['chapter_completed_count'] = completed_tasks if chapter_session else 0
        execution['chapter_unfinished_count'] = unfinished_tasks if chapter_session else 0
        execution['durable_revision_count'] = int(quality.get('chapter_count', 0) or 0)
        quality_status = quality.get('overall_status', 'not_enabled')
        if execution_status == 'completed' and quality_status == 'accepted':
            completion_status = 'fully_verified'
            display_reason = 'Перевод и quality-проверка успешно завершены.'
        elif execution_status == 'completed':
            completion_status = f'execution_complete_quality_{quality_status}'
            display_reason = f'Перевод завершен; quality status: {quality_status}.'
        elif execution_status == 'not_applicable':
            completion_status = f'quality_service_{quality_status}'
            display_reason = f'Quality service завершен; quality status: {quality_status}.'
        else:
            completion_status = f'execution_{execution_status}'
            display_reason = reason
        api_usage_builder = getattr(self, '_build_session_api_usage', None)
        api_usage = api_usage_builder() if callable(api_usage_builder) else {
            'provider_requests': 0,
            'request_attempts': 0,
            'requests_by_key': {},
            'requests_by_type': {},
            'token_totals': {'prompt': 0, 'output': 0, 'thought': 0, 'total': 0},
            'tokens_by_key': {},
            'tokens_by_type': {},
        }
        return {
            'raw_reason': reason,
            'display_reason': display_reason,
            'completion_status': completion_status,
            'execution': execution,
            'api': api_usage,
            'quality': quality,
        }


    def _log_session_outcome(self, outcome: dict) -> None:
        # Публикует финальную execution/API/quality сводку с явными completed/failed/unfinished главами.
        execution = outcome.get('execution', {})
        api_usage = outcome.get('api', {})
        quality = outcome.get('quality', {})
        chapter_count = execution.get('chapter_count', 0)
        if execution.get('chapter_session') and chapter_count:
            execution_summary = (
                f"главы: всего={chapter_count}, успешно={execution.get('chapter_completed_count', 0)}, "
                f"неуспешно={execution.get('translation_failed_count', 0)}, "
                f"не завершено={execution.get('chapter_unfinished_count', 0)}"
            )
        else:
            execution_summary = (
                f"задачи: всего={execution.get('translation_task_count', 0)}, "
                f"успешно={execution.get('translation_completed_count', 0)}, "
                f"неуспешно={execution.get('translation_failed_count', 0)}, "
                f"не завершено={execution.get('translation_unfinished_count', 0)}"
            )
        provider_requests = api_usage.get('provider_requests', 0)
        request_attempts = api_usage.get('request_attempts', provider_requests)
        by_type = ', '.join(f'{key}={value}' for key, value in sorted((api_usage.get('requests_by_type') or {}).items())) or 'нет данных'
        by_key = ', '.join(f'{key}={value}' for key, value in sorted((api_usage.get('requests_by_key') or {}).items())) or 'нет данных'
        self._post_event('log_message', {'message': (
            f"[SESSION-SUMMARY] Итог работы: status={execution.get('status')}; {execution_summary}. "
            f"API: реальных запросов={provider_requests}, зарегистрировано вызовов={request_attempts}; по типам: {by_type}; по ключам: {by_key}."
        )})
        self._post_event('log_message', {'message': (
            f"[SESSION-SUMMARY] Quality: status={quality.get('overall_status')}, verified={quality.get('accepted_count', 0)}, "
            f"deterministic={quality.get('deterministic_accepted_count', 0)}, review={quality.get('review_required_count', 0)}, "
            f"audit_unavailable={quality.get('audit_unavailable_count', 0)}, "
            f"pending_verify={quality.get('repair_pending_verify_count', 0)}, rejected={quality.get('rejected_count', 0)}."
        )})
        debt = execution.get('queue_snapshot', {}) or {}
        debt_by_kind = ', '.join(f'{key}={value}' for key, value in sorted((debt.get('translation_debt_by_kind') or {}).items())) or 'нет'
        self._post_event('log_message', {'message': (
            f"[SESSION-SUMMARY] Recovery debt: всего={debt.get('translation_debt_count', 0)}, "
            f"pending={debt.get('translation_debt_pending_count', 0)}, active={debt.get('translation_debt_active_count', 0)}, "
            f"completed={debt.get('translation_debt_completed_count', 0)}, failed={debt.get('translation_debt_failed_count', 0)}; "
            f"по типам: {debt_by_kind}."
        )})


    def apply_and_start_session(self, settings: dict):
        # Инициализирует session preflight, service continuation и bounded daemon worker runtime до первого provider call.
        if self.session_id:
            self._post_event('log_message', {'message': '[ERROR] Попытка запустить новую сессию, когда предыдущая еще активна.'})
            return
        self._terminate_all_workers()
        clear_prepared_chapter_cache()
        settings = dict(settings or {})
        settings['rpd_limit'] = self._effective_rpd_limit(settings)
        settings.setdefault('auto_recovery_keys_enabled', True)
        settings.setdefault('auto_recovery_key_limit', 1)
        self.session_id = str(uuid.uuid4())
        self.is_cancelled = False
        self.is_session_finishing = False
        self._pending_end_reason = None
        self._session_finalization_started = False
        self.is_starting = True
        self.run_diagnostics = None
        self.project_manager = settings.get('project_manager')
        self.chunk_assembler = None
        self.session_outcome = None
        self.session_chapter_paths = []
        self._scheduled_repair_candidate_ids = set()
        self._session_task_results = {}
        self._session_chapter_results = {}
        self._session_initial_tasks = {}
        self._session_request_baseline = self._request_usage_snapshot(settings)
        self.shutting_down_workers.clear()
        self.key_warning_counters.clear()
        self.last_warning_times.clear()
        self.pending_launches = 0
        self.auto_recovery_keys_added = 0
        self._awaiting_key_replenishment = False
        self.api_key_manager = None
        initial_task_infos = self._pending_task_infos()
        initial_primary_type = self._primary_session_task_type(initial_task_infos)
        if self.project_manager and initial_primary_type in {None, 'epub', 'epub_batch', 'epub_chunk', 'repair_verify_task'}:
            self._enqueue_pending_repair_verifications()
        task_infos = self._pending_task_infos()
        first_task_type = self._primary_session_task_type(task_infos)
        self._session_initial_tasks = {str(task_id): payload for task_id, payload in task_infos}
        self.session_chapter_paths = self._session_paths_from_tasks(task_infos)
        self._apply_effective_project_glossary(settings, first_task_type)
        configure_quality_pipeline(settings, first_task_type)
        rpd_preflight = self._build_rpd_budget_preflight(settings, task_infos)
        preflight = build_session_preflight(settings, task_infos)
        preflight['rpd_budget'] = rpd_preflight
        settings['glossary_authority'] = preflight['glossary_authority']
        settings['prompt_context_preflight'] = preflight['prompt_context']
        settings['session_preflight'] = preflight
        full_glossary_dict = settings.get('full_glossary_data', {})
        use_jieba_for_glossary = settings.get('use_jieba', False)
        segment_cjk_text = settings.get('segment_cjk_text', False)
        if full_glossary_dict and self.context_manager.chinese_processor and (use_jieba_for_glossary or segment_cjk_text):
            self._post_event('log_message', {'message': '[JIEBA] Обучение Jieba на глоссарии сессии…'})
            self.context_manager.chinese_processor.add_custom_words(full_glossary_dict)
        else:
            self._post_event('log_message', {'message': '[JIEBA] Обучение Jieba пропущено, так как соответствующие опции отключены.'})
        self.context_manager.update_settings(settings)
        self._post_event('log_message', {'message': '[MANAGER] Контекст сессии (глоссарий) обновлен.'})
        self.session_settings = settings
        try:
            self.run_diagnostics = RunDiagnostics(self.session_id, settings)
            self.run_diagnostics.update_session(settings, extra={
                'first_task_type': first_task_type,
                'session_preflight': preflight,
            })
            if self.task_manager:
                self.task_manager.run_diagnostics = self.run_diagnostics
        except (OSError, ValueError, TypeError) as error:
            self.run_diagnostics = None
            if self.task_manager:
                self.task_manager.run_diagnostics = None
            self._post_event('log_message', {'message': f'[DIAGNOSTICS-WARN] Не удалось создать архив запуска: {error}'})
        self._post_event('log_message', {'message': f'▶▶▶ Начало новой сессии: {self.session_id[:8]}'})
        if self.run_diagnostics:
            self._post_event('log_message', {'message': f'[DIAGNOSTICS] Архив запуска: {self.run_diagnostics.session_dir}'})
        authority = preflight['glossary_authority']
        self._post_event('log_message', {'message': (
            f"[GLOSSARY-AUTHORITY] status={authority['status']}, entries={authority['entry_count']} "
            f"(required={authority.get('required_entry_count', authority['entry_count'])}, advisory={authority.get('advisory_entry_count', 0)}), source={authority['source']}."
        )})
        prompt_warning = preflight['prompt_context'].get('warning')
        if prompt_warning:
            self._post_event('log_message', {'message': prompt_warning})
        if preflight.get('source_errors'):
            self._post_event('log_message', {'message': (
                f"[PROMPT-CONTEXT-PREFLIGHT] Не удалось прочитать source документов: {len(preflight['source_errors'])}."
            )})
        rpd_status = rpd_preflight.get('status')
        if rpd_status != 'unknown':
            available = rpd_preflight.get('available_requests', 0)
            minimum = rpd_preflight.get('minimum_requests', 0)
            reserve = rpd_preflight.get('recovery_reserve', 0)
            recommended = rpd_preflight.get('recommended_requests', 0)
            key_rpd = rpd_preflight.get('fresh_key_rpd')
            fresh_keys = rpd_preflight.get('recommended_fresh_keys')
            additional_keys = rpd_preflight.get('additional_keys_recommended')
            key_hint = f" Эквивалент свежих ключей: ≈{fresh_keys} по {key_rpd} RPD; дополнительно к текущему остатку: ≈{additional_keys}." if key_rpd and fresh_keys is not None and additional_keys is not None else ''
            if rpd_status == 'insufficient_minimum':
                message = (
                    f"[RPD-PREFLIGHT] Доступно {available} provider requests, но deterministic plan требует минимум {minimum} "
                    f"(+{reserve} recovery reserve; рекомендовано {recommended}).{key_hint} Текущего RPD окна недостаточно для завершения всей сессии; "
                    f"выполненная часть останется пригодной для последующего resume."
                )
            elif rpd_status == 'insufficient_recommended':
                message = (
                    f"[RPD-PREFLIGHT] Доступно {available} requests: minimum {minimum} помещается, но полный recovery reserve "
                    f"+{reserve} не помещается (рекомендовано {recommended}).{key_hint}"
                )
            else:
                message = f"[RPD-PREFLIGHT] Доступно {available} requests; minimum={minimum}, recovery reserve={reserve}, recommended={recommended}.{key_hint}"
            self._post_event('log_message', {'message': message})
        if rpd_preflight.get('estimate_errors'):
            self._post_event('log_message', {'message': f"[RPD-PREFLIGHT-WARN] Не удалось оценить {len(rpd_preflight['estimate_errors'])} task(s); расчет является нижней границей."})
        if not self.task_manager or not task_infos:
            self._end_session('Нет задач для перевода или quality continuation.')
            return
        if first_task_type in {'epub', 'epub_batch', 'epub_chunk', 'repair_verify_task'}:
            self._post_event('log_message', {'message': (
                f"[QUALITY] semantic audit={'ON' if settings.get('semantic_audit_enabled') else 'OFF'}, "
                f"targeted repair={'ON' if settings.get('targeted_repair_enabled') else 'OFF'}, "
                f"report={'ON' if settings.get('quality_report_enabled') else 'OFF'}."
            )})
        total_session_keys = list(dict.fromkeys(settings.get('api_keys') or []))
        if not total_session_keys:
            self._end_session('Нет доступных API ключей для запуска.')
            return
        settings['proxy_settings'] = self.settings_manager.load_proxy_settings()
        output_folder = settings.get('output_folder')
        if not output_folder and self.project_manager:
            output_folder = self.project_manager.project_folder
            settings['output_folder'] = output_folder
        if first_task_type == 'glossary_batch_task':
            self.project_manager = None
            self._post_event('log_message', {'message': f"[MANAGER] Активирован режим генерации. Слияние: {settings.get('glossary_merge_mode', 'supplement')}."})
        elif first_task_type not in {'raw_text_translation', 'repair_verify_task'} and not output_folder:
            self._end_session('Критическая ошибка: не указана папка для вывода.')
            return
        self.session_settings = settings
        if self.task_manager:
            self.task_manager.session_id = self.session_id
            self.task_manager._recovery_circuit_session_id = None
            self.task_manager._recovery_circuit_details = {}
            provider_recovery = dict((api_config.api_providers().get(settings.get('provider'), {}) or {}).get('deferred_recovery') or {})
            # Session settings may override provider defaults later without changing
            # the queue/runtime API.
            for key in (
                'enabled', 'high_water', 'low_water', 'translation_interval',
                'max_age_seconds', 'rpd_ratio', 'max_packs',
            ):
                setting_key = f'deferred_recovery_{key}'
                if setting_key in settings:
                    provider_recovery[key] = settings.get(setting_key)
            reset_recovery = getattr(self.task_manager, 'reset_deferred_recovery_policy', None)
            if callable(reset_recovery):
                reset_recovery(provider_recovery)
        self.api_key_manager = ApiKeyManager(total_session_keys)
        self.executor = BoundedDaemonExecutor(max_workers=len(total_session_keys), thread_name_prefix='WorkerThread')
        if self.project_manager and output_folder and first_task_type in {'epub', 'epub_batch', 'epub_chunk'}:
            self.chunk_assembler = ChunkAssembler(output_folder, self.project_manager, settings)
        model_id = settings.get('model_config', {}).get('id')
        self.model_id = model_id
        self._post_event('session_started', {
            'session_id': self.session_id,
            'model_id': model_id,
            'total_tasks': len(task_infos),
            'translation_chapter_count': len(self.session_chapter_paths),
            'preflight': preflight,
        })
        if self.is_managed_mode():
            self._post_event('log_message', {'message': '[ENGINE] Сессия запущена в УПРАВЛЯЕМОМ режиме.'})
        self.is_starting = False
        self._start_timers()
        num_instances = max(1, int(settings.get('num_instances', 1) or 1))
        num_to_start = min(num_instances, len(self.api_key_manager.api_keys))
        if num_to_start > 1:
            self._post_event('log_message', {'message': f'[RAMP-UP] Плавный запуск {num_to_start} воркеров…'})
        if self.bus:
            self.bus.set_data('current_active_session', self.session_id)


    def is_managed_mode(self):
        if self.bus and hasattr(self.bus, '_data_store'):
            # Ищем любой ключ, начинающийся с 'managed_session_active_'
            for key in self.bus._data_store.keys():
                if key.startswith('managed_session_active_') and self.bus.get_data(key) is True:
                    return True
        return False


    def cancel_translation(self, reason: str = "Отменено пользователем"):
        if self.session_id:
            self._end_session(reason)


    def _end_session(self, reason: str):
        # Запрещает новые старты и откладывает terminal outcome до фактического завершения всех worker Future.
        if not self.session_id or self.is_session_finishing:
            return
        self.is_session_finishing = True
        self.is_cancelled = True
        self._pending_end_reason = reason
        self._session_finalization_started = False
        if self.bus:
            self.bus.pop_data('current_active_session', None)
            if hasattr(self.bus, '_data_store'):
                orchestrator_keys = [key for key in self.bus._data_store if key.startswith('managed_session_active_')]
                for key in orchestrator_keys:
                    self.bus.pop_data(key, None)
        self._post_event('stop_session_requested', {'reason': reason})
        self._stop_timers()
        self._begin_worker_drain()
        if not self.active_workers_map:
            self._finalize_end_session()


    def _begin_worker_drain(self):
        # Закрывает executor для новых jobs, сохраняя active Future до их terminal callbacks.
        executor = self.executor
        self.pending_launches = 0
        if not executor:
            return
        self._post_event('log_message', {'message': '[MANAGER] Terminal drain: новые worker jobs запрещены; ожидаю завершения активных workers…'})
        executor.shutdown(wait=False, cancel_futures=True)
        self.executor = None


    def _finalize_end_session(self):
        # Выполняет assembly, quality и session summary только после полного worker drain.
        if not self.session_id or not self.is_session_finishing or self._session_finalization_started:
            return
        if self.active_workers_map:
            return
        self._session_finalization_started = True
        reason = self._pending_end_reason or 'Сессия завершена'
        if self.chunk_assembler:
            assembled = self.chunk_assembler.finalize_ready_assemblies()
            if assembled:
                self._post_event('log_message', {'message': f'[ASSEMBLER] Terminal barrier завершил готовых глав: {assembled}.'})
            pending_assembly = self.chunk_assembler.pending_assembly_count()
            if pending_assembly:
                self._post_event('log_message', {
                    'message': f'[ASSEMBLER] После локальных повторов ждут сборки глав: {pending_assembly}. Готовые provider chunks сохранены; повторный Gemini-перевод запрещен.'
                })
        if self.project_manager and self.session_settings.get('quality_report_enabled', False):
            quality_store = getattr(self.project_manager, 'quality_store', None)
            if quality_store:
                try:
                    _, report_html_path = write_quality_report(quality_store, self.project_manager.project_folder)
                    self._post_event('log_message', {'message': f'[QUALITY] Отчет обновлен: {report_html_path}'})
                except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError) as error:
                    self._post_event('log_message', {'message': f'[QUALITY-WARN] Не удалось обновить отчет качества: {error}'})
        self.session_outcome = self._build_session_outcome(reason)
        self._log_session_outcome(self.session_outcome)
        display_reason = self.session_outcome['display_reason']
        self._post_event('session_finished', {
            'reason': display_reason,
            'raw_reason': reason,
            'session_id_log': self.session_id,
            'outcome': self.session_outcome,
        })
        cache_metrics = prepared_chapter_cache_metrics()
        self._post_event('log_message', {'message': (
            '[PREP-CACHE] '
            f"source hit/miss={cache_metrics.get('source.hit', 0)}/{cache_metrics.get('source.miss', 0)}; "
            f"provider={cache_metrics.get('provider.hit', 0)}/{cache_metrics.get('provider.miss', 0)}; "
            f"glossary={cache_metrics.get('glossary.hit', 0)}/{cache_metrics.get('glossary.miss', 0)}; "
            f"target={cache_metrics.get('target.hit', 0)}/{cache_metrics.get('target.miss', 0)}."
        )})
        if self.run_diagnostics:
            self.run_diagnostics.finish(display_reason, outcome=self.session_outcome)
        if self.context_manager and self.context_manager.chinese_processor:
            self.context_manager.chinese_processor.reset()
        if self.task_manager:
            self.task_manager.run_diagnostics = None
        self.active_workers_map.clear()
        self.keys_map.clear()
        self.shutting_down_workers.clear()
        self.pending_launches = 0
        if self.api_key_manager:
            self.api_key_manager.update_map(self.keys_map)
        self._pending_end_reason = None
        self.session_id = None
        self.is_starting = False

