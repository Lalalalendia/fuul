# -*- coding: utf-8 -*-
import contextvars
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
_SENSITIVE_KEYS = {'api_key', 'api_keys', 'worker_key', 'client_map', 'authorization', 'password', 'passwd', 'pass', 'secret', 'token'}
_BULKY_KEYS = {'full_state', 'recovery_checkpoint', 'source_html', 'source_texts', 'current_translation', 'chapter_context_data', 'semantic_session_ledger'}
_DIAGNOSTIC_ERRORS = (OSError, TypeError, ValueError, RuntimeError)
class RunDiagnostics:
    def __init__(self, session_id: str, settings: dict):
        # Создает постоянный thread-safe диагностический архив одной translation session.
        self.session_id = str(session_id)
        self.started_at = datetime.now().astimezone()
        self._started_monotonic = time.monotonic()
        self._lock = threading.RLock()
        self._sequence = 0
        self._event_count = 0
        self._calls = {}
        self._finished_reason = None
        self._finished_at = None
        self._runtime_metadata = {}
        self._session_settings = dict(settings or {})
        self._session_outcome = None
        self._alignment_prompt_sample_saved = False
        requested_level = str((settings or {}).get('diagnostics_level', 'normal')).strip().lower()
        self.level = requested_level if requested_level in {'errors', 'normal', 'verbose'} else 'normal'
        self._task_context = contextvars.ContextVar(f'run_diagnostics_task_{id(self)}', default=None)
        self._api_call_context = contextvars.ContextVar(f'run_diagnostics_api_{id(self)}', default=None)
        diagnostics_root = self._resolve_root(settings)
        session_name = f"{self.started_at.strftime('%Y%m%d_%H%M%S')}_{self.session_id[:8]}"
        self.session_dir = Path(diagnostics_root) / session_name
        self.attempts_dir = self.session_dir / 'attempts'
        self.attempts_dir.mkdir(parents=True, exist_ok=False)
        self.update_session(settings)
        with self._lock:
            self._write_summary_unlocked()
    @staticmethod
    def _resolve_root(settings: dict) -> Path:
        # Выбирает configurable diagnostics root с fallback в output/project/current folder.
        explicit = settings.get('diagnostics_folder')
        if explicit:
            return Path(explicit)
        output_folder = settings.get('output_folder')
        if output_folder:
            return Path(output_folder) / 'diagnostics'
        project_manager = settings.get('project_manager')
        project_folder = getattr(project_manager, 'project_folder', None)
        if project_folder:
            return Path(project_folder) / 'diagnostics'
        return Path.cwd() / 'diagnostics'
    @classmethod
    def _sanitize(cls, value, key: str | None = None):
        # Приводит diagnostic payload к JSON и редактирует секреты до записи на диск.
        normalized_key = (key or '').lower()
        if normalized_key in _SENSITIVE_KEYS or any(marker in normalized_key for marker in ('password', 'secret', 'authorization')):
            return '<redacted>'
        if normalized_key in _BULKY_KEYS:
            return '<omitted:bulky>'
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, os.PathLike):
            return os.fspath(value)
        if isinstance(value, BaseException):
            return {'type': type(value).__name__, 'message': str(value)}
        if isinstance(value, dict):
            return {str(item_key): cls._sanitize(item_value, str(item_key)) for item_key, item_value in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [cls._sanitize(item) for item in value]
        return f'<{type(value).__name__}>'
    @staticmethod
    def _compact_event(event: dict) -> dict:
        # Защитно удаляет полный task state, даже если отправитель не построил компактное событие.
        if event.get('event') != 'task_state_changed':
            return event
        data = event.get('data') if isinstance(event.get('data'), dict) else {}
        compact_data = {
            key: data[key]
            for key in ('revision', 'total_tasks', 'status_counts', 'changed_task_ids', 'removed_task_ids')
            if key in data
        }
        compact_data['full_state_omitted'] = 'full_state' in data or 'snapshot' in data
        return {**event, 'data': compact_data}
    @staticmethod
    def _json_string_payload_bytes(value: str) -> int:
        # Оценивает вклад текста в текущий ASCII-only JSON body Gemini: json.dumps(..., ensure_ascii=True), без внешних кавычек.
        encoded = json.dumps(str(value or ''), ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        return max(0, len(encoded) - 2)
    @classmethod
    def _alignment_text_stats(cls, value: str) -> dict:
        # Возвращает размеры одного prompt-фрагмента как UTF-8 и после текущего внешнего JSON escaping.
        text = str(value or '')
        return {
            'chars': len(text),
            'utf8_bytes': len(text.encode('utf-8', errors='surrogatepass')),
            'provider_json_string_bytes': cls._json_string_payload_bytes(text),
        }
    @classmethod
    def _alignment_json_fragment_bytes(cls, key: str, value) -> int:
        # Считает вклад одной пары key:value внутреннего REPAIR_JOBS_JSON после помещения всего prompt в provider JSON string.
        fragment = json.dumps({str(key): value}, ensure_ascii=False, separators=(',', ':'))[1:-1]
        return cls._json_string_payload_bytes(fragment)
    @classmethod
    def _alignment_embedded_json_bytes(cls, value) -> int:
        # Считает размер произвольного inner-JSON значения после повторного escaping внутри внешней строки prompt.
        fragment = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        return cls._json_string_payload_bytes(fragment)
    @staticmethod
    def _alignment_reuse_stats(values, *, shingle_size: int = 64, shingle_stride: int = 16) -> dict:
        # Измеряет exact reuse и sampled 64-char overlap; второй показатель ловит перекрывающиеся, но не полностью одинаковые neighbor windows.
        texts = [str(value or '') for value in values if str(value or '')]
        value_sizes = [RunDiagnostics._alignment_embedded_json_bytes(text) for text in texts]
        total_bytes = sum(value_sizes)
        unique_texts = list(dict.fromkeys(texts))
        unique_bytes = sum(RunDiagnostics._alignment_embedded_json_bytes(text) for text in unique_texts)
        exact_duplicate_bytes = max(0, total_bytes - unique_bytes)
        seen = set()
        total_shingles = 0
        duplicate_shingles = 0
        for text in texts:
            if not text:
                continue
            if len(text) <= shingle_size:
                shingles = [text]
            else:
                starts = list(range(0, max(1, len(text) - shingle_size + 1), max(1, shingle_stride)))
                final_start = max(0, len(text) - shingle_size)
                if not starts or starts[-1] != final_start:
                    starts.append(final_start)
                shingles = [text[start:start + shingle_size] for start in starts]
            for shingle in shingles:
                total_shingles += 1
                if shingle in seen:
                    duplicate_shingles += 1
                else:
                    seen.add(shingle)
        return {
            'value_count': len(texts),
            'provider_json_value_bytes': total_bytes,
            'exact_unique_value_bytes': unique_bytes,
            'exact_duplicate_value_bytes': exact_duplicate_bytes,
            'exact_duplicate_ratio': round(exact_duplicate_bytes / total_bytes, 4) if total_bytes else 0.0,
            'shingle_size_chars': shingle_size,
            'shingle_stride_chars': shingle_stride,
            'shingles': total_shingles,
            'duplicate_shingles': duplicate_shingles,
            'sampled_overlap_ratio': round(duplicate_shingles / total_shingles, 4) if total_shingles else 0.0,
        }
    @classmethod
    def _profile_alignment_prompt(cls, prompt: str) -> dict:
        # Разбирает уже собранный alignment prompt без изменения provider path и показывает, какие блоки/поля реально раздувают JSON body.
        text = str(prompt or '')
        profile = {
            'profile_version': 1,
            'kind': 'alignment_repair',
            'parse_status': 'ok',
            'prompt': cls._alignment_text_stats(text),
            'sections': {},
            'jobs': {'count': 0, 'per_job': [], 'field_totals_provider_json_bytes': {}},
            'reuse': {},
        }
        style_marker = 'STYLE_GUIDANCE:\n'
        glossary_marker = '\n\nGLOSSARY_CONTEXT:\n'
        jobs_marker = '\n\nREPAIR_JOBS_JSON:\n'
        contract, found_style, tail = text.partition(style_marker)
        style_guidance, found_glossary, tail = tail.partition(glossary_marker) if found_style else ('', '', '')
        glossary_context, found_jobs, jobs_json = tail.partition(jobs_marker) if found_glossary else ('', '', '')
        if not (found_style and found_glossary and found_jobs):
            profile['parse_status'] = 'markers_missing'
            profile['parse_error'] = 'alignment prompt markers are incomplete'
            return profile
        section_values = {
            'contract': contract,
            'style_guidance': style_guidance,
            'glossary_context': glossary_context,
            'repair_jobs_json': jobs_json,
        }
        profile['sections'] = {name: cls._alignment_text_stats(value) for name, value in section_values.items()}
        section_json_bytes = sum(item['provider_json_string_bytes'] for item in profile['sections'].values())
        profile['sections']['labels_and_framing'] = {
            'chars': max(0, len(text) - sum(len(value) for value in section_values.values())),
            'utf8_bytes': max(0, len(text.encode('utf-8', errors='surrogatepass')) - sum(len(value.encode('utf-8', errors='surrogatepass')) for value in section_values.values())),
            'provider_json_string_bytes': max(0, profile['prompt']['provider_json_string_bytes'] - section_json_bytes),
        }
        try:
            jobs = json.loads(jobs_json)
        except (json.JSONDecodeError, TypeError) as error:
            profile['parse_status'] = 'jobs_json_invalid'
            profile['parse_error'] = f'{type(error).__name__}: {error}'
            return profile
        if not isinstance(jobs, list):
            profile['parse_status'] = 'jobs_not_list'
            profile['parse_error'] = f'expected list, got {type(jobs).__name__}'
            return profile
        field_groups = {
            'identity_scope': ('debt_id', 'kind', 'atom_ids'),
            'source_values': ('source_texts',),
            'current_target': ('current_translation',),
            'left_source_context': ('left_source_context',),
            'left_target_context': ('left_target_context',),
            'right_source_context': ('right_source_context',),
            'right_target_context': ('right_target_context',),
        }
        field_totals = {name: 0 for name in field_groups}
        field_totals['job_structural_overhead'] = 0
        context_values = []
        source_values = []
        current_targets = []
        job_outer_total = 0
        per_job = []
        for index, job in enumerate(jobs):
            if not isinstance(job, dict):
                continue
            job_json = json.dumps(job, ensure_ascii=False, separators=(',', ':'))
            job_outer_bytes = cls._json_string_payload_bytes(job_json)
            job_outer_total += job_outer_bytes
            grouped = {}
            accounted = 0
            for group_name, keys in field_groups.items():
                group_bytes = sum(cls._alignment_json_fragment_bytes(key, job.get(key)) for key in keys if key in job)
                grouped[group_name] = group_bytes
                field_totals[group_name] += group_bytes
                accounted += group_bytes
            structural = max(0, job_outer_bytes - accounted)
            field_totals['job_structural_overhead'] += structural
            atom_ids = job.get('atom_ids') or ()
            per_job.append({
                'index': index,
                'debt_id': str(job.get('debt_id') or ''),
                'atom_count': len(atom_ids) if isinstance(atom_ids, (list, tuple)) else 0,
                'provider_json_string_bytes': job_outer_bytes,
                'field_provider_json_bytes': grouped,
                'structural_overhead_bytes': structural,
            })
            for key in ('left_source_context', 'left_target_context', 'right_source_context', 'right_target_context'):
                if job.get(key):
                    context_values.append(str(job.get(key)))
            for value in job.get('source_texts') or ():
                if value:
                    source_values.append(str(value))
            if job.get('current_translation'):
                current_targets.append(str(job.get('current_translation')))
        jobs_section_bytes = profile['sections']['repair_jobs_json']['provider_json_string_bytes']
        profile['jobs'] = {
            'count': len(per_job),
            'provider_json_string_bytes': jobs_section_bytes,
            'job_objects_provider_json_bytes': job_outer_total,
            'container_overhead_provider_json_bytes': max(0, jobs_section_bytes - job_outer_total),
            'field_totals_provider_json_bytes': field_totals,
            'per_job': per_job,
        }
        profile['reuse'] = {
            'contexts': cls._alignment_reuse_stats(context_values),
            'source_values': cls._alignment_reuse_stats(source_values),
            'current_targets': cls._alignment_reuse_stats(current_targets),
        }
        return profile
    def _alignment_payload_telemetry_unlocked(self) -> dict:
        # Агрегирует payload profiles alignment calls, чтобы один diagnostics.zip сразу показывал среднюю структуру и duplicated context cost.
        calls = 0
        jobs = 0
        prompt_utf8_bytes = 0
        prompt_provider_json_bytes = 0
        provider_request_json_bytes = 0
        section_bytes = {}
        field_bytes = {}
        context_total = 0
        context_duplicate = 0
        shingle_total = 0
        shingle_duplicate = 0
        parse_failures = 0
        for call in self._calls.values():
            profile = call.get('alignment_payload_profile')
            if not isinstance(profile, dict):
                continue
            calls += 1
            if profile.get('parse_status') != 'ok':
                parse_failures += 1
            prompt_stats = profile.get('prompt') or {}
            prompt_utf8_bytes += max(0, int(prompt_stats.get('utf8_bytes', 0) or 0))
            prompt_provider_json_bytes += max(0, int(prompt_stats.get('provider_json_string_bytes', 0) or 0))
            provider_request_json_bytes += max(0, int(call.get('provider_request_json_bytes', 0) or 0))
            job_stats = profile.get('jobs') or {}
            jobs += max(0, int(job_stats.get('count', 0) or 0))
            for name, stats in (profile.get('sections') or {}).items():
                if isinstance(stats, dict):
                    section_bytes[name] = section_bytes.get(name, 0) + max(0, int(stats.get('provider_json_string_bytes', 0) or 0))
            for name, value in (job_stats.get('field_totals_provider_json_bytes') or {}).items():
                field_bytes[name] = field_bytes.get(name, 0) + max(0, int(value or 0))
            contexts = (profile.get('reuse') or {}).get('contexts') or {}
            context_total += max(0, int(contexts.get('provider_json_value_bytes', 0) or 0))
            context_duplicate += max(0, int(contexts.get('exact_duplicate_value_bytes', 0) or 0))
            shingle_total += max(0, int(contexts.get('shingles', 0) or 0))
            shingle_duplicate += max(0, int(contexts.get('duplicate_shingles', 0) or 0))
        return {
            'profiled_calls': calls,
            'parse_failures': parse_failures,
            'jobs': jobs,
            'prompt_utf8_bytes': prompt_utf8_bytes,
            'prompt_provider_json_string_bytes': prompt_provider_json_bytes,
            'provider_request_json_bytes': provider_request_json_bytes,
            'prompt_share_of_request_json': round(prompt_provider_json_bytes / provider_request_json_bytes, 4) if provider_request_json_bytes else 0.0,
            'sections_provider_json_bytes': section_bytes,
            'job_fields_provider_json_bytes': field_bytes,
            'context_value_provider_json_bytes': context_total,
            'context_exact_duplicate_bytes': context_duplicate,
            'context_exact_duplicate_ratio': round(context_duplicate / context_total, 4) if context_total else 0.0,
            'context_sampled_shingles': shingle_total,
            'context_duplicate_shingles': shingle_duplicate,
            'context_sampled_overlap_ratio': round(shingle_duplicate / shingle_total, 4) if shingle_total else 0.0,
        }
    @staticmethod
    def _timestamp() -> str:
        # Возвращает локальный ISO timestamp для machine-readable diagnostic records.
        return datetime.now().astimezone().isoformat(timespec='milliseconds')
    @staticmethod
    def _classify_call(log_prefix: str) -> str:
        # Классифицирует API-вызов по уже существующим стабильным runtime log-prefix markers.
        marker = (log_prefix or '').upper()
        if '[REPAIR VERIFY]' in marker:
            return 'repair_verify'
        if '[DETERMINISTIC REPAIR]' in marker:
            return 'deterministic_repair'
        if '[TARGETED REPAIR]' in marker:
            return 'targeted_repair'
        if '[MISSING UNIT REPAIR]' in marker:
            return 'missing_unit_repair'
        if '[DEBT-PACK]' in marker and 'ALIGNMENT' in marker:
            return 'alignment_repair'
        if '[DEBT-PACK]' in marker and 'MISSING' in marker:
            return 'missing_repair'
        if '[DEBT-PACK]' in marker and 'COMPLETENESS' in marker:
            return 'completeness_repair'
        if '[DEBT-PACK]' in marker:
            return 'debt_repair'
        if '[SEMANTIC AUDIT]' in marker:
            return 'semantic_audit'
        if 'WARMUP' in marker or 'HELLO' in marker:
            return 'warmup'
        return 'translation'
    def _note_error(self, operation: str, error: BaseException) -> None:
        # Пытается отдельно зафиксировать сбой диагностики и никогда не пробрасывает его в translation runtime.
        try:
            record = {'timestamp': self._timestamp(), 'operation': operation, 'error_type': type(error).__name__, 'error': str(error)}
            with open(self.session_dir / 'diagnostics_errors.jsonl', 'a', encoding='utf-8') as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
        except Exception:
            pass
    def _atomic_write_json_unlocked(self, path: Path, payload) -> None:
        # Атомарно заменяет JSON-файл внутри уже удерживаемого diagnostics lock.
        temp_path = path.with_name(f'.{path.name}.{threading.get_ident()}.tmp')
        temp_path.write_text(json.dumps(self._sanitize(payload), ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temp_path, path)
    def _write_text_unlocked(self, path: Path, text: str) -> None:
        # Записывает UTF-8 diagnostic text целиком внутри уже удерживаемого diagnostics lock.
        path.write_text(text or '', encoding='utf-8')
    def _append_jsonl_unlocked(self, path: Path, payload) -> None:
        # Добавляет одну JSONL запись без чтения и перезаписи существующего журнала.
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(self._sanitize(payload), ensure_ascii=False) + '\n')
    def _call_dir_unlocked(self, call_id: int) -> Path | None:
        # Возвращает каталог известного API-вызова по его session-local sequence.
        call = self._calls.get(call_id)
        return Path(call['directory']) if call else None
    def update_session(self, settings: dict, extra: dict | None = None) -> None:
        # Обновляет session metadata и накапливает runtime preflight вместо перезаписи предыдущих полей.
        try:
            with self._lock:
                if settings:
                    self._session_settings.update(settings)
                if extra:
                    self._runtime_metadata.update(extra)
                payload = {
                    'session_id': self.session_id,
                    'started_at': self.started_at.isoformat(timespec='milliseconds'),
                    'diagnostics_dir': str(self.session_dir),
                    'settings': dict(self._session_settings),
                    'runtime': dict(self._runtime_metadata),
                }
                self._atomic_write_json_unlocked(self.session_dir / 'session.json', payload)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('update_session', error)
    def record_event(self, event: dict) -> None:
        # Добавляет sanitized runtime event текущей session в постоянный JSONL журнал.
        try:
            if event.get('session_id') not in (None, self.session_id):
                return
            if self.level == 'errors':
                event_name = str(event.get('event') or '').lower()
                if not any(marker in event_name for marker in ('error', 'failed', 'finished', 'stop')):
                    return
            compact_event = self._compact_event(event)
            with self._lock:
                self._event_count += 1
                self._append_jsonl_unlocked(self.session_dir / 'events.jsonl', {'timestamp': self._timestamp(), **compact_event})
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('record_event', error)
    def bind_task(self, task_info):
        # Привязывает task identity к текущему async context для последующих API-attempt records.
        try:
            task_id, task_payload = task_info
            task_type = task_payload[0] if task_payload else None
            task = {'task_id': str(task_id), 'task_type': task_type, 'payload': task_payload}
            return self._task_context.set(task)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('bind_task', error)
            return None
    def current_task_snapshot(self):
        # Возвращает явный snapshot task context. Нужен async coalescer-ам: create_task наследует
        # ContextVar только от первого submitter и иначе может приписать pack следующей главе к старому task_id.
        try:
            task = self._task_context.get()
            return dict(task) if isinstance(task, dict) else None
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('current_task_snapshot', error)
            return None
    def bind_task_snapshot(self, task):
        # Явно перепривязывает attempt к caller-captured task/pack identity внутри detached/coalesced coroutine.
        try:
            return self._task_context.set(dict(task) if isinstance(task, dict) else None)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('bind_task_snapshot', error)
            return None
    def reset_task(self, token) -> None:
        # Возвращает предыдущий task context после завершения worker coroutine.
        if token is None:
            return
        try:
            self._task_context.reset(token)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('reset_task', error)
    def start_api_call(self, worker, prompt: str, log_prefix: str, *, allow_incomplete: bool, use_stream: bool, debug: bool, max_output_tokens, request_role: str = 'unspecified') -> int | None:
        # Создает attempt directory до provider-вызова и сохраняет точный prompt вместе с task/runtime metadata.
        try:
            with self._lock:
                self._sequence += 1
                call_id = self._sequence
                call_dir = self.attempts_dir / f'{call_id:06d}'
                call_dir.mkdir(parents=False, exist_ok=False)
                task = self._task_context.get()
                role = str(request_role or '').strip()
                call_type = role if role not in {'', 'unspecified', 'translation'} else self._classify_call(log_prefix)
                metadata = {
                    'api_call_id': call_id,
                    'session_id': self.session_id,
                    'call_type': call_type,
                    'request_role': request_role,
                    'log_prefix': log_prefix,
                    'started_at': self._timestamp(),
                    'finished_at': None,
                    'duration_ms': None,
                    'provider': getattr(worker, 'api_provider_name', None),
                    'model_id': getattr(worker, 'model_id', None),
                    'worker_id': getattr(worker, 'worker_id', None),
                    'api_key_suffix': str(getattr(worker, 'api_key', ''))[-4:] or None,
                    'task_id': task.get('task_id') if task else None,
                    'task_type': task.get('task_type') if task else None,
                    'allow_incomplete': allow_incomplete,
                    'use_stream': use_stream,
                    'debug': debug,
                    'max_output_tokens': max_output_tokens,
                    'transport_status': 'started',
                    'final_status': 'started',
                    'http_status': None,
                    'usage': {},
                    'response_chars': 0,
                    'partial_reason': None,
                    'exception_type': None,
                    'exception_message': None,
                    'provider_started': False,
                    'decisions': [],
                    'annotations': [],
                    'directory': str(call_dir),
                    '_started_monotonic': time.monotonic(),
                }
                self._calls[call_id] = metadata
                if self.level == 'verbose':
                    self._write_text_unlocked(call_dir / 'request.txt', prompt or '')
                system_instruction = getattr(getattr(worker, 'prompt_builder', None), 'system_instruction', None)
                if system_instruction and self.level == 'verbose':
                    self._write_text_unlocked(call_dir / 'system_instruction.txt', str(system_instruction))
                glossary_bindings = getattr(getattr(worker, 'prompt_builder', None), 'last_compiled_translation_context', None)
                if call_type == 'translation' and isinstance(glossary_bindings, dict) and self.level != 'errors':
                    self._atomic_write_json_unlocked(call_dir / 'glossary_bindings.json', glossary_bindings)
                    if glossary_bindings.get('mode') == 'batch':
                        rows = glossary_bindings.get('chapters') or []
                        metadata['glossary_required_count'] = sum(len(row.get('required') or []) for row in rows if isinstance(row, dict))
                        metadata['glossary_advisory_count'] = sum(len(row.get('advisory') or []) for row in rows if isinstance(row, dict))
                    else:
                        metadata['glossary_required_count'] = len(glossary_bindings.get('required') or [])
                        metadata['glossary_advisory_count'] = len(glossary_bindings.get('advisory') or [])
                if task and self.level != 'errors':
                    self._atomic_write_json_unlocked(call_dir / 'task.json', task)
                if call_type == 'alignment_repair' and self.level != 'errors':
                    alignment_profile = self._profile_alignment_prompt(prompt or '')
                    metadata['alignment_payload_profile'] = alignment_profile
                    self._atomic_write_json_unlocked(call_dir / 'alignment_payload_profile.json', alignment_profile)
                    if not self._alignment_prompt_sample_saved:
                        self._write_text_unlocked(call_dir / 'alignment_prompt_sample.txt', prompt or '')
                        self._alignment_prompt_sample_saved = True
                self._write_call_meta_unlocked(call_id)
                self._api_call_context.set(call_id)
                return call_id
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('start_api_call', error)
            return None
    def current_api_call_id(self) -> int | None:
        # Возвращает API-call identity текущего async context без глобального worker race.
        try:
            return self._api_call_context.get()
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('current_api_call_id', error)
            return None
    def record_http_status(self, status: int, call_id: int | None = None) -> None:
        # Сохраняет HTTP status сразу после открытия provider response.
        try:
            call_id = call_id or self.current_api_call_id()
            if call_id is None:
                return
            with self._lock:
                if call_id not in self._calls:
                    return
                self._calls[call_id]['provider_started'] = True
                self._calls[call_id]['http_status'] = status
                self._write_call_meta_unlocked(call_id)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('record_http_status', error)
    def record_provider_request(self, payload, call_id: int | None = None) -> None:
        # Сохраняет provider-specific request body без URL/API-key для точного воспроизведения параметров запроса.
        try:
            call_id = call_id or self.current_api_call_id()
            if call_id is None:
                return
            with self._lock:
                call_dir = self._call_dir_unlocked(call_id)
                if call_dir:
                    call = self._calls[call_id]
                    call['provider_started'] = True
                    try:
                        # aiohttp ClientSession использует стандартный json.dumps для json=payload; это размер JSON body до HTTP framing/compression.
                        call['provider_request_json_bytes'] = len(json.dumps(payload).encode('utf-8'))
                    except (TypeError, ValueError, UnicodeEncodeError):
                        call['provider_request_json_bytes'] = None
                    if self.level == 'verbose':
                        self._atomic_write_json_unlocked(call_dir / 'provider_request.json', payload)
                    self._write_call_meta_unlocked(call_id)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('record_provider_request', error)
    def record_provider_response(self, raw_text: str, *, usage: dict | None = None, transport_meta: dict | None = None, call_id: int | None = None) -> None:
        # Сохраняет точный raw provider payload/stream, включая данные, полученные до transport failure.
        try:
            call_id = call_id or self.current_api_call_id()
            if call_id is None:
                return
            with self._lock:
                call_dir = self._call_dir_unlocked(call_id)
                if not call_dir:
                    return
                if self.level == 'verbose':
                    self._write_text_unlocked(call_dir / 'provider_response.raw.txt', raw_text or '')
                call = self._calls[call_id]
                call['provider_started'] = True
                if usage:
                    call['usage'] = self._sanitize(usage)
                if transport_meta:
                    if self.level == 'verbose':
                        self._atomic_write_json_unlocked(call_dir / 'transport.json', transport_meta)
                self._write_call_meta_unlocked(call_id)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('record_provider_response', error)
    def record_text_artifact(self, filename: str, text: str, call_id: int | None = None) -> None:
        # Сохраняет именованный processing artifact внутри attempt directory без возможности выйти за его пределы.
        try:
            call_id = call_id or self.current_api_call_id()
            if call_id is None:
                return
            safe_name = Path(filename).name
            if not safe_name or safe_name in {'.', '..'}:
                raise ValueError('Некорректное имя diagnostic artifact.')
            with self._lock:
                call_dir = self._call_dir_unlocked(call_id)
                if call_dir and (self.level == 'verbose' or any(marker in safe_name.lower() for marker in ('error', 'partial', 'failed'))):
                    self._write_text_unlocked(call_dir / safe_name, text or '')
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('record_text_artifact', error)
    def finish_api_success(self, call_id: int | None, response_text: str) -> None:
        # Фиксирует transport-success и извлеченный model answer до любой последующей validation.
        try:
            if call_id is None:
                return
            with self._lock:
                call_dir = self._call_dir_unlocked(call_id)
                if not call_dir:
                    return
                if self.level != 'errors':
                    self._write_text_unlocked(call_dir / 'response.txt', response_text or '')
                call = self._calls[call_id]
                call['provider_started'] = True
                call['transport_status'] = 'success'
                call['final_status'] = 'api_success'
                call['response_chars'] = len(response_text or '')
                self._finish_timing_unlocked(call)
                self._write_call_meta_unlocked(call_id)
                self._write_summary_unlocked()
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('finish_api_success', error)
    def finish_api_error(self, call_id: int | None, error: BaseException, original_error: BaseException | None = None) -> None:
        # Фиксирует classified exception и не теряет partial model text исходной ошибки при повторной классификации.
        try:
            if call_id is None:
                return
            with self._lock:
                call_dir = self._call_dir_unlocked(call_id)
                if not call_dir:
                    return
                source_error = original_error or error
                partial_text = getattr(source_error, 'partial_text', '') or getattr(error, 'partial_text', '')
                if partial_text:
                    self._write_text_unlocked(call_dir / 'response.txt', partial_text)
                    self._write_text_unlocked(call_dir / 'response.partial.txt', partial_text)
                call = self._calls[call_id]
                local_admission_blocked = any(decision.startswith('rpd_budget_blocked') for decision in call.get('decisions', []))
                call['transport_status'] = 'not_started' if local_admission_blocked else 'error'
                call['final_status'] = 'blocked' if local_admission_blocked else 'api_error'
                call['response_chars'] = len(partial_text or '')
                call['partial_reason'] = getattr(source_error, 'reason', None) or getattr(error, 'reason', None)
                call['exception_type'] = type(error).__name__
                call['exception_message'] = str(error)
                if original_error is not None and type(original_error) is not type(error):
                    call['original_exception_type'] = type(original_error).__name__
                    call['original_exception_message'] = str(original_error)
                self._finish_timing_unlocked(call)
                self._write_call_meta_unlocked(call_id)
                self._write_summary_unlocked()
        except _DIAGNOSTIC_ERRORS as diagnostics_error:
            self._note_error('finish_api_error', diagnostics_error)
    def annotate_api_call(self, call_id: int | None = None, *, stage: str, status: str | None = None, reason: str | None = None, decision: str | None = None, details: dict | None = None) -> None:
        # Добавляет machine-readable validation/recovery decision к конкретному provider response.
        try:
            call_id = call_id or self.current_api_call_id()
            if call_id is None:
                return
            with self._lock:
                call_dir = self._call_dir_unlocked(call_id)
                if not call_dir:
                    return
                record = {
                    'timestamp': self._timestamp(),
                    'stage': stage,
                    'status': status,
                    'reason': reason,
                    'decision': decision,
                    'details': details or {},
                }
                self._append_jsonl_unlocked(call_dir / 'validation.jsonl', record)
                call = self._calls[call_id]
                if status:
                    call['final_status'] = status
                if reason:
                    call['validation_reason'] = reason
                if decision:
                    call['decisions'].append(decision)
                call.setdefault('annotations', []).append({
                    'stage': stage, 'status': status, 'reason': reason, 'decision': decision, 'details': self._sanitize(details or {}),
                })
                self._write_call_meta_unlocked(call_id)
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('annotate_api_call', error)
    def _packing_telemetry_unlocked(self) -> dict:
        # Агрегирует eventual durable yield и дробную стоимость shared recovery requests по physical translation root.
        child_cost_by_root = {}
        repaired_missing_by_root = {}
        for call in self._calls.values():
            if not call.get('provider_started'):
                continue
            for annotation in call.get('annotations', []):
                if annotation.get('stage') != 'request_pack':
                    continue
                details = annotation.get('details') or {}
                roots = sorted({str(value) for value in details.get('root_request_ids', []) if value is not None})
                if roots:
                    shared_cost = 1.0 / len(roots)
                    for root in roots:
                        child_cost_by_root[root] = child_cost_by_root.get(root, 0.0) + shared_cost
                for root, atom_count in (details.get('repaired_missing_atoms_by_root') or {}).items():
                    root = str(root)
                    repaired_missing_by_root[root] = repaired_missing_by_root.get(root, 0) + max(0, int(atom_count or 0))
        buckets = {}
        roots = []
        for call_id, call in self._calls.items():
            if not call.get('provider_started') or call.get('call_type') != 'translation':
                continue
            coverage_annotations = [annotation for annotation in call.get('annotations', []) if annotation.get('stage') == 'coverage_reconciliation']
            if not coverage_annotations:
                continue
            atom_count = sum(int((annotation.get('details') or {}).get('source_atoms', 0) or 0) for annotation in coverage_annotations)
            missing_count = sum(len((annotation.get('details') or {}).get('missing_atoms') or ()) for annotation in coverage_annotations)
            if atom_count <= 0:
                continue
            root_key = str(call_id)
            repaired_missing = repaired_missing_by_root.get(root_key, 0)
            durable_atoms = min(atom_count, max(0, atom_count - missing_count + repaired_missing))
            if atom_count <= 20:
                label = '1-20'
            elif atom_count <= 40:
                label = '21-40'
            elif atom_count <= 60:
                label = '41-60'
            elif atom_count <= 80:
                label = '61-80'
            else:
                label = '81+'
            bucket = buckets.setdefault(label, {'provider_starts': 0, 'child_provider_starts': 0.0, 'durable_atoms': 0, 'source_atoms': 0, 'target_units': 0})
            bucket['provider_starts'] += 1
            bucket['child_provider_starts'] += child_cost_by_root.get(root_key, 0.0)
            bucket['durable_atoms'] += durable_atoms
            bucket['source_atoms'] += atom_count
            bucket['target_units'] = max(1, round(bucket['source_atoms'] / bucket['provider_starts']))
            roots.append({
                'root_request_id': root_key, 'source_atoms': atom_count, 'durable_atoms': durable_atoms,
                'child_provider_starts': child_cost_by_root.get(root_key, 0.0), 'repaired_missing_atoms': repaired_missing, 'bucket': label,
            })
        for bucket in buckets.values():
            bucket['child_provider_starts'] = round(bucket['child_provider_starts'], 4)
        return {'translation_size_buckets': buckets, 'roots': roots}
    def _quality_guard_telemetry_unlocked(self) -> dict:
        # Агрегирует цену batching и срабатывания новых scope/contamination guards по уже сохраненным provider annotations.
        metrics = {
            'translation_pack_requests': 0, 'translation_pack_items': 0, 'translation_pack_atoms': 0, 'translation_pack_source_chars': 0,
            'translation_scope_mismatches': 0, 'translation_contamination_suspect_items': 0,
            'repair_pack_requests': 0, 'repair_pack_items': 0, 'repair_accepted_items': 0, 'repair_rejected_items': 0,
            'repair_contamination_suspect_items': 0, 'repair_context_echo_items': 0, 'completeness_stabilized_items': 0, 'structural_phase_shift_window_items': 0,
        }
        for call in self._calls.values():
            if not call.get('provider_started'):
                continue
            for annotation in call.get('annotations', []):
                stage = annotation.get('stage')
                details = annotation.get('details') or {}
                if stage == 'scope_validation' and annotation.get('decision') == 'fail_closed_scope_mismatch':
                    metrics['translation_scope_mismatches'] += 1
                    continue
                if stage != 'request_pack':
                    continue
                pack_kind = str(details.get('pack_kind') or '')
                job_count = max(0, int(details.get('job_count', 0) or 0))
                if pack_kind == 'translation':
                    metrics['translation_pack_requests'] += 1
                    metrics['translation_pack_items'] += job_count
                    metrics['translation_pack_atoms'] += max(0, int(details.get('atom_count', 0) or 0))
                    metrics['translation_pack_source_chars'] += max(0, int(details.get('source_chars', 0) or 0))
                    metrics['translation_contamination_suspect_items'] += max(0, int(details.get('contamination_suspect_items', 0) or 0))
                    continue
                if pack_kind in {'missing', 'alignment', 'completeness'}:
                    metrics['repair_pack_requests'] += 1
                    metrics['repair_pack_items'] += job_count
                    accepted = max(0, int(details.get('accepted_jobs', 0) or 0))
                    rejected = max(0, int(details.get('failed_jobs', max(0, job_count - accepted)) or 0))
                    metrics['repair_accepted_items'] += accepted
                    metrics['repair_rejected_items'] += rejected
                    metrics['repair_contamination_suspect_items'] += max(0, int(details.get('contamination_suspect_jobs', 0) or 0))
                    rejection_counts = details.get('rejection_reason_counts') or {}
                    if isinstance(rejection_counts, dict):
                        metrics['repair_context_echo_items'] += max(0, int(rejection_counts.get('CONTEXT_ECHO', 0) or 0))
                    for evidence in details.get('debt_evidence') or ():
                        if not isinstance(evidence, dict):
                            continue
                        if isinstance(evidence.get('completeness_stabilization'), dict):
                            metrics['completeness_stabilized_items'] += 1
                        if isinstance(evidence.get('phase_shift_window'), dict):
                            metrics['structural_phase_shift_window_items'] += 1
        return metrics
    def packing_telemetry_snapshot(self) -> dict:
        # Возвращает текущую empirical packing telemetry для soft auto-tuning без влияния на hard admission limits.
        with self._lock:
            return self._packing_telemetry_unlocked()
    def summary_snapshot(self) -> dict:
        # Возвращает точные session-local provider starts и token usage без чтения diagnostic files.
        with self._lock:
            by_key = {}
            by_type = {}
            tokens_by_key = {}
            tokens_by_type = {}
            token_totals = {'prompt': 0, 'output': 0, 'thought': 0, 'total': 0}
            provider_starts = 0
            for call in self._calls.values():
                if not call.get('provider_started'):
                    continue
                provider_starts += 1
                key_suffix = call.get('api_key_suffix') or 'unknown'
                key_label = f'…{key_suffix}' if key_suffix != 'unknown' else key_suffix
                by_key[key_label] = by_key.get(key_label, 0) + 1
                call_type = call.get('call_type') or 'unknown'
                by_type[call_type] = by_type.get(call_type, 0) + 1
                usage = call.get('usage') or {}
                prompt_tokens = int(usage.get('promptTokenCount') or 0)
                output_tokens = int(usage.get('candidatesTokenCount') or 0)
                thought_tokens = int(usage.get('thoughtsTokenCount') or 0)
                total_tokens = int(usage.get('totalTokenCount') or (prompt_tokens + output_tokens + thought_tokens))
                token_totals['prompt'] += prompt_tokens
                token_totals['output'] += output_tokens
                token_totals['thought'] += thought_tokens
                token_totals['total'] += total_tokens
                key_tokens = tokens_by_key.setdefault(key_label, {'prompt': 0, 'output': 0, 'thought': 0, 'total': 0})
                type_tokens = tokens_by_type.setdefault(call_type, {'prompt': 0, 'output': 0, 'thought': 0, 'total': 0})
                for bucket in (key_tokens, type_tokens):
                    bucket['prompt'] += prompt_tokens
                    bucket['output'] += output_tokens
                    bucket['thought'] += thought_tokens
                    bucket['total'] += total_tokens
            return {
                'provider_requests': provider_starts,
                'request_attempts': len(self._calls),
                'requests_by_key': by_key,
                'requests_by_type': by_type,
                'token_totals': token_totals,
                'tokens_by_key': tokens_by_key,
                'tokens_by_type': tokens_by_type,
                'packing_telemetry': self._packing_telemetry_unlocked(),
                'quality_guard_telemetry': self._quality_guard_telemetry_unlocked(),
                'alignment_payload_telemetry': self._alignment_payload_telemetry_unlocked(),
            }
    def finish(self, reason: str, outcome: dict | None = None) -> None:
        # Помечает session завершенной и сохраняет независимые execution/quality итоги.
        try:
            with self._lock:
                self._finished_reason = reason
                self._finished_at = self._finished_at or self._timestamp()
                if outcome is not None:
                    self._session_outcome = self._sanitize(outcome)
                self._write_summary_unlocked()
        except _DIAGNOSTIC_ERRORS as error:
            self._note_error('finish', error)
    def _finish_timing_unlocked(self, call: dict) -> None:
        # Заполняет terminal timestamp и duration одного API-вызова внутри diagnostics lock.
        call['finished_at'] = self._timestamp()
        started = call.get('_started_monotonic')
        call['duration_ms'] = round((time.monotonic() - started) * 1000, 1) if started is not None else None
    def _write_call_meta_unlocked(self, call_id: int) -> None:
        # Перезаписывает компактный meta.json без внутренних monotonic/runtime полей.
        call = dict(self._calls[call_id])
        call.pop('_started_monotonic', None)
        call_dir = Path(call.pop('directory'))
        self._atomic_write_json_unlocked(call_dir / 'meta.json', call)
    def _write_summary_unlocked(self) -> None:
        # Пересчитывает агрегаты session из in-memory call journal после каждого существенного изменения.
        by_type = {}
        by_provider_type = {}
        by_transport = {}
        by_final = {}
        by_decision = {}
        by_http_status = {}
        by_error = {}
        provider_starts = 0
        local_admission_blocked = 0
        token_totals = {'prompt': 0, 'output': 0, 'thought': 0, 'total': 0}
        for call in self._calls.values():
            by_type[call['call_type']] = by_type.get(call['call_type'], 0) + 1
            by_transport[call['transport_status']] = by_transport.get(call['transport_status'], 0) + 1
            by_final[call['final_status']] = by_final.get(call['final_status'], 0) + 1
            if call.get('http_status') is not None:
                key = str(call['http_status'])
                by_http_status[key] = by_http_status.get(key, 0) + 1
            if call.get('exception_type'):
                key = call['exception_type']
                by_error[key] = by_error.get(key, 0) + 1
            if call.get('provider_started'):
                provider_starts += 1
                by_provider_type[call['call_type']] = by_provider_type.get(call['call_type'], 0) + 1
            if any(decision.startswith('rpd_budget_blocked') for decision in call.get('decisions', [])):
                local_admission_blocked += 1
            for decision in call.get('decisions', []):
                by_decision[decision] = by_decision.get(decision, 0) + 1
            usage = call.get('usage') or {}
            token_totals['prompt'] += int(usage.get('promptTokenCount') or 0)
            token_totals['output'] += int(usage.get('candidatesTokenCount') or 0)
            token_totals['thought'] += int(usage.get('thoughtsTokenCount') or 0)
            token_totals['total'] += int(usage.get('totalTokenCount') or 0)
        summary = {
            'session_id': self.session_id,
            'started_at': self.started_at.isoformat(timespec='milliseconds'),
            'finished_at': self._finished_at,
            'finish_reason': self._finished_reason,
            'elapsed_seconds': round(time.monotonic() - self._started_monotonic, 3),
            'events': self._event_count,
            'api_calls': provider_starts,
            'request_attempts': len(self._calls),
            'provider_starts': provider_starts,
            'local_admission_blocked': local_admission_blocked,
            'by_call_type': by_type,
            'by_provider_call_type': by_provider_type,
            'by_transport_status': by_transport,
            'by_final_status': by_final,
            'by_decision': by_decision,
            'by_http_status': by_http_status,
            'by_error_type': by_error,
            'token_totals': token_totals,
            'packing_telemetry': self._packing_telemetry_unlocked(),
            'alignment_payload_telemetry': self._alignment_payload_telemetry_unlocked(),
            'session_outcome': self._session_outcome,
        }
        self._atomic_write_json_unlocked(self.session_dir / 'summary.json', summary)