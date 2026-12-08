from __future__ import annotations

from ..request_packing import PackingBudget
from ...api import config as api_config
from ..worker_helpers.translation_completeness import estimate_translation_request_count
from ..request_packing import estimated_repair_runway
import hashlib
import os
from ...utils.text import process_body_tag
import sqlite3
from ..worker_helpers.translation_completeness import strip_source_boilerplate
import zipfile


class PlanningOperations:
    def _translation_request_plan_cache_key(self, task_infos: list[tuple], proactive_unit_json: bool, source_by_chapter=None) -> tuple:
        # Строит дешёвую подпись task plan; неизменный EPUB больше не перечитывается при повторном preflight.
        descriptors = []
        for _, payload in task_infos or ():
            if not payload:
                continue
            task_type = str(payload[0])
            if task_type in {'epub', 'epub_batch'} and len(payload) > 2:
                path = str(payload[1])
                try:
                    stat = os.stat(path)
                    file_signature = (stat.st_size, stat.st_mtime_ns)
                except OSError:
                    file_signature = (None, None)
                chapter_identity = str(payload[2]) if task_type == 'epub' else tuple(str(value) for value in payload[2])
                descriptors.append((task_type, os.path.normcase(os.path.abspath(path)), file_signature, chapter_identity))
            elif task_type == 'epub_chunk' and len(payload) > 3:
                source = str(payload[3] or '')
                descriptors.append((
                    task_type, str(payload[2]) if len(payload) > 2 else '', len(source),
                    hashlib.sha256(source.encode('utf-8')).hexdigest()[:16],
                ))
            else:
                descriptors.append((task_type,))
        source_signature = tuple(
            (str(path), len(str(source)), hashlib.sha256(str(source).encode('utf-8')).hexdigest()[:16])
            for path, source in sorted((source_by_chapter or {}).items())
        )
        return bool(proactive_unit_json), tuple(descriptors), source_signature


    def _estimate_translation_request_plan(self, task_infos: list[tuple], proactive_unit_json: bool = True, source_by_chapter=None) -> tuple[int, list[str], dict[str, int]]:
        # Оценивает provider leaves один раз и возвращает per-task cost для materialization в queue.
        cache_key = self._translation_request_plan_cache_key(task_infos, proactive_unit_json, source_by_chapter)
        cached = self._rpd_plan_cache.get(cache_key)
        if cached is not None:
            cached_costs = tuple(cached[2]) if len(cached) > 2 else ()
            request_costs = {
                str(task_id): max(1, int(cached_costs[index] if index < len(cached_costs) else 1))
                for index, (task_id, _) in enumerate(task_infos or ())
            }
            return int(cached[0]), list(cached[1]), request_costs
        total = 0
        errors = []
        costs = []
        archives = {}
        try:
            for _, payload in task_infos:
                task_cost = 1
                if not payload:
                    costs.append(task_cost)
                    continue
                task_type = payload[0]
                try:
                    if task_type == 'epub' and len(payload) > 2:
                        if proactive_unit_json:
                            epub_path, chapter_path = payload[1], payload[2]
                            original = (source_by_chapter or {}).get(chapter_path)
                            if original is None:
                                archive = archives.get(epub_path)
                                if archive is None:
                                    archive = zipfile.ZipFile(epub_path, 'r')
                                    archives[epub_path] = archive
                                original = archive.read(chapter_path).decode('utf-8', 'ignore')
                            _, body_content, _ = process_body_tag(original, return_parts=True, body_content_only=False)
                            source = strip_source_boilerplate(body_content, current_chapter_path=chapter_path)
                            task_cost = max(1, estimate_translation_request_count(source))
                        total += task_cost
                    elif task_type == 'epub_chunk' and len(payload) > 3:
                        if proactive_unit_json:
                            source = payload[3]
                            if not source.lower().strip().startswith('<body'):
                                source = '<body>' + source
                            if not source.lower().strip().endswith('</body>'):
                                source += '</body>'
                            source = strip_source_boilerplate(source, current_chapter_path=payload[2] if len(payload) > 2 else None)
                            task_cost = max(1, estimate_translation_request_count(source))
                        total += task_cost
                    elif task_type == 'epub_batch':
                        total += task_cost
                    elif task_type == 'chapter_context_task':
                        total += task_cost
                    elif task_type == 'glossary_batch_task':
                        # Legacy/fallback glossary tasks still consume provider quota;
                        # keep RPD preflight honest even though the normal app flow now
                        # uses unified chapter_context semantic preflight instead.
                        total += task_cost
                except (OSError, KeyError, IndexError, TypeError, ValueError, zipfile.BadZipFile) as error:
                    errors.append(f'{task_type}: {type(error).__name__}: {error}')
                    if task_type in {'epub', 'epub_batch', 'epub_chunk'}:
                        total += task_cost
                costs.append(task_cost)
        finally:
            for archive in archives.values():
                archive.close()
        if len(self._rpd_plan_cache) >= 8:
            self._rpd_plan_cache.pop(next(iter(self._rpd_plan_cache)))
        self._rpd_plan_cache[cache_key] = (int(total), tuple(errors), tuple(costs))
        request_costs = {
            str(task_id): max(1, int(costs[index] if index < len(costs) else 1))
            for index, (task_id, _) in enumerate(task_infos or ())
        }
        return total, errors, request_costs


    @staticmethod
    def _effective_rpd_limit(settings: dict) -> int:
        # Применяет user cap поверх provider/model hard ceiling; значение 0 не может отключить известный hard RPD.
        settings = settings or {}
        provider_config = api_config.api_providers().get(settings.get('provider'), {})
        model_config = settings.get('model_config') or {}
        try:
            hard_limit = max(0, int(model_config.get('rpd', provider_config.get('rpd', 0)) or 0))
        except (TypeError, ValueError):
            hard_limit = 0
        try:
            requested = max(0, int(settings.get('rpd_limit', 0) or 0))
        except (TypeError, ValueError):
            requested = 0
        if hard_limit > 0:
            return hard_limit if requested <= 0 else min(requested, hard_limit)
        return requested


    def _build_rpd_capacity_summary(self, settings: dict, minimum: int, estimate_errors=None, pending_debt_reserve: int = 0) -> dict:
        # Считает conservative capacity с отдельным резервом новых recovery и уже durable debt.
        model_config = settings.get('model_config') or {}
        provider_config = api_config.api_providers().get(settings.get('provider'), {})
        fresh_key_rpd = self._effective_rpd_limit(settings)
        hard_limit_present = bool(model_config.get('rpd') or provider_config.get('rpd'))
        minimum = max(0, int(minimum or 0))
        configured_ratio = settings.get('rpd_recovery_reserve_ratio')
        if configured_ratio is None:
            configured_ratio = self.RPD_RECOVERY_RESERVE_RATIO
        try:
            recovery_ratio = max(0.0, float(configured_ratio or 0.0))
        except (TypeError, ValueError):
            recovery_ratio = self.RPD_RECOVERY_RESERVE_RATIO
        predicted_recovery_reserve = int(minimum * recovery_ratio + 0.999999) if minimum else 0
        pending_debt_reserve = max(0, int(pending_debt_reserve or 0))
        recovery_reserve = predicted_recovery_reserve + pending_debt_reserve
        recommended = minimum + recovery_reserve
        fresh_key_rpd = max(0, fresh_key_rpd)
        keys = list(dict.fromkeys(settings.get('api_keys') or []))
        result = {
            'status': 'unlimited' if fresh_key_rpd == 0 and not hard_limit_present else 'unknown',
            'minimum_requests': minimum,
            'recovery_reserve': recovery_reserve,
            'predicted_recovery_reserve': predicted_recovery_reserve,
            'pending_debt_reserve': pending_debt_reserve,
            'recommended_requests': recommended,
            'fresh_key_rpd': fresh_key_rpd or None,
            'minimum_fresh_keys': None,
            'recommended_fresh_keys': None,
            'selected_key_count': len(keys),
            'available_requests': None,
            'remaining_by_key': {},
            'additional_keys_for_minimum': None,
            'additional_keys_recommended': None,
            'estimate_errors': list(estimate_errors or []),
        }
        if result['status'] == 'unlimited':
            return result
        if fresh_key_rpd:
            result['minimum_fresh_keys'] = (minimum + fresh_key_rpd - 1) // fresh_key_rpd
            result['recommended_fresh_keys'] = (recommended + fresh_key_rpd - 1) // fresh_key_rpd
        model_id = model_config.get('id')
        if not keys or not model_id or not fresh_key_rpd:
            return result
        snapshot_getter = getattr(self.settings_manager, 'get_remaining_request_budget_snapshot', None)
        if callable(snapshot_getter):
            remaining_raw = snapshot_getter(keys, model_id, fresh_key_rpd)
        else:
            remaining_getter = getattr(self.settings_manager, 'get_remaining_request_budget', None)
            remaining_raw = None if not callable(remaining_getter) else {key: remaining_getter(key, model_id, fresh_key_rpd) for key in keys}
        if not isinstance(remaining_raw, dict) or any(remaining_raw.get(key) is None for key in keys):
            return result
        remaining_by_key = {f'…{key[-4:]}': max(0, int(remaining_raw[key])) for key in keys}
        available = sum(remaining_by_key.values())
        minimum_shortfall = max(0, minimum - available)
        recommended_shortfall = max(0, recommended - available)
        result['remaining_by_key'] = remaining_by_key
        result['available_requests'] = available
        result['additional_keys_for_minimum'] = (minimum_shortfall + fresh_key_rpd - 1) // fresh_key_rpd
        result['additional_keys_recommended'] = (recommended_shortfall + fresh_key_rpd - 1) // fresh_key_rpd
        if available < minimum:
            result['status'] = 'insufficient_minimum'
        elif available < recommended:
            result['status'] = 'insufficient_recommended'
        else:
            result['status'] = 'sufficient'
        return result


    def _estimate_pending_debt_reserve(self, settings: dict) -> int:
        # Переводит durable debt summary в число provider slots тем же conservative packing budget, что worker.
        summary_getter = getattr(self.task_manager, 'translation_debt_summary', None)
        if not callable(summary_getter):
            return 0
        try:
            summary = summary_getter() or {}
        except (OSError, TypeError, ValueError, RuntimeError, sqlite3.Error):
            return 0
        model_config = settings.get('model_config') or {}
        context_length = int(model_config.get('context_length', 0) or 0)
        max_output_tokens = int(model_config.get('max_output_tokens', 0) or 0)
        max_source_chars = 12000 if context_length <= 0 else max(4000, min(24000, context_length // 6))
        max_output_chars = 18000 if max_output_tokens <= 0 else max(4000, min(48000, max_output_tokens * 3))
        budget = PackingBudget(max_jobs=24, max_source_chars=max_source_chars, max_expected_output_chars=max_output_chars, soft_target_source_chars=int(max_source_chars * 0.7))
        return estimated_repair_runway(
            summary.get('active_count', 0),
            sum((summary.get('source_chars_by_kind') or {}).values()),
            budget,
            by_kind=summary.get('by_kind'),
            source_chars_by_kind=summary.get('source_chars_by_kind'),
        )


    def _build_rpd_budget_preflight(self, settings: dict, task_infos: list[tuple], source_by_chapter=None) -> dict:
        # Строит minimum leaves и добавляет predicted recovery вместе с уже durable debt runway.
        provider_config = api_config.api_providers().get(settings.get('provider'), {})
        proactive_unit_json = bool(provider_config.get('proactive_translation_split', False))
        minimum, estimate_errors, request_costs = self._estimate_translation_request_plan(
            task_infos, proactive_unit_json=proactive_unit_json, source_by_chapter=source_by_chapter
        )
        cost_writer = getattr(self.task_manager, 'set_task_request_costs', None)
        if callable(cost_writer):
            cost_writer(request_costs)
        pending_debt_reserve = self._estimate_pending_debt_reserve(settings)
        return self._build_rpd_capacity_summary(settings, minimum, estimate_errors, pending_debt_reserve)


    def _request_usage_snapshot(self, settings: dict) -> dict:
        # Снимает persistent request counters выбранного provider/model как fallback при недоступной diagnostics session.
        provider_id = settings.get('provider')
        model_id = (settings.get('model_config') or {}).get('id')
        loader = getattr(self.settings_manager, 'load_key_statuses', None)
        counter = getattr(self.settings_manager, 'get_request_count', None)
        if not provider_id or not model_id or not callable(loader) or not callable(counter):
            return {}
        snapshot = {}
        try:
            statuses = loader()
        except (OSError, TypeError, ValueError, RuntimeError):
            return {}
        for key_info in statuses:
            if key_info.get('provider') != provider_id or not key_info.get('key'):
                continue
            snapshot[key_info['key']] = max(0, int(counter(key_info, model_id) or 0))
        return snapshot


    def _build_session_api_usage(self) -> dict:
        # Возвращает точный session-local provider usage из diagnostics с persistent-counter fallback.
        snapshot_getter = getattr(self.run_diagnostics, 'summary_snapshot', None)
        if callable(snapshot_getter):
            try:
                return snapshot_getter()
            except (OSError, TypeError, ValueError, RuntimeError):
                pass
        current = self._request_usage_snapshot(self.session_settings)
        keys = set(self._session_request_baseline) | set(current)
        by_key = {}
        for key in keys:
            delta = max(0, current.get(key, 0) - self._session_request_baseline.get(key, 0))
            if delta:
                by_key[f'…{key[-4:]}'] = delta
        provider_requests = sum(by_key.values())
        return {
            'provider_requests': provider_requests,
            'request_attempts': provider_requests,
            'requests_by_key': by_key,
            'requests_by_type': {},
            'token_totals': {'prompt': 0, 'output': 0, 'thought': 0, 'total': 0},
            'tokens_by_key': {},
            'tokens_by_type': {},
        }


    def _pending_task_infos(self) -> list[tuple]:
        # Возвращает текущие pending/held task infos без claim и без изменения очереди.
        if not self.task_manager:
            return []
        try:
            return list(self.task_manager.get_all_pending_tasks())
        except (AttributeError, sqlite3.Error, TypeError, ValueError):
            return []


    def _primary_session_task_type(self, task_infos: list[tuple]) -> str | None:
        # Определяет пользовательский тип сессии, не позволяя service verify-task скрыть EPUB translation mode.
        service_type = None
        for _, payload in task_infos:
            task_type = payload[0] if payload else None
            if task_type == 'repair_verify_task':
                service_type = service_type or task_type
                continue
            return task_type
        return service_type


    def _task_chapter_paths(self, payload: tuple, project_manager=None) -> list[str]:
        # Извлекает exact chapter paths одного translation либо repair verification payload.
        if not payload:
            return []
        task_type = payload[0]
        if task_type in {'epub', 'epub_chunk'} and len(payload) > 2:
            return [str(payload[2]).replace('\\', '/')]
        if task_type in {'epub_batch', 'chapter_context_task'} and len(payload) > 2:
            return [str(path).replace('\\', '/') for path in payload[2]]
        if task_type == 'repair_verify_task' and len(payload) > 1:
            quality_store = getattr(project_manager, 'quality_store', None)
            try:
                candidate = quality_store.get_repair_candidate(int(payload[1])) if quality_store else None
                draft = quality_store.get_revision(int(candidate['draft_revision_id'])) if candidate else None
            except (KeyError, TypeError, ValueError):
                draft = None
            return [draft['original_path']] if draft else []
        return []


    def _session_paths_from_tasks(self, task_infos: list[tuple]) -> list[str]:
        # Объединяет chapter paths текущей session без дубликатов chunk/service payloads.
        paths = set()
        for _, payload in task_infos:
            paths.update(self._task_chapter_paths(payload, self.project_manager))
        return sorted(paths)

