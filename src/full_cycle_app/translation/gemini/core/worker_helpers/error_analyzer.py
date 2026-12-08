# Импорт перечислений для классификации ошибок и команд
from full_cycle_app.translation.gemini.api.errors import ErrorType, WorkerAction
# Импорт конкретных классов исключений для их анализа
from full_cycle_app.translation.gemini.api.errors import (
    ContentFilterError,
    LocationBlockedError,
    ModelNotFoundError,
    RateLimitExceededError,
    RequestBudgetExceededError,
    TemporaryRateLimitError,
    NetworkError,
    TransportStalledError,
    ProviderUnavailableError,
    OperationCancelledError,
    ProvenanceConflictError,
    ValidationFailedError,
    ProviderRequestError,
    PartialGenerationError,
    TranslationValidationRecoveryExhaustedError, ApiKeyAuthenticationError
)
from full_cycle_app.translation.gemini.core.queue.helpers import _fresh_retry_used
class ErrorAnalyzer:
    # --- Конфигурация правил отказов ---
    FAILURE_RULES = {
        ErrorType.PARTIAL_GENERATION:   {'max_attempts': 3, 'allows_chunking': False},
        ErrorType.VALIDATION:           {'max_attempts': 3, 'allows_chunking': True},
        ErrorType.PROVIDER_UNAVAILABLE: {'max_attempts': 0, 'allows_chunking': False},
        ErrorType.NETWORK:              {'max_attempts': 0, 'allows_chunking': False},
        ErrorType.CONTENT_FILTER:       {'max_attempts': 2, 'allows_chunking': False},
        ErrorType.INTERNAL_INVARIANT:   {'max_attempts': 1, 'allows_chunking': False},
        ErrorType.API_ERROR:            {'max_attempts': 2, 'allows_chunking': True},
        ErrorType.CANCEL:               {'max_attempts': 0, 'allows_chunking': False},
    }
    # Общий лимит РАЗНЫХ типов ошибок
    TOTAL_ATTEMPTS_LIMIT = 4
    def __init__(self, worker_instance):
        # Сохраняет worker dependencies и локальный счетчик сетевых предупреждений.
        self.worker = worker_instance
        self.task_manager = self.worker.task_manager
        self.network_warnings = 0
    @staticmethod
    def _terminal_recovery_checkpoint(task_payload) -> bool:
        # Распознаёт durable recovery payload, для которого повтор всей задачи уже не добавляет новых данных.
        if not isinstance(task_payload, (list, tuple)) or not task_payload:
            return False
        metadata_index = 8 if task_payload[0] == 'epub_chunk' else 3 if task_payload[0] == 'epub' else None
        if metadata_index is None or len(task_payload) <= metadata_index or not isinstance(task_payload[metadata_index], dict):
            return False
        checkpoint = task_payload[metadata_index].get('recovery_checkpoint')
        if not isinstance(checkpoint, dict):
            return False
        mode = checkpoint.get('mode')
        if mode in {'split_v2', 'local_repair', 'unit_json_repair'}:
            return True
        # coverage_v2 становится terminal-only именно после deferred debt handoff.
        return bool(mode == 'coverage_v2' and checkpoint.get('deferred_recovery') is True)

    @staticmethod
    def _transient_cause_line(exc, *, model_id: str, kind: str) -> str:
        # Формирует точную, но безопасную первопричину без API key/user text payload.
        parts = [f"kind={kind}", f"model={model_id or '-'}", f"error={type(exc).__name__}"]
        http_status = getattr(exc, 'http_status', None)
        provider_status = getattr(exc, 'provider_status', None)
        provider_reason = getattr(exc, 'provider_reason', None)
        failure_stage = getattr(exc, 'failure_stage', None)
        transport_stage = getattr(exc, 'transport_stage', None)
        reason = getattr(exc, 'reason', None)
        if http_status is not None:
            parts.append(f"http={http_status}")
        if provider_status:
            parts.append(f"status={provider_status}")
        if provider_reason:
            parts.append(f"reason={provider_reason}")
        if failure_stage:
            parts.append(f"stage={failure_stage}")
        elif transport_stage:
            parts.append(f"stage={transport_stage}")
        if reason and not provider_reason:
            parts.append(f"reason={reason}")
        message = str(exc or '').replace('\n', ' ').strip()
        if len(message) > 320:
            message = message[:317] + '...'
        if message:
            parts.append(f"message={message}")
        return "[TRANSIENT-CAUSE] " + " | ".join(parts)

    @staticmethod
    def _deferred_finalize_only(task_payload) -> bool:
        if not isinstance(task_payload, (list, tuple)) or not task_payload:
            return False
        metadata_index = 8 if task_payload[0] == 'epub_chunk' else 3 if task_payload[0] == 'epub' else None
        if metadata_index is None or len(task_payload) <= metadata_index or not isinstance(task_payload[metadata_index], dict):
            return False
        checkpoint = task_payload[metadata_index].get('recovery_checkpoint')
        return bool(
            isinstance(checkpoint, dict)
            and checkpoint.get('deferred_recovery') is True
            and checkpoint.get('finalize_only') is True
        )
    def analyze_and_act(self, exc, task_info: tuple, task_history: dict):
        # Выбирает terminal/retry действие и не запускает второй полный цикл после исчерпанного processor recovery.
        task_id, task_payload = task_info
        task_name = self.task_manager._get_task_display_name(task_payload)
        # --- Шаг 1: Определяем исходный тип ошибки и тип для записи в историю ---
        error_for_rules = self._classify_exception(exc)
        error_for_history = error_for_rules
        terminal_checkpoint = isinstance(exc, ValidationFailedError) and self._terminal_recovery_checkpoint(task_payload)
        terminal_message = isinstance(exc, ValidationFailedError) and 'terminal debt results' in str(exc).lower()
        deferred_finalize_only = self._deferred_finalize_only(task_payload)
        if isinstance(exc, TranslationValidationRecoveryExhaustedError) or terminal_checkpoint or terminal_message:
            self.network_warnings = 0
            self.worker._post_event('api_connection_healthy')
            self._record_and_log_failure(task_info, error_for_history)
            # После terminal deferred recovery разрешаем ровно ОДИН fresh перевод всей EPUB-главы.
            # Старые debt results будут удалены worker-ом перед requeue, чтобы новый coverage не видел прошлые terminal rows.
            fresh_eligible = bool(deferred_finalize_only and task_payload and task_payload[0] == 'epub')
            if fresh_eligible:
                if _fresh_retry_used(task_payload):
                    self.worker._post_event('log_message', {'message': (
                        f"[FRESH-RETRY] '{task_name}': единственный свежий полный повтор уже использован; "
                        "следующий full translation запрещен, задача завершится ошибкой."
                    )})
                else:
                    budget_check = getattr(self.worker, '_fresh_translation_retry_budget_status', None)
                    budget_ok, available, required = budget_check() if callable(budget_check) else (False, None, 1)
                    if budget_ok:
                        budget_text = f"доступно {available} RPD, требуется минимум {required}" if available is not None else "RPD admission будет повторно проверен scheduler-ом"
                        self.worker._post_event('log_message', {'message': (
                            f"[FRESH-RETRY] '{task_name}': terminal targeted recovery не доказал полноту; "
                            f"разрешен один свежий полный перевод ({budget_text})."
                        )})
                        return WorkerAction.RETRY_FRESH_ONCE, error_for_history, exc
                    self.worker._post_event('log_message', {'message': (
                        f"[FRESH-RETRY] '{task_name}': свежий полный повтор пропущен из-за RPD reserve "
                        f"(доступно {available}, требуется {required})."
                    )})
            # Не-deferred recovery и второй terminal fresh pass сохраняют прежний fail-closed путь.
            can_chunk = (
                not deferred_finalize_only
                and task_payload[0] == 'epub'
                and getattr(self.worker, 'chunk_on_error', False)
                and not task_history.get('force_chunked', False)
            )
            if deferred_finalize_only:
                message = (
                    f"[RECOVERY-LOCAL] '{task_name}': targeted recovery завершен, но локальная финализация не доказала полноту; "
                    "дополнительный полный перевод/chunking не запускается."
                )
            else:
                message = f"[RECOVERY] Локальный recovery для '{task_name}' исчерпан; внешний полный retry пропущен."
            self.worker._post_event('log_message', {'message': message})
            action = WorkerAction.FAIL_AND_ATTEMPT_CHUNK if can_chunk else WorkerAction.FAIL_PERMANENTLY
            return action, error_for_history, exc
        # --- Шаг 2: "Умная" переклассификация и эскалация ---
        if error_for_rules == ErrorType.PARTIAL_GENERATION:
            recovery_checkpoint = getattr(exc, 'recovery_checkpoint', None)
            if isinstance(recovery_checkpoint, dict) and recovery_checkpoint.get('mode') == 'coverage_v2':
                self.network_warnings = 0
                self.worker._post_event('api_connection_healthy')
                self.worker._post_event('log_message', {'message': f"[COVERAGE-RECOVERY] Сохранен доказанный partial coverage для '{task_name}'; следующий worker продолжит только debt, без повторного full translation."})
                return WorkerAction.RETRY_NON_COUNTABLE, error_for_rules, exc
            partial_text = getattr(exc, 'partial_text', '')
            reason = getattr(exc, 'reason', 'OTHER').upper()
            is_first_attempt = (task_payload[0] == 'epub') or (task_payload[0] == 'epub_chunk' and len(task_payload) <= 8)
            if not partial_text.strip() and is_first_attempt:
                # ЭСКАЛАЦИЯ: Пустой хвост на первой попытке. Перезаписываем ошибку для правил.
                new_error = ErrorType.CONTENT_FILTER if reason in ["SAFETY", "PROHIBITED_CONTENT"] else ErrorType.API_ERROR
                error_for_rules = new_error
                error_for_history = new_error
            elif reason in ["SAFETY", "PROHIBITED_CONTENT"]:
                # ПЕРЕКЛАССИФИКАЦИЯ ДЛЯ ИСТОРИИ: Хвост есть, но причина - фильтр.
                error_for_history = ErrorType.CONTENT_FILTER
        # --- Шаг 3: Получаем правила для error_for_rules ---
        rule = self.FAILURE_RULES.get(error_for_rules, {'max_attempts': 1})
        max_attempts = rule['max_attempts']
        # --- Шаг 4: Обработка не-счетных и фатальных ошибок (используем error_for_rules) ---
        if error_for_rules == ErrorType.REQUEST_BUDGET:
            if getattr(exc, 'remaining', None) is not None and exc.remaining <= 0:
                key_manager = getattr(self.worker, 'api_key_manager', None)
                mark_exhausted = getattr(key_manager, 'mark_key_exhausted', None)
                if callable(mark_exhausted):
                    mark_exhausted(getattr(self.worker, 'api_key', ''))
                graceful_shutdown = getattr(self.worker, 'initiate_graceful_shutdown', None)
                if callable(graceful_shutdown):
                    graceful_shutdown()
                else:
                    self.worker.is_shutting_down = True
            self.worker._post_event('log_message', {'message': f"[RPD] Локальный request budget исчерпан для '{task_name}'; задача возвращается в очередь без расходования попытки."})
            return WorkerAction.RETRY_NON_COUNTABLE, error_for_rules, exc
        if error_for_rules in [ErrorType.GEOBLOCK, ErrorType.QUOTA_EXCEEDED, ErrorType.AUTHENTICATION, ErrorType.MODEL_NOT_FOUND, ErrorType.PROVIDER_REQUEST]:
            payload = {"type": error_for_rules.name.lower(), "model_id": self.worker.model_id, "exception": exc}
            self.worker._post_event('fatal_error', {'payload': payload})
            return WorkerAction.ABORT_WORKER, error_for_rules, exc
        if error_for_rules == ErrorType.TEMPORARY_LIMIT:
            delay = getattr(exc, 'delay_seconds', 61)
            request_scheduler = getattr(exc, 'request_scheduler', self.worker.rpm_limiter)
            current_rpm = getattr(exc, 'scheduler_rpm_before', request_scheduler.get_rpm())
            if not getattr(exc, 'scheduler_rpm_penalty_applied', False):
                request_scheduler.decrease_rpm(percentage=25)
                request_scheduler.update_last_request_time(delay)
            new_rpm = request_scheduler.get_rpm()
            self.worker._post_event('temporary_limit_warning_received', {'delay_seconds': delay, 'original_exception': exc, "model_id": self.worker.model_id})
            log_message = (f"🟡 API запросил паузу для ключа …{self.worker.worker_id[-4:]} на {delay} секунд.")
            if current_rpm > new_rpm:
                log_message += (f"\n    ➡️ Действие: RPM автоматически снижен с {current_rpm} до {new_rpm}.")
            self.worker._post_event('log_message', {'message': log_message})
            return WorkerAction.RETRY_NON_COUNTABLE, error_for_rules, exc
        if error_for_rules in [ErrorType.PROVIDER_UNAVAILABLE, ErrorType.NETWORK]:
            self.network_warnings = self.network_warnings + 1
            network_state = getattr(exc, 'network_controller_state', {}) or {}
            delay = max(float(getattr(exc, 'delay_seconds', 0) or 0), float(network_state.get('circuit_remaining', 0) or 0))
            transient_kind = (
                'provider_unavailable' if error_for_rules == ErrorType.PROVIDER_UNAVAILABLE
                else 'transport_stalled' if isinstance(exc, TransportStalledError) or str(getattr(exc, 'reason', '') or '').upper() == 'TRANSPORT_STALLED'
                else 'network'
            )
            failure_model_id = str(getattr(exc, 'model_id', None) or getattr(self.worker, 'model_id', '') or '')
            self.worker._post_event('log_message', {'message': self._transient_cause_line(
                exc, model_id=failure_model_id, kind=transient_kind,
            )})
            failover_info = {}
            if error_for_rules == ErrorType.PROVIDER_UNAVAILABLE:
                failover_hook = getattr(getattr(self.worker, 'api_handler_instance', None), 'note_provider_transient', None)
                if callable(failover_hook):
                    try:
                        failover_info = failover_hook(exc) or {}
                    except Exception as failover_error:
                        self.worker._post_event('log_message', {'message': f"[MODEL-FAILOVER] policy error: {type(failover_error).__name__}: {failover_error}"})
            checkpoint = getattr(exc, 'recovery_checkpoint', None)
            coverage = checkpoint.get('coverage') if isinstance(checkpoint, dict) and checkpoint.get('mode') == 'coverage_v2' else None
            saved_segments = len((coverage or {}).get('segments') or ()) if isinstance(coverage, dict) else 0
            expected_segments = len((coverage or {}).get('atom_scope') or ()) if isinstance(coverage, dict) else 0
            self.worker._post_event('provider_transient_warning_received', {
                'kind': transient_kind,
                'delay_seconds': delay,
                'original_exception': exc,
                'model_id': failure_model_id,
                'active_model_id': failover_info.get('active_model_id') or getattr(self.worker, 'model_id', None),
                'model_failover': failover_info,
                'saved_segments': saved_segments,
                'expected_segments': expected_segments,
                'has_recovery_checkpoint': isinstance(checkpoint, dict),
            })
            state = network_state.get('health_state') or network_state.get('state', 'degraded')
            max_inflight = network_state.get('max_inflight')
            if error_for_rules == ErrorType.PROVIDER_UNAVAILABLE:
                message = f"🌐 Gemini временно недоступен. Ключ не штрафуется; повтор без расходования попытки задачи, пауза до {delay:.1f}с."
                if failover_info.get('switched'):
                    message += (
                        f" [MODEL-FAILOVER] {failover_info.get('failure_model_id')} → {failover_info.get('active_model_id')} "
                        f"после {failover_info.get('threshold')} последовательных provider-сбоев; fallback остаётся активным до конца сессии."
                    )
                elif failover_info.get('enabled') and failover_info.get('next_model_id') and not failover_info.get('stale_failure'):
                    message += (
                        f" Failover streak {failover_info.get('streak')}/{failover_info.get('threshold')} "
                        f"для {failover_info.get('failure_model_id')}; следующий fallback: {failover_info.get('next_model_id')}."
                    )
                elif failover_info.get('stale_failure'):
                    message += " Поздний сбой старой модели не влияет на уже активный fallback."
            elif transient_kind == 'transport_stalled':
                stage = str(getattr(exc, 'transport_stage', None) or getattr(exc, 'reason', None) or 'UNKNOWN')
                message = (
                    f"⏳ Транспорт завис (stage={stage}); OFFLINE не подтвержден. "
                    f"Ключ не штрафуется; повтор без расходования попытки задачи, пауза до {delay:.1f}с."
                )
            elif max_inflight is None:
                message = f"🌐 Сетевой сбой. Ключ не штрафуется; запрос будет повторен без расходования попытки задачи, пауза до {delay:.1f}с."
            else:
                message = f"🌐 Сетевой сбой ({state}). Ключ не штрафуется; повтор без расходования попытки задачи, inflight={max_inflight}, пауза до {delay:.1f}с."
            if saved_segments:
                total_text = f"/{expected_segments}" if expected_segments else ""
                message += f" Сохранено сегментов: {saved_segments}{total_text}; полный перевод повторно не запускается."
            self.worker._post_event('log_message', {'message': message})
            return WorkerAction.RETRY_NON_COUNTABLE, error_for_rules, exc
        if error_for_rules in [ErrorType.VALIDATION, ErrorType.CONTENT_FILTER, ErrorType.PARTIAL_GENERATION]:
            self.network_warnings = 0
            self.worker._post_event('api_connection_healthy')
        if error_for_rules == ErrorType.CANCEL:
            self._record_and_log_failure(task_info, error_for_history)
            return WorkerAction.RETRY_NON_COUNTABLE, error_for_rules, exc
        if error_for_rules == ErrorType.INTERNAL_INVARIANT:
            self._record_and_log_failure(task_info, error_for_history)
            return self._log_and_fail_permanently(task_name, error_for_history, exc)
        if _fresh_retry_used(task_payload):
            checkpoint = getattr(exc, 'recovery_checkpoint', None)
            if isinstance(checkpoint, dict):
                self.worker._post_event('log_message', {'message': (
                    f"[FRESH-RETRY] '{task_name}': fresh translation дал recoverable checkpoint; "
                    "продолжаю только targeted/local recovery без второго полного перевода."
                )})
                return WorkerAction.RETRY_NON_COUNTABLE, error_for_history, exc
            self._record_and_log_failure(task_info, error_for_history)
            self.worker._post_event('log_message', {'message': (
                f"[FRESH-RETRY] '{task_name}': единственный свежий полный перевод завершился ошибкой {error_for_history.name}; "
                "дальнейшие countable full retries/chunking запрещены."
            )})
            return self._log_and_fail_permanently(task_name, error_for_history, exc)
        # --- Шаг 5: Принятие решения на основе СЧЕТНЫХ ошибок ---
        # Считаем попытки по error_for_rules.
        # Если error_for_history отличается, СУММИРУЕМ их счетчики,
        # чтобы учесть оба случая в общем лимите для текущего типа ошибки.
        current_type_count = task_history.get('errors', {}).get(error_for_rules.name, 0)
        if error_for_rules.name != error_for_history.name:
            current_type_count += task_history.get('errors', {}).get(error_for_history.name, 0)
        total_attempts_count = task_history.get('total_count', 0)
        if (current_type_count + 1 >= max_attempts) or \
           (total_attempts_count + 1 >= self.TOTAL_ATTEMPTS_LIMIT):
            if total_attempts_count + 1 >= self.TOTAL_ATTEMPTS_LIMIT:
                self.worker._post_event('log_message', {'message': f"[ANALYZER] Превышен общий лимит ({self.TOTAL_ATTEMPTS_LIMIT}) попыток для задачи '{task_name}'."})
            # Записываем в историю финальный, самый точный тип ошибки
            self._record_and_log_failure(task_info, error_for_history)
            return self._decide_final_action(task_name, task_payload, task_history, exc, error_for_history)
        # --- Шаг 6: Если все лимиты в норме, даем команду на повтор ---
        self._record_and_log_failure(task_info, error_for_history)
        return WorkerAction.RETRY_COUNTABLE, error_for_history, exc
    def _record_and_log_failure(self, task_info: tuple, error_type: ErrorType):
        """Атомарно записывает ошибку в БД и выводит в лог красивое сообщение."""
        if error_type == ErrorType.CANCEL or error_type == ErrorType.GEOBLOCK or error_type == ErrorType.MODEL_NOT_FOUND:
            return
        # 1. Записываем в БД
        self.task_manager.record_failure(task_info, error_type.name)
        # 2. Готовим красивый лог
        task_name = self.task_manager._get_task_display_name(task_info[1])
        history = self.task_manager.get_failure_history(task_info)
        total_count = history.get('total_count', 0)
        log_message = ""
        if error_type == ErrorType.CONTENT_FILTER:
            log_message = f"🛡️ ФИЛЬТР: Зарегистрирована блокировка контента для '{task_name}' (всего: {total_count})."
        elif error_type == ErrorType.VALIDATION:
            log_message = f"📋 ВАЛИДАЦИЯ: Зарегистрирована ошибка структуры ответа для '{task_name}' (всего: {total_count})."
        else:
            # Стандартное сообщение для всех остальных ошибок
            log_message = f"[TASK] Зарегистрирована ошибка для '{task_name}' (тип: {error_type.name}, всего: {total_count})."
        self.worker._post_event('log_message', {'message': log_message})
    def _decide_final_action(self, task_name, task_payload: tuple, task_history: dict, last_exc, final_error_type: ErrorType):
        # Выбирает Plan B с учетом как исторических, так и текущей финальной ошибки.
        """
        ФИНАЛЬНАЯ ВЕРСИЯ. Правильно определяет чанки и запрещает для них "План Б".
        Безопасно получает chunk_on_error.
        Версия 11.0: Расформировывает проваленные пакеты.
        """
        task_type = task_payload[0]
        chunk_on_error_enabled = getattr(self.worker, 'chunk_on_error', False)
        is_chunkable_task_type = (task_type == 'epub')
        was_force_chunked = task_history.get('force_chunked', False)
        if not (is_chunkable_task_type and chunk_on_error_enabled) or was_force_chunked:
            return self._log_and_fail_permanently(task_name, final_error_type, last_exc)
        error_names_in_history = task_history.get('errors', {}).keys()
        final_rule = self.FAILURE_RULES.get(final_error_type)
        can_try_chunking = bool(final_rule and final_rule.get('allows_chunking', False))
        if error_names_in_history:
            for error_name in error_names_in_history:
                try:
                    rule = self.FAILURE_RULES.get(ErrorType[error_name])
                    if rule and rule.get('allows_chunking', False):
                        can_try_chunking = True
                        break # Достаточно одного разрешения
                except (KeyError, AttributeError): pass
        if can_try_chunking:
            log_message = (
                f"❗️ПРОВАЛ ПОПЫТОК для '{task_name}'.\n"
                f"    Последняя ошибка: ({self._classify_exception(last_exc).name}): {str(last_exc)}\n"
                f"    ➡️ Действие: Запуск ПЛАНА Б (принудительное разделение на части)."
            )
            self.worker._post_event('log_message', {'message': log_message})
            return WorkerAction.FAIL_AND_ATTEMPT_CHUNK, self._classify_exception(last_exc), last_exc
        else:
            return self._log_and_fail_permanently(task_name, final_error_type, last_exc)
    def _log_and_fail_permanently(self, task_name, error_type, exc):
        """Вспомогательная функция для логирования и возврата окончательного провала."""
        # --- Лаконичные сообщения для конкретных ошибок ---
        if error_type == ErrorType.CONTENT_FILTER:
            log_message = f"🛡️ ФИЛЬТР: Задача '{task_name}' окончательно заблокирована политикой безопасности."
        elif error_type == ErrorType.VALIDATION:
            log_message = f"📋 ВАЛИДАЦИЯ: Задача '{task_name}' провалена из-за структурных ошибок в ответе API: {str(exc)}"
        elif error_type == ErrorType.INTERNAL_INVARIANT:
            log_message = f"❌ ВНУТРЕННИЙ ИНВАРИАНТ: Задача '{task_name}' остановлена без API retry и Плана Б: {str(exc)}"
        else:
            # Стандартное подробное сообщение для всех остальных ошибок
            log_message = (
                f"❌ ОКОНЧАТЕЛЬНЫЙ ПРОВАЛ ЗАДАЧИ: '{task_name}'\n"
                f"    Последняя ошибка ({error_type.name}): {str(exc)}"
            )
        if error_type == ErrorType.CANCEL or error_type == ErrorType.GEOBLOCK or error_type == ErrorType.MODEL_NOT_FOUND:
            return WorkerAction.RETRY_NON_COUNTABLE, error_type, exc
        self.worker._post_event('log_message', {'message': log_message})
        return WorkerAction.FAIL_PERMANENTLY, error_type, exc
    def _classify_exception(self, exc) -> ErrorType:
        # Классифицирует исключение по причине отказа, отделяя provider outage от transport и quota.
        if isinstance(exc, ProviderUnavailableError):
            return ErrorType.PROVIDER_UNAVAILABLE
        if isinstance(exc, NetworkError):
            return ErrorType.NETWORK
        if isinstance(exc, PartialGenerationError) and bool(getattr(exc, 'is_network_partial', False)):
            return ErrorType.NETWORK
        if isinstance(exc, ContentFilterError):
            return ErrorType.CONTENT_FILTER
        if isinstance(exc, LocationBlockedError):
            return ErrorType.GEOBLOCK
        if isinstance(exc, RequestBudgetExceededError):
            return ErrorType.REQUEST_BUDGET
        if isinstance(exc, ApiKeyAuthenticationError):
            return ErrorType.AUTHENTICATION
        if isinstance(exc, RateLimitExceededError):
            return ErrorType.QUOTA_EXCEEDED
        if isinstance(exc, PartialGenerationError):
            return ErrorType.PARTIAL_GENERATION
        if isinstance(exc, TemporaryRateLimitError):
            return ErrorType.TEMPORARY_LIMIT
        if isinstance(exc, ModelNotFoundError):
            return ErrorType.MODEL_NOT_FOUND
        if isinstance(exc, ProviderRequestError):
            return ErrorType.PROVIDER_REQUEST
        if isinstance(exc, ValidationFailedError):
            return ErrorType.VALIDATION
        if isinstance(exc, ProvenanceConflictError):
            return ErrorType.INTERNAL_INVARIANT
        if isinstance(exc, OperationCancelledError):
            return ErrorType.CANCEL
        # ----------------------------------------------
        return ErrorType.API_ERROR
