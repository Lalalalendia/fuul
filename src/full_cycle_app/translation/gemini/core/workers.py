# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# worker.py (v4.0 - Strategy Pattern Refactor)
# ---------------------------------------------------------------------------
# Этот файл реализует архитектуру с единым универсальным воркером,
# который использует паттерн "Стратегия" для работы с различными API.
# ---------------------------------------------------------------------------
import traceback
import sys
import threading
import uuid
import asyncio
import math
import time
from PyQt6 import QtCore, QtWidgets
from PyQt6.QtCore import QObject
# --- Импорты из сторонних библиотек ---
# --- Импорты из нашего проекта ---
from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.utils.text import validate_html_structure
from full_cycle_app.translation.gemini.utils.quality_pipeline import new_translation_budget_status
# Импорт ошибок
from full_cycle_app.translation.gemini.api.errors import (
    ErrorType, WorkerAction, SuccessSignal, GracefulShutdownInterrupt, OperationCancelledError,
    PartialGenerationError, RequestBudgetExceededError, TranslationDebtDeferredError,
    TemporaryRateLimitError, NetworkError, TransportStalledError, ProviderUnavailableError, ProvenanceConflictError,
    ValidationFailedError,
)
# Импорт ресурсов потока
from full_cycle_app.translation.gemini.api.base import get_worker_loop
# Импорт Фабрики
from full_cycle_app.translation.gemini.api.factory import get_api_handler_class
# ============================================================================
#  Вспомогательные классы (PromptBuilder и ResponseParser и ErrorAnalyzer и RPMLimiter)
# ============================================================================
from .worker_helpers.emerger_tasks import EmergencyTask
from .worker_helpers.task_factory import get_task_processor_class
from .worker_helpers.error_analyzer import ErrorAnalyzer
from .worker_helpers.rpm_limiter import RPMLimiter
from .worker_helpers.prompt_builder import PromptBuilder
from .worker_helpers.response_parser import ResponseParser
from .request_packing import (
    PackingBudget, TranslationPackCoordinator, build_debt_pack_prompt, debt_work_item, estimated_repair_runway,
    fair_worker_claim_limit, is_pre_provider_envelope_failure, pack_work_items, parse_debt_pack_response,
    repair_error_candidate_fingerprint, repair_error_code, repair_error_reason, split_request_pack,
)
from .queue.helpers import _payload_for_fresh_translation_retry
def _recovery_checkpoint_from_payload(payload):
    # Возвращает recovery checkpoint из metadata-хвоста EPUB payload без изменения legacy формата.
    if not payload:
        return None
    metadata_index = 3 if payload[0] == 'epub' else 8 if payload[0] == 'epub_chunk' else None
    if metadata_index is None or len(payload) <= metadata_index or not isinstance(payload[metadata_index], dict):
        return None
    checkpoint = payload[metadata_index].get('recovery_checkpoint')
    return checkpoint if isinstance(checkpoint, dict) else None
def _is_deferred_recovery_finalize_payload(payload) -> bool:
    # Deferred debt parent must be resumed only from durable checkpoint/results; it has zero translation request cost.
    checkpoint = _recovery_checkpoint_from_payload(payload)
    return bool(
        isinstance(checkpoint, dict)
        and checkpoint.get('deferred_recovery') is True
        and checkpoint.get('finalize_only') is True
    )

def _task_info_with_recovery_checkpoint(task_info, checkpoint):
    # Возвращает task_info с сериализуемым recovery metadata, заменяя legacy partial только после RPD handoff.
    if not task_info or not isinstance(checkpoint, dict):
        return task_info
    task_id, payload = task_info
    if not payload:
        return task_info
    metadata_index = 3 if payload[0] == 'epub' else 8 if payload[0] == 'epub_chunk' else None
    if metadata_index is None:
        return task_info
    payload_items = list(payload)
    metadata = dict(payload_items[metadata_index]) if len(payload_items) > metadata_index and isinstance(payload_items[metadata_index], dict) else {}
    metadata['recovery_checkpoint'] = dict(checkpoint)
    if len(payload_items) > metadata_index:
        payload_items[metadata_index] = metadata
        del payload_items[metadata_index + 1:]
    else:
        payload_items.append(metadata)
    return task_id, tuple(payload_items)
# ============================================================================
#  ЕДИНЫЙ УНИВЕРСАЛЬНЫЙ КЛАСС-ВОРКЕР
# ============================================================================
class UniversalWorker(QObject):
    def __init__(self, **kwargs):
        super().__init__()
        # 1. Получаем инструменты
        app = QtWidgets.QApplication.instance()
        self.bus = app.event_bus 
        # 2. Инструктаж (сначала определяем, кто мы такие)
        self.session_id = None
        self.worker_id = None
        self.is_shutting_down = False 
        self.is_cancelled = False
        self._scheduler_loop = None
        self._scheduler_wakeup = None
        self.emerger = EmergencyTask(self)
        # Полная настройка состояния
        self._initialize_worker_state(kwargs)
        # 3. Выход на связь (только когда всё готово!)
        self.bus.event_posted.connect(self.on_event)
    def _post_event(self, name: str, data: dict = None):
        # Публикует worker event и пишет sanitized копию в постоянный session diagnostics archive.
        """
        Просто и безопасно отправляет событие в шину из любого потока.
        Qt сам позаботится о межпоточной доставке.
        """
        event = {
            'event': name,
            'source': f'worker_{self.worker_id}',
            'worker_key': self.api_key,
            'session_id': self.session_id,
            'data': data or {}
        }
        diagnostics = getattr(self, 'run_diagnostics', None)
        if diagnostics:
            diagnostics.record_event(event)
        # Просто вызываем emit. Qt сделает все остальное.
        self.bus.event_posted.emit(event)
    def _initialize_worker_state(self, params: dict):
        # Инициализирует worker и подключает session-scoped per-key scheduler до создания API handler.
        """
        Инициализация состояния воркера.
        Сначала загружает ВСЕ переданные параметры как атрибуты,
        затем настраивает сложные компоненты.
        """
        app = QtWidgets.QApplication.instance()
        # --- 1. Приоритетная обработка Менеджеров (с Fallback на App) ---
        # Мы делаем это отдельно, чтобы если менеджер не передан в params, 
        # мы могли взять его из глобального app.
        self.settings_manager = params.get('settings_manager')
        if self.settings_manager is None:
            if hasattr(app, 'settings_manager'): 
                self.settings_manager = app.get_settings_manager()
        self.context_manager = params.get('context_manager')
        if self.context_manager is None:
            if hasattr(app, 'context_manager'): 
                self.context_manager = app.context_manager
        # TaskManager и ProjectManager обычно обязательны в params, но берем безопасно
        self.task_manager = params.get('task_manager', getattr(self, 'task_manager', None))
        self.project_manager = params.get('project_manager', getattr(self, 'project_manager', None))
        # --- 2. МАССОВЫЙ ИМПОРТ ПАРАМЕТРОВ ---
        # Копируем абсолютно всё из params в self.
        # Это гарантирует, что model_config, temperature, top_p и любые будущие настройки
        # автоматически станут доступны как self.model_config и т.д.
        # Исключаем менеджеры, чтобы не перезатереть логику fallback выше (хотя это не критично)
        exclude_keys = {'settings_manager', 'context_manager', 'task_manager', 'project_manager'}
        for key, value in params.items():
            if key not in exclude_keys:
                setattr(self, key, value)
        # --- 3. Нормализация специфических полей ---
        # (Приводим имена к внутреннему стандарту класса, если нужно)
        # RPM: приходит как 'rpm_limit', класс иногда хочет 'rpm_value'
        if hasattr(self, 'rpm_limit'):
            self.rpm_value = self.rpm_limit
        elif not hasattr(self, 'rpm_value'):
            self.rpm_value = 60
        # Brigade Size: приходит как 'max_concurrent_requests'
        if hasattr(self, 'max_concurrent_requests') and self.max_concurrent_requests and self.max_concurrent_requests > 0:
            self.brigade_size = self.max_concurrent_requests
        else:
            self.brigade_size = sys.maxsize
        # --- 4. Создание и настройка Компонентов ---
        # A. Provider config и единый scheduler bucket
        self.provider_config = api_config.api_providers()[self.api_provider_name]
        scheduler_getter = getattr(getattr(self, 'api_key_manager', None), 'get_request_scheduler', None)
        if callable(scheduler_getter):
            scheduler_provider_id = f'{self.session_id}|{self.api_provider_name}' if getattr(self, 'session_id', None) else self.api_provider_name
            self.rpm_limiter = scheduler_getter(
                scheduler_provider_id,
                getattr(self, 'api_key', ''),
                getattr(self, 'model_id', ''),
                self.rpm_value,
            )
        else:
            self.rpm_limiter = RPMLimiter(rpm_limit=self.rpm_value)
        self.api_request_scheduler = self.rpm_limiter
        # B. API Handler
        handler_name = self.provider_config["handler_class"]
        try:
            handler_class = get_api_handler_class(handler_name)
        except ValueError as e:
            raise ValueError(f"Не удалось загрузить стратегию API: {e}")
        self.api_handler_instance = handler_class(self)
        # C. PromptBuilder
        self.prompt_builder = PromptBuilder(
            getattr(self, 'custom_prompt', ''),
            self.context_manager,
            getattr(self, 'use_system_instruction', False),
        )
        self.prompt_builder.context_preflight = dict(getattr(self, 'prompt_context_preflight', None) or {})
        self.translation_pack_coordinator = TranslationPackCoordinator(self)
        # D. ResponseParser
        validator_function = validate_html_structure if not getattr(self, "force_accept", False) else None
        self.response_parser = ResponseParser(
            worker=self,
            log_callback=lambda msg: self._post_event('log_message', {'message': msg}),
            project_manager=self.project_manager,
            task_manager=self.task_manager,
            validator_func=validator_function,
            prompt_builder=self.prompt_builder
        )
        # E. ErrorAnalyzer
        self.error_analyzer = ErrorAnalyzer(self)
        # Сброс флагов завершения
        self.is_shutting_down = False
        self.is_cancelled = False
    @QtCore.pyqtSlot(dict)
    def on_event(self, event: dict):
        # Обрабатывает только stop/graceful события текущей worker session без несуществующего revival-path.
        """
        Слушает шину. Обернуто в защиту от race-condition при уничтожении воркера.
        """
        try:
            # --- БЛОК 1: ПОЛУЧЕНИЕ И ВАЛИДАЦИЯ СОСТОЯНИЯ ВОРКЕРА ---
            # Пытаемся скопировать критичные данные в локальные переменные.
            # Если self уже разрушается и атрибутов нет -> вылетит в except AttributeError
            current_session_id = self.session_id 
            current_worker_id = self.worker_id 
            # ВАЖНО: Если атрибут есть, но он None или "", воркер - зомби.
            # Мы не должны обрабатывать никакие события, мы должны умереть.
            if not current_session_id:
                self.cancel()
                return 
            # --- БЛОК 2: ФИЛЬТРАЦИЯ СОБЫТИЯ ---
            incoming_session_id = event.get('session_id')
            # Если у события есть ID сессии, и он НЕ совпадает с нашим -> это не нам
            if incoming_session_id and incoming_session_id != current_session_id:
                return 
            # --- БЛОК 3: ОБРАБОТКА ЛОГИКИ ---
            event_name = event.get('event')
            # 1. Глобальная остановка
            if event_name == 'stop_session_requested':
                if not self.is_cancelled and not self.is_shutting_down:
                    self._post_event('log_message', {'message': f"[INFO] …{current_worker_id[-4:]} получил глобальную команду на остановку сессии."})
                self.cancel()
                return
            # 2. Реакция на обновление RPD snapshot: будим scheduler, чтобы следующий burst видел новые budgets.
            if event_name in {'request_count_updated', 'key_statuses_updated'}:
                self._wake_scheduler()
                return
            # 3. Реакция на персональную команду увольнения
            if event_name == 'graceful_shutdown_requested':
                target_worker_id = event.get('data', {}).get('target_worker_id')
                if target_worker_id == current_worker_id:
                    self._post_event('log_message', {'message': f"[INFO] …{current_worker_id[-4:]} получил приказ на грациозное завершение."})
                    self.initiate_graceful_shutdown()
        except AttributeError:
            # СЮДА мы попадем, если у self отвалился session_id, worker_id или что-то еще
            # Это значит, поток в процессе уничтожения. Просто добиваем его.
            try:
                self.cancel() 
            except Exception:
                pass # Если даже cancel не работает, значит всё уже умерло
            return
        except Exception as e:
            # Все остальные ошибки (логические, ValueError и т.д.) пробрасываем или логируем
            # raise e  # Раскомментировать, если нужно видеть реальные баги в консоли
            print(f"CRITICAL ERROR in worker on_event: {e}") # Лучше залогировать
            self.cancel()
    def run(self):
        # Запускает worker event loop и гарантированно ограничивает финальную asyncio-очистку.
        import logging
        logging.getLogger('aiohttp').setLevel(logging.DEBUG)
        logging.getLogger('aiohttp_socks').setLevel(logging.DEBUG)
        loop = None
        try:
            # 1. Создаем и "захватываем" event loop для этого потока
            loop = get_worker_loop()
            print(f"[WORKER LIFECYCLE] Поток {threading.get_native_id()} НАЧАЛ РАБОТУ для воркера …{self.worker_id[-4:]}…")
            # 2. Синхронная настройка
            client = self.client_map[self.api_key]
            # Передаем словарь настроек в хендлер
            if not self.api_handler_instance.setup_client(
                client_override=client, 
                proxy_settings=self.proxy_settings
            ):
                raise RuntimeError("Настройка API хендлера провалилась.")
            # 4. Прогрев (если нужен)
            if self.provider_config.get('needs_warmup', False) and getattr(self, 'use_warmup', False):
                self._post_event('log_message', {'message': f"⏳ [WARMUP] Запуск ритуала-приветствия для ключа …{self.api_key[-4:]}…"})
                warmup_success = loop.run_until_complete(self._perform_warmup())
                if not warmup_success: return
            # 5. Запуск основного цикла обработки задач
            loop.run_until_complete(self._async_processing_loop())
        except Exception as e:
            # Ловим стандартные ошибки
            print(e)
            error_msg = f"[FATAL WORKER ERROR] …{self.worker_id[-4:]}: {type(e).__name__}: {e}"
            self._post_event('log_message', {'message': error_msg})
        except BaseException as e:
            # ЛОВИМ ВСЁ ОСТАЛЬНОЕ (CancelledError, SystemExit и т.д.)
            # Это тот самый блок, который поймает критический сбой asyncio/системы
            error_msg = f"[CRITICAL SYSTEM STOP] …{self.worker_id[-4:]}: {type(e).__name__}: {e}"
            self._post_event('log_message', {'message': error_msg})
        finally:
            if loop and not loop.is_closed():
                try:
                    loop.run_until_complete(self.api_handler_instance._close_thread_session_internal())
                except Exception as e:
                    print(f"[CLEANUP ERROR] Не удалось штатно закрыть сессию: {e}")
                pending_tasks = [task for task in asyncio.all_tasks(loop) if not task.done()]
                for task in pending_tasks:
                    task.cancel()
                if pending_tasks:
                    try:
                        loop.run_until_complete(asyncio.wait(pending_tasks, timeout=0.5))
                    except Exception as e:
                        print(f"[CLEANUP ERROR] Не удалось завершить asyncio-задачи воркера: {e}")
                loop.close()
            self.cancel()
            print(f"[WORKER LIFECYCLE] Поток {threading.get_native_id()} ЗАВЕРШИЛ РАБОТУ.")
    def initiate_graceful_shutdown(self):
        # Переводит worker в graceful drain и немедленно пробуждает event-driven scheduler.
        """
        Слот, который переводит воркер в режим "мягкого увольнения".
        Он перестанет брать новые задачи.
        """
        if not self.is_shutting_down:
            self._post_event('log_message', {'message': f"[WARN] Воркер …{self.worker_id[-4:]} (ключ: {self.api_key[-4:]}) переведен в режим завершения. Доделывает взятые задачи…"})
        self.is_shutting_down = True
        self._wake_scheduler()
    def _wake_scheduler(self) -> None:
        # Пробуждает scheduler конкретного worker из Qt/другого потока без busy polling.
        loop = self._scheduler_loop
        event = self._scheduler_wakeup
        if not loop or not event:
            return
        try:
            if not loop.is_closed():
                loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            return
    def _scheduler_rpd_snapshot(self) -> dict[str, int] | None:
        # Читает один immutable RPD snapshot для всех usable session keys на текущий scheduler burst.
        settings_manager = getattr(self, 'settings_manager', None)
        snapshot_getter = getattr(settings_manager, 'get_remaining_request_budget_snapshot', None)
        key_manager = getattr(self, 'api_key_manager', None)
        if not callable(snapshot_getter) or not key_manager:
            return None
        usable_getter = getattr(key_manager, 'get_usable_keys', None)
        keys = list(usable_getter()) if callable(usable_getter) else list(getattr(key_manager, 'api_keys', ()) or ())
        current_key = getattr(self, 'api_key', None)
        if current_key and current_key not in keys:
            keys.append(current_key)
        if not keys:
            return None
        raw = snapshot_getter(keys, getattr(self, 'model_id', None), getattr(self, 'rpd_limit', 0))
        if not isinstance(raw, dict) or any(raw.get(key) is None for key in keys):
            return None
        try:
            return {key: max(0, int(raw[key])) for key in keys}
        except (TypeError, ValueError):
            return None
    def _fresh_translation_retry_budget_status(self) -> tuple[bool, int | None, int]:
        # Проверяет session-wide RPD runway перед постановкой единственного fresh retry; claim-path затем повторно делает per-key admission.
        rpd_snapshot = self._scheduler_rpd_snapshot()
        if not isinstance(rpd_snapshot, dict) or not rpd_snapshot:
            return True, None, 1
        debt_summary_getter = getattr(self.task_manager, 'translation_debt_summary', None)
        debt_summary = debt_summary_getter() if callable(debt_summary_getter) else {}
        debt_budget = self._debt_packing_budget()
        debt_runway = estimated_repair_runway(
            debt_summary.get('active_count', 0),
            sum((debt_summary.get('source_chars_by_kind') or {}).values()),
            debt_budget,
            by_kind=debt_summary.get('by_kind'),
            source_chars_by_kind=debt_summary.get('source_chars_by_kind'),
        ) if debt_summary else 0
        reserve = max(0, int(getattr(self, 'quality_request_reserve', 0) or 0))
        required = 1 + reserve + max(0, int(debt_runway or 0))
        values = [max(0, int(value or 0)) for value in rpd_snapshot.values()]
        if (getattr(self, 'provider_config', {}) or {}).get('shared_request_counter'):
            available = min(values) if values else 0
        else:
            available = sum(values)
        return available >= required, available, required

    def _assigned_translation_debt_runway(self, total_runway: int, rpd_snapshot: dict[str, int] | None = None) -> int:
        # Распределяет global debt reserve по одному согласованному snapshot без per-key SettingsManager lookup.
        total_runway = max(0, int(total_runway or 0))
        if total_runway <= 0:
            return 0
        key_manager = getattr(self, 'api_key_manager', None)
        if not key_manager or (getattr(self, 'provider_config', {}) or {}).get('shared_request_counter'):
            return total_runway
        usable_getter = getattr(key_manager, 'get_usable_keys', None)
        usable_keys = list(usable_getter()) if callable(usable_getter) else [key for key in list(getattr(key_manager, 'api_keys', ()) or ()) if key_manager.check_key(key)]
        if not isinstance(rpd_snapshot, dict):
            return total_runway if usable_keys and usable_keys[0] == self.api_key else 0
        outstanding = total_runway
        for key in usable_keys:
            remaining = rpd_snapshot.get(key)
            if remaining is None:
                return total_runway if key == self.api_key else 0
            assigned = min(outstanding, max(0, int(remaining or 0)))
            if key == self.api_key:
                return assigned
            outstanding -= assigned
            if outstanding <= 0:
                return 0
        return 0
    def _new_translation_budget_status(self, pending_payload, active_task_count: int = 0, base_request_cost: int = 1, *, rpd_snapshot: dict[str, int] | None = None, debt_summary: dict | None = None) -> tuple[bool, int | None, int]:
        # Проверяет claim по materialized task cost. Finalize-only recovery не требует provider/RPD вообще.
        if _is_deferred_recovery_finalize_payload(pending_payload):
            return True, None, 0
        task_type = pending_payload[0] if pending_payload else None
        reserve = int(getattr(self, 'quality_request_reserve', 0) or 0)
        if task_type not in {'epub', 'epub_batch', 'epub_chunk'}:
            return True, None, 0
        if rpd_snapshot is None:
            rpd_snapshot = self._scheduler_rpd_snapshot()
        if debt_summary is None:
            debt_summary_getter = getattr(self.task_manager, 'translation_debt_summary', None)
            debt_summary = debt_summary_getter() if callable(debt_summary_getter) else {}
        debt_runway = 0
        deferred_main = False
        deferred_enabled = getattr(self.task_manager, 'deferred_recovery_enabled', None)
        primary_active = getattr(self.task_manager, 'has_active_primary_translation_tasks', None)
        if callable(deferred_enabled) and deferred_enabled() and callable(primary_active):
            deferred_main = bool(primary_active())
        if debt_summary and not deferred_main:
            debt_budget = self._debt_packing_budget()
            total_debt_runway = estimated_repair_runway(debt_summary.get('active_count', 0), sum((debt_summary.get('source_chars_by_kind') or {}).values()), debt_budget, by_kind=debt_summary.get('by_kind'), source_chars_by_kind=debt_summary.get('source_chars_by_kind'))
            debt_runway = self._assigned_translation_debt_runway(total_debt_runway, rpd_snapshot)
        remaining = rpd_snapshot.get(self.api_key) if isinstance(rpd_snapshot, dict) else None
        base_request_cost = max(1, int(base_request_cost or 1))
        return new_translation_budget_status(task_type, reserve, remaining, active_task_count, base_request_cost, global_reserve=debt_runway)
    def _debt_packing_budget(self) -> PackingBudget:
        # Возвращает conservative recovery pack budget; hard context/output ceilings повторно проверит API admission layer.
        model_config = getattr(self, 'model_config', {}) or {}
        context_length = int(model_config.get('context_length', 0) or 0)
        max_output_tokens = int(model_config.get('max_output_tokens', 0) or 0)
        max_source_chars = 12000 if context_length <= 0 else max(4000, min(24000, context_length // 6))
        max_output_chars = 18000 if max_output_tokens <= 0 else max(4000, min(48000, max_output_tokens * 3))
        return PackingBudget(max_jobs=24, max_source_chars=max_source_chars, max_expected_output_chars=max_output_chars, soft_target_source_chars=int(max_source_chars * 0.7))
    def _recovery_circuit_status(self) -> tuple[bool, dict]:
        # Открывает session-wide fail-safe, если recovery начинает расходовать существенно больше запросов, чем translation.
        task_manager = getattr(self, 'task_manager', None)
        deferred_enabled = getattr(task_manager, 'deferred_recovery_enabled', None)
        if callable(deferred_enabled) and deferred_enabled():
            # Deferred recovery has its own high/low-water + RPD-pack budget.
            # The legacy ratio circuit would otherwise trip exactly during the
            # intentional final drain, when recovery requests naturally dominate.
            return False, {}
        session_id = str(getattr(self, 'session_id', '') or '')
        if task_manager is not None and getattr(task_manager, '_recovery_circuit_session_id', None) == session_id:
            details = dict(getattr(task_manager, '_recovery_circuit_details', {}) or {})
            return True, details
        diagnostics = getattr(self, 'run_diagnostics', None)
        snapshot_getter = getattr(diagnostics, 'summary_snapshot', None)
        if not callable(snapshot_getter):
            return False, {}
        snapshot = snapshot_getter() or {}
        by_type = snapshot.get('requests_by_type') or {}
        translation_requests = sum(
            max(0, int(count or 0))
            for role, count in by_type.items()
            if str(role).startswith('translation')
        )
        alignment_requests = max(0, int(by_type.get('alignment_repair', 0) or 0))
        missing_requests = max(0, int(by_type.get('missing_repair', 0) or 0))
        completeness_requests = max(0, int(by_type.get('completeness_repair', 0) or 0))
        recovery_requests = alignment_requests + missing_requests + completeness_requests
        provider_config = getattr(self, 'provider_config', {}) or {}
        min_recovery = max(1, int(getattr(self, 'recovery_circuit_min_requests', provider_config.get('recovery_circuit_min_requests', 6)) or 6))
        min_alignment = max(1, int(getattr(self, 'recovery_circuit_min_alignment', provider_config.get('recovery_circuit_min_alignment', 4)) or 4))
        try:
            ratio = max(1.0, float(getattr(self, 'recovery_circuit_ratio', provider_config.get('recovery_circuit_ratio', 2.0)) or 2.0))
        except (TypeError, ValueError):
            ratio = 2.0
        opened = (
            translation_requests >= 2
            and alignment_requests >= min_alignment
            and recovery_requests >= min_recovery
            and recovery_requests >= int(math.ceil(translation_requests * ratio))
        )
        details = {
            'translation_requests': translation_requests,
            'alignment_requests': alignment_requests,
            'missing_requests': missing_requests,
            'completeness_requests': completeness_requests,
            'recovery_requests': recovery_requests,
            'ratio_limit': ratio,
        }
        if opened and task_manager is not None:
            task_manager._recovery_circuit_session_id = session_id
            task_manager._recovery_circuit_details = dict(details)
        return opened, details
    def _trip_recovery_circuit_if_needed(self) -> bool:
        # Переводит worker в graceful drain и оставляет durable debt pending вместо продолжения RPD furnace.
        opened, details = UniversalWorker._recovery_circuit_status(self)
        if not opened:
            return False
        if not getattr(self, '_recovery_circuit_announced', False):
            self._recovery_circuit_announced = True
            post_event = getattr(self, '_post_event', None)
            if callable(post_event):
                post_event('log_message', {
                    'message': (
                        '[RECOVERY-CIRCUIT] Остановлены новые provider starts: '
                        f"translation={details.get('translation_requests', 0)}, "
                        f"alignment={details.get('alignment_requests', 0)}, "
                        f"missing={details.get('missing_requests', 0)}, "
                        f"completeness={details.get('completeness_requests', 0)}. "
                        'Durable debt сохранен для диагностики/resume.'
                    )
                })
                post_event('recovery_circuit_open', dict(details))
        shutdown = getattr(self, 'initiate_graceful_shutdown', None)
        if callable(shutdown):
            shutdown()
        else:
            self.is_shutting_down = True
        return True
    def _should_process_translation_debt(self, summary: dict | None = None) -> bool:
        # Uses one scheduler debt snapshot and the task-manager recovery policy.
        if UniversalWorker._trip_recovery_circuit_if_needed(self):
            return False
        if summary is None:
            summary_getter = getattr(self.task_manager, 'translation_debt_summary', None)
            if not callable(summary_getter):
                return False
            summary = summary_getter()
        pending_count = int((summary or {}).get('pending_count', 0) or 0)
        if pending_count <= 0:
            self._debt_recovery_mode = 'idle'
            return False
        decision_getter = getattr(self.task_manager, 'recovery_policy_decision', None)
        if not callable(decision_getter):
            self._debt_recovery_mode = 'legacy'
            return True
        snapshot = getattr(self, '_debt_policy_rpd_snapshot', None)
        remaining_requests = None
        if isinstance(snapshot, dict):
            try:
                remaining_requests = sum(max(0, int(value or 0)) for value in snapshot.values())
            except (TypeError, ValueError):
                remaining_requests = None
        decision = decision_getter(
            str(getattr(self, 'worker_id', 'worker-test')),
            summary,
            remaining_requests=remaining_requests,
        ) or {}
        self._debt_recovery_mode = str(decision.get('mode') or 'deferred')
        announcement = decision.get('announcement')
        if announcement:
            self._post_event('log_message', {'message': str(announcement)})
        return bool(decision.get('process'))
    def _debt_budget_after_provider_history(self, budget: PackingBudget, debt_rows: list[dict]) -> PackingBudget:
        # После MAX_TOKENS монотонно уменьшает повторный alignment shape, не повторяя уже доказанно опасный pack.
        truncation_attempts = [
            max(1, int(row.get('attempts', 0) or 0))
            for row in debt_rows
            if str(row.get('debt_kind') or '') == 'alignment' and 'MAX_TOKENS' in str(row.get('error') or '').upper()
        ]
        if not truncation_attempts:
            return budget
        factor = 2 ** min(4, max(truncation_attempts))
        return PackingBudget(
            max_jobs=max(1, budget.max_jobs // factor),
            max_source_chars=max(1, budget.max_source_chars // factor),
            max_expected_output_chars=max(1, budget.max_expected_output_chars // factor),
            soft_target_source_chars=max(1, budget.soft_target_source_chars // factor),
            max_atoms=max(1, budget.max_atoms // factor) if budget.max_atoms > 0 else 0,
        )
    async def _process_translation_debt_pack(self, debt_rows: list[dict]):
        # Выполняет claim-нутые recovery subpacks и гарантированно освобождает любой незавершенный durable debt.
        if not debt_rows:
            return
        budget = UniversalWorker._debt_budget_after_provider_history(self, self._debt_packing_budget(), debt_rows)
        now = time.time()
        work_items = []
        scope_errors = {}
        for row in debt_rows:
            try:
                work_items.append(debt_work_item(row, now))
            except ProvenanceConflictError as exc:
                scope_errors[str(row['debt_id'])] = str(exc)
        if scope_errors:
            self.task_manager.complete_translation_debt_pack(self.worker_id, {}, scope_errors)
        if not work_items:
            return
        packs = pack_work_items(work_items, budget, pack_prefix=f'debt-{self.worker_id[-4:]}')
        if not packs:
            self.task_manager.release_translation_debt_pack(self.worker_id, [str(row['debt_id']) for row in debt_rows], 'packer returned no RequestPack')
            return
        unprocessed = {item.work_id for pack in packs for item in pack.items}
        pack_queue = list(packs)
        attempted_unresolved = set()
        diagnostics = getattr(self, 'run_diagnostics', None)
        attempts_before_by_debt = {str(row.get('debt_id') or ''): int(row.get('attempts') or 0) for row in debt_rows}
        release_reason = 'debt pack interrupted after provider attempt'
        try:
            while pack_queue:
                pack = pack_queue.pop(0)
                debt_ids = [item.work_id for item in pack.items]
                debt_evidence = []
                debt_reason_counts = {}
                for item in pack.items:
                    payload = item.payload or {}
                    reason = str(payload.get('reason') or 'unknown')
                    debt_reason_counts[reason] = debt_reason_counts.get(reason, 0) + 1
                    evidence = {
                        'debt_id': item.work_id,
                        'job_id': item.job_id,
                        'chapter_path': item.chapter_id,
                        'reason': reason,
                        'atom_ids': [str(value) for value in payload.get('atom_ids') or ()],
                        'render_domain_ids': [str(value) for value in payload.get('render_domain_ids') or ()],
                        'source_lengths': [int(value) for value in payload.get('source_lengths') or ()],
                        'current_translation_length': int(payload.get('current_translation_length') or len(str(payload.get('current_translation') or ''))),
                        'segment_origins': [str(value) for value in payload.get('segment_origins') or ()],
                        'root_request_id': str(payload.get('root_request_id')) if payload.get('root_request_id') is not None else None,
                    }
                    if isinstance(payload.get('completeness_stabilization'), dict):
                        evidence['completeness_stabilization'] = dict(payload['completeness_stabilization'])
                    if isinstance(payload.get('phase_shift_window'), dict):
                        evidence['phase_shift_window'] = dict(payload['phase_shift_window'])
                    debt_evidence.append(evidence)
                source_text = '\n'.join('\n'.join(item.payload.get('source_texts') or ()) for item in pack.items)
                chapters = list(dict.fromkeys(item.chapter_id for item in pack.items if item.chapter_id))
                glossary_context = self.prompt_builder._build_translation_context(source_text, chapters) if hasattr(self.prompt_builder, '_build_translation_context') else ''
                if pack.kind == 'alignment' and hasattr(self.prompt_builder, '_build_alignment_recovery_style_guidance'):
                    style_guidance = self.prompt_builder._build_alignment_recovery_style_guidance()
                else:
                    style_guidance = self.prompt_builder._build_unit_style_guidance() if hasattr(self.prompt_builder, '_build_unit_style_guidance') else ''
                prompt = build_debt_pack_prompt(pack, glossary_context=glossary_context, style_guidance=style_guidance)
                # expected_output_chars управляет packing, но не превращается в искусственный provider truncation cap.
                max_output_tokens = max(1, int((getattr(self, 'model_config', {}) or {}).get('max_output_tokens', 8192) or 8192))
                try:
                    raw_response = await self.api_handler_instance.execute_api_call(
                        prompt, f'[DEBT-PACK] {pack.kind} jobs={pack.job_count}', allow_incomplete=False, use_stream=False,
                        max_output_tokens=max_output_tokens, request_role=f'{pack.kind}_repair',
                    )
                    call_id = diagnostics.current_api_call_id() if diagnostics else None
                    accepted, errors = parse_debt_pack_response(raw_response, pack)
                    outcome = self.task_manager.complete_translation_debt_pack(self.worker_id, accepted, errors)
                    unprocessed.difference_update(debt_ids)
                    rejection_details = []
                    rejection_reason_counts = {}
                    stubborn_ids = set(str(value) for value in outcome.get('stubborn_alignment_failed_ids') or ())
                    expanded_alignment_ids = set(str(value) for value in outcome.get('alignment_window_expanded_ids') or ())
                    expanded_missing_ids = set(str(value) for value in outcome.get('missing_window_expanded_ids') or ())
                    expanded_ids = expanded_alignment_ids | expanded_missing_ids
                    expanded_alignment_failed_ids = set(str(value) for value in outcome.get('expanded_alignment_failed_ids') or ())
                    expanded_missing_failed_ids = set(str(value) for value in outcome.get('expanded_missing_failed_ids') or ())
                    expanded_failed_ids = expanded_alignment_failed_ids | expanded_missing_failed_ids
                    terminal_ids = set(str(value) for value in outcome.get('terminal_failed_ids') or ())
                    for debt_id, error in errors.items():
                        reason = repair_error_reason(error)
                        code = repair_error_code(error)
                        rejection_reason_counts[code] = rejection_reason_counts.get(code, 0) + 1
                        rejection_details.append({
                            'debt_id': str(debt_id),
                            'reason_code': code,
                            'reason': reason,
                            'candidate_fingerprint': repair_error_candidate_fingerprint(error) or None,
                            'attempt_number': attempts_before_by_debt.get(str(debt_id), 0) + 1,
                            'terminal': str(debt_id) in terminal_ids,
                            'stubborn_unchanged': str(debt_id) in stubborn_ids,
                            'expanded_window_retry': str(debt_id) in expanded_ids,
                            'expanded_window_terminal': str(debt_id) in expanded_failed_ids,
                        })
                    if diagnostics:
                        repaired_missing_atoms_by_root = {}
                        for item in pack.items:
                            root_request_id = item.payload.get('root_request_id')
                            if pack.kind != 'missing' or item.work_id not in accepted or root_request_id is None:
                                continue
                            root_key = str(root_request_id)
                            repaired_missing_atoms_by_root[root_key] = repaired_missing_atoms_by_root.get(root_key, 0) + len(item.payload.get('atom_ids') or ())
                        diagnostics.annotate_api_call(
                            call_id, stage='request_pack', status='accepted' if not errors else 'partial', decision='batched_recovery',
                            details={
                                'pack_id': pack.pack_id, 'pack_kind': pack.kind, 'job_count': pack.job_count,
                                'debt_ids': debt_ids, 'source_chars': pack.source_chars, 'expected_output_chars': pack.expected_output_chars,
                                'accepted_jobs': len(accepted), 'failed_jobs': len(errors),
                                'pending_retry_jobs': int(outcome.get('pending_retry', len(errors)) or 0),
                                'terminal_failed_jobs': int(outcome.get('terminal_failed', 0) or 0),
                                'stubborn_alignment_failed_jobs': int(outcome.get('stubborn_alignment_failed', 0) or 0),
                                'alignment_window_expanded_jobs': int(outcome.get('alignment_window_expanded', 0) or 0),
                                'expanded_alignment_failed_jobs': int(outcome.get('expanded_alignment_failed', 0) or 0),
                                'missing_window_expanded_jobs': int(outcome.get('missing_window_expanded', 0) or 0),
                                'expanded_missing_failed_jobs': int(outcome.get('expanded_missing_failed', 0) or 0),
                                'rejection_reason_counts': rejection_reason_counts,
                                'rejections': rejection_details,
                                'debt_reason_counts': debt_reason_counts,
                                'debt_evidence': debt_evidence,
                                'phase_shift_clustered_jobs': sum(isinstance((item.payload or {}).get('phase_shift_window'), dict) for item in pack.items),
                                'contamination_suspect_jobs': sum(str(error).startswith('CROSS_ITEM_CONTAMINATION_SUSPECTED') for error in errors.values()),
                                'root_request_ids': sorted({str(item.payload.get('root_request_id')) for item in pack.items if item.payload.get('root_request_id')}),
                                'repaired_missing_atoms_by_root': repaired_missing_atoms_by_root,
                            },
                        )
                    local_salvage_count = sum(int(value.get('local_salvage_count') or 0) for value in accepted.values() if isinstance(value, dict))
                    salvage_suffix = f", local_salvage={local_salvage_count}" if local_salvage_count else ''
                    stubborn_suffix = f", stubborn_terminal={outcome.get('stubborn_alignment_failed', 0)}" if outcome.get('stubborn_alignment_failed') else ''
                    expanded_retry_count = int(outcome.get('alignment_window_expanded', 0) or 0) + int(outcome.get('missing_window_expanded', 0) or 0)
                    expanded_suffix = f", expanded_retry={expanded_retry_count}" if expanded_retry_count else ''
                    self._post_event('log_message', {'message': f"[DEBT-PACK] {pack.kind}: accepted={outcome['accepted']}/{pack.job_count}, retry={outcome.get('pending_retry', outcome['errors'])}, terminal={outcome.get('terminal_failed', 0)}, parents_local_finalize={outcome.get('parents_local_finalize', outcome['parents_requeued'])}{salvage_suffix}{expanded_suffix}{stubborn_suffix}."})
                    if expanded_alignment_ids:
                        self._post_event('log_message', {
                            'message': (
                                f'[DEBT-EXPAND] alignment: {len(expanded_alignment_ids)} CONTEXT_ECHO job(s) переключены на один expanded editable-window retry; '
                                'соседние target segments теперь входят в repair scope, внешний context остается read-only.'
                            )
                        })
                    if expanded_missing_ids:
                        self._post_event('log_message', {
                            'message': (
                                f'[DEBT-EXPAND] missing: {len(expanded_missing_ids)} CONTEXT_ECHO job(s) переключены на один expanded editable-window retry; '
                                'соседний target segment теперь входит в repair scope, внешний context остается read-only.'
                            )
                        })
                    if expanded_alignment_failed_ids:
                        self._post_event('log_message', {
                            'message': (
                                f'[DEBT-EXPAND] alignment: {len(expanded_alignment_failed_ids)} expanded job(s) снова не прошли validation; '
                                'они завершены terminal без следующего Gemini-запроса.'
                            )
                        })
                    if expanded_missing_failed_ids:
                        self._post_event('log_message', {
                            'message': (
                                f'[DEBT-EXPAND] missing: {len(expanded_missing_failed_ids)} expanded job(s) снова не прошли validation; '
                                'они завершены terminal; bounded fresh retry остается последней страховкой.'
                            )
                        })
                    if stubborn_ids:
                        self._post_event('log_message', {
                            'message': (
                                f'[DEBT-STUBBORN] alignment: {len(stubborn_ids)} job(s) вернули тот же смысловой candidate '
                                'с той же причиной отклонения второй раз; третий Gemini-запрос для них пропущен.'
                            )
                        })
                except ValidationFailedError as exc:
                    # Hard-envelope validation happens before a provider request.  Ordinary translation packs
                    # already split on this condition; debt packs must do the same instead of burning three
                    # identical recovery attempts on a mathematically impossible request.
                    split = split_request_pack(pack) if is_pre_provider_envelope_failure(exc) else ()
                    if split:
                        left, right = split
                        # Prepend so the original deterministic order is preserved.  No debt id is marked as
                        # attempted because execute_api_call rejected the envelope before provider start.
                        pack_queue[0:0] = [left, right]
                        self._post_event('log_message', {
                            'message': (
                                f'[DEBT-PACK-SPLIT] {pack.kind}: pre-provider envelope rejected '
                                f'({pack.job_count} jobs); split -> {left.job_count}+{right.job_count} without recovery-attempt charge.'
                            )
                        })
                        if diagnostics:
                            call_id = diagnostics.current_api_call_id()
                            diagnostics.annotate_api_call(
                                call_id, stage='request_pack', status='deferred', decision='split_before_provider',
                                reason=f'{type(exc).__name__}: {exc}',
                                details={
                                    'pack_id': pack.pack_id, 'pack_kind': pack.kind, 'job_count': pack.job_count,
                                    'left_jobs': left.job_count, 'right_jobs': right.job_count,
                                    'debt_ids': debt_ids,
                                },
                            )
                        continue
                    attempted_unresolved.update(debt_ids)
                    release_reason = f'{type(exc).__name__}: {exc}'
                    raise
                except PartialGenerationError as exc:
                    # Коммитит complete JSONL prefix из уже оплаченного MAX_TOKENS ответа; только unresolved tail возвращается в debt.
                    partial_text = str(getattr(exc, 'partial_text', '') or '')
                    accepted, partial_errors = parse_debt_pack_response(partial_text, pack) if partial_text else ({}, {})
                    if accepted:
                        outcome = self.task_manager.complete_translation_debt_pack(self.worker_id, accepted, {})
                        unprocessed.difference_update(accepted)
                        self._post_event('log_message', {
                            'message': f"[DEBT-PACK-SALVAGE] {pack.kind}: MAX_TOKENS, сохранено {outcome['accepted']}/{pack.job_count}; unresolved будут уменьшены и повторены."
                        })
                    attempted_unresolved.update(set(debt_ids).difference(accepted))
                    release_reason = str(getattr(exc, 'reason', None) or type(exc).__name__).upper()
                    if diagnostics:
                        call_id = diagnostics.current_api_call_id()
                        diagnostics.annotate_api_call(
                            call_id, stage='request_pack', status='partial', decision='partial_debt_salvage',
                            reason=f'{type(exc).__name__}: {exc}',
                            details={
                                'pack_id': pack.pack_id, 'pack_kind': pack.kind, 'job_count': pack.job_count, 'debt_ids': debt_ids,
                                'accepted_jobs': len(accepted), 'failed_jobs': len(partial_errors),
                                'debt_reason_counts': debt_reason_counts,
                                'debt_evidence': debt_evidence,
                                'phase_shift_clustered_jobs': sum(isinstance((item.payload or {}).get('phase_shift_window'), dict) for item in pack.items),
                                'contamination_suspect_jobs': sum(str(error).startswith('CROSS_ITEM_CONTAMINATION_SUSPECTED') for error in partial_errors.values()),
                            },
                        )
                    break
                except (TemporaryRateLimitError, NetworkError) as exc:
                    # 429/503/network в targeted recovery — временный transport отказ, а не failed debt attempt.
                    # Возвращаем pack в pending без увеличения attempts и даем scheduler/backoff переждать нагрузку.
                    attempted_unresolved.update(debt_ids)
                    release_reason = f'NON_COUNTABLE {type(exc).__name__}: {exc}'
                    delay = max(1.0, float(getattr(exc, 'delay_seconds', 20) or 20))
                    request_scheduler = getattr(exc, 'request_scheduler', None) or getattr(self, 'rpm_limiter', None)
                    if isinstance(exc, TemporaryRateLimitError) and not getattr(exc, 'scheduler_rpm_penalty_applied', False):
                        decrease_rpm = getattr(request_scheduler, 'decrease_rpm', None)
                        if callable(decrease_rpm):
                            try:
                                decrease_rpm(percentage=25)
                            except Exception:
                                pass
                    update_last_request_time = getattr(request_scheduler, 'update_last_request_time', None)
                    if callable(update_last_request_time):
                        try:
                            update_last_request_time(delay)
                        except Exception:
                            pass
                    event_name = 'temporary_limit_warning_received' if isinstance(exc, TemporaryRateLimitError) else 'provider_transient_warning_received'
                    transient_kind = (
                        'rate_limit' if isinstance(exc, TemporaryRateLimitError)
                        else 'provider_unavailable' if isinstance(exc, ProviderUnavailableError)
                        else 'transport_stalled' if isinstance(exc, TransportStalledError)
                        else 'network'
                    )
                    self._post_event(event_name, {
                        'kind': transient_kind,
                        'delay_seconds': delay, 'original_exception': exc, 'model_id': getattr(self, 'model_id', None)
                    })
                    self._post_event('log_message', {
                        'message': (
                            f'[DEBT-PACK-RETRY] {pack.kind}: временный provider сбой ({type(exc).__name__}); '
                            f'{len(debt_ids)} jobs возвращены в pending без расходования recovery-attempt, пауза ~{int(delay)}с.'
                        )
                    })
                    return
                except RequestBudgetExceededError:
                    release_reason = 'RPD budget exhausted before debt provider start'
                    self.api_key_manager.mark_key_exhausted(self.api_key)
                    self.initiate_graceful_shutdown()
                    return
                except GracefulShutdownInterrupt:
                    release_reason = 'graceful shutdown before provider start'
                    raise
                except OperationCancelledError:
                    release_reason = 'cancelled before provider start'
                    raise
                except asyncio.CancelledError:
                    release_reason = 'cancelled'
                    raise
                except Exception as exc:
                    # Только текущий pack считается реально попытанным; более поздние subpacks не получают ложные attempts.
                    attempted_unresolved.update(debt_ids)
                    release_reason = f'{type(exc).__name__}: {exc}'
                    raise
        finally:
            attempted_pending = sorted(unprocessed.intersection(attempted_unresolved))
            untouched_pending = sorted(unprocessed.difference(attempted_unresolved))
            if attempted_pending:
                self.task_manager.release_translation_debt_pack(self.worker_id, attempted_pending, release_reason)
            if untouched_pending:
                self.task_manager.release_translation_debt_pack(
                    self.worker_id, untouched_pending, 'NOT ATTEMPTED after earlier debt subpack stopped'
                )
    async def _wait_for_scheduler_change(self, active_tasks: set, timeout: float = 2.0) -> None:
        # Ждет completion/queue commit/stop event и использует редкий timeout только как fail-safe.
        wait_set = set(active_tasks)
        helper_tasks = []
        local_event = self._scheduler_wakeup
        if local_event is not None:
            local_wait = asyncio.create_task(local_event.wait())
            helper_tasks.append(local_wait)
            wait_set.add(local_wait)
        revision_getter = getattr(self.task_manager, 'work_revision', None)
        change_waiter = getattr(self.task_manager, 'wait_for_work_change', None)
        if callable(revision_getter) and callable(change_waiter):
            queue_wait = asyncio.create_task(change_waiter(revision_getter(), timeout=timeout))
            helper_tasks.append(queue_wait)
            wait_set.add(queue_wait)
        if not wait_set:
            await asyncio.sleep(max(0.25, float(timeout or 0.0)))
            return
        await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
        for task in helper_tasks:
            if not task.done():
                task.cancel()
        if helper_tasks:
            await asyncio.gather(*helper_tasks, return_exceptions=True)
        if local_event is not None:
            local_event.clear()
    async def _async_processing_loop(self):
        # Обрабатывает queue event-driven и различает graceful shutdown от hard cancel.
        configured_limit = self.brigade_size if self.brigade_size != sys.maxsize else 1000
        rpm_limit = int(getattr(self, 'rpm_value', 0) or 0)
        concurrency_limit = min(configured_limit, rpm_limit) if rpm_limit > 0 else configured_limit
        active_tasks = set()
        active_debt_tasks = set()
        budget_blocked_active_count = None
        self._scheduler_loop = asyncio.get_running_loop()
        self._scheduler_wakeup = asyncio.Event()
        while not self.is_cancelled:
            # --- ШАГ 1: "Сбор урожая" - убираем завершенные задачи ---
            done_tasks = {t for t in active_tasks if t.done()}
            for task in done_tasks:
                try:
                    task.result()
                except GracefulShutdownInterrupt:
                    pass
                except (SuccessSignal, asyncio.CancelledError):
                    pass
                except Exception as exc:
                    self._post_event('log_message', {'message': f"[ERROR] Неперехваченное исключение в задаче: {exc}"})
            active_tasks.difference_update(done_tasks)
            active_debt_tasks.difference_update(done_tasks)
            if budget_blocked_active_count is not None:
                if len(active_tasks) >= budget_blocked_active_count:
                    await self._wait_for_scheduler_change(active_tasks)
                    continue
                budget_blocked_active_count = None
            UniversalWorker._trip_recovery_circuit_if_needed(self)
            if not self.check_session():
                break
            debt_summary_getter = getattr(self.task_manager, 'translation_debt_summary', None)
            debt_summary = debt_summary_getter() if callable(debt_summary_getter) else {}
            has_debt = int(debt_summary.get('pending_count', 0) or 0) > 0
            rpd_snapshot = self._scheduler_rpd_snapshot()
            self._debt_policy_rpd_snapshot = rpd_snapshot
            # --- ШАГ 2: "Посадка" - добавляем новые задачи, пока есть место и работа ---
            claim_limit = concurrency_limit
            summary_getter = getattr(self.task_manager, 'get_execution_summary', None)
            if callable(summary_getter):
                try:
                    execution_summary = summary_getter() or {}
                    configured_instances = int(
                        getattr(self, 'num_instances', 0)
                        or (getattr(self, 'session_settings', {}) or {}).get('num_instances', 1)
                        or 1
                    )
                    claim_limit = fair_worker_claim_limit(
                        concurrency_limit,
                        configured_instances,
                        int(execution_summary.get('active_tasks', 0) or 0),
                    )
                except (TypeError, ValueError, RuntimeError):
                    claim_limit = concurrency_limit
            while len(active_tasks) < claim_limit:
                if self.is_shutting_down or (not self.task_manager.has_pending_tasks() and not has_debt):
                    break
                if not self.check_session():
                    break
                if has_debt and self._should_process_translation_debt(debt_summary):
                    # Recovery feedback first: не запускаем второй unproven debt request до terminal результата первого.
                    if not active_debt_tasks:
                        budget = self._debt_packing_budget()
                        worker_id = str(getattr(self, 'worker_id', 'worker-test'))
                        debt_rows = self.task_manager.claim_translation_debt_pack(worker_id, budget.max_jobs, budget.max_source_chars)
                        if debt_rows:
                            pack_started = getattr(self.task_manager, 'note_recovery_pack_started', None)
                            if callable(pack_started):
                                pack_started(worker_id, str(getattr(self, '_debt_recovery_mode', 'legacy') or 'legacy'))
                            debt_task = asyncio.create_task(self._process_translation_debt_pack(debt_rows))
                            active_tasks.add(debt_task)
                            active_debt_tasks.add(debt_task)
                            continue
                        debt_summary = debt_summary_getter() if callable(debt_summary_getter) else {}
                        has_debt = int(debt_summary.get('pending_count', 0) or 0) > 0
                    elif active_debt_tasks:
                        break
                if not self.task_manager.has_pending_tasks():
                    break
                task_info = self.task_manager.get_next_task(self.worker_id, include_request_cost=True)
                if not task_info:
                    break
                task_id, task_payload, request_cost = task_info
                task_info = (task_id, task_payload)
                budget_ok, remaining_budget, required_budget = self._new_translation_budget_status(
                    task_payload, len(active_tasks), request_cost, rpd_snapshot=rpd_snapshot, debt_summary=debt_summary
                )
                if not budget_ok:
                    if not self.task_manager.task_requeued(self.worker_id, task_info):
                        self._post_event('log_message', {'message': f"[RPD-RESERVE-ERROR] Не удалось вернуть budget-blocked task {task_info[0]} в очередь."})
                        self.initiate_graceful_shutdown()
                        break
                    if remaining_budget is not None and remaining_budget <= 0:
                        self._post_event('log_message', {
                            'message': f"[RPD] Ключ …{self.api_key[-4:]} исчерпал request budget; новые translation claims остановлены."
                        })
                        self.api_key_manager.mark_key_exhausted(self.api_key)
                        self.initiate_graceful_shutdown()
                        break
                    if active_tasks:
                        budget_blocked_active_count = len(active_tasks)
                        break
                    self._post_event('log_message', {
                        'message': (
                            f"[RPD-RESERVE] Ключ …{self.api_key[-4:]} вернул translation task до API-вызова: "
                            f"осталось {remaining_budget} RPD, для полного quality chain требуется {required_budget}."
                        )
                    })
                    self.api_key_manager.mark_key_exhausted(self.api_key)
                    self.initiate_graceful_shutdown()
                    break
                task = asyncio.create_task(self._process_single_task_with_retries(task_info))
                active_tasks.add(task)
                if _is_deferred_recovery_finalize_payload(task_payload):
                    self._post_event('log_message', {
                        'message': f'[RECOVERY-LOCAL] Parent {task_id} передан на локальную сборку/валидацию без API-вызова.'
                    })
                else:
                    self._post_event('log_message', {'message': f"Ключ …{self.api_key[-4:]} взял задачу."})
            # --- ШАГ 3: Условие выхода из основного цикла ---
            if self.is_shutting_down and not active_tasks:
                break
            if not active_tasks and not self.task_manager.has_pending_tasks() and not has_debt:
                break
            # --- ШАГ 4: Event-driven ожидание вместо 100-мс polling ---
            await self._wait_for_scheduler_change(active_tasks)
        if not self.check_session():
            self._post_event('log_message', {'message': "[FINISHING] Обнаружена смена режима. Воркер самоуничтожается."})
            self.cancel()
        if self.is_cancelled:
            for task in active_tasks:
                task.cancel()
            coordinator_cancel = getattr(getattr(self, 'translation_pack_coordinator', None), 'cancel_pending', None)
            if callable(coordinator_cancel):
                await coordinator_cancel()
        if active_tasks:
            results = await asyncio.gather(*active_tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(result, (GracefulShutdownInterrupt, SuccessSignal, asyncio.CancelledError)):
                    self._post_event('log_message', {'message': f"[ERROR] Ошибка в фоновой задаче при завершении: {result}"})
        self._scheduler_wakeup = None
        self._scheduler_loop = None
    def check_session(self):
        # Проверяет session/key ownership и не скрывает неожиданные программные ошибки.
        if not self.session_id:
            self.cancel()
            return False
        try:
            if self.bus and hasattr(self.bus, '_data_store'):
                if 'current_active_session' in self.bus._data_store.keys():
                    if not self.bus.get_data('current_active_session') == self.session_id:
                        self.cancel()
                        return False
                else:
                    self.cancel()
                    return False
        except Exception as e:
            print(e)
            self.cancel()
            return False
        try:
            if not self.api_key_manager.check_key(self.api_key):
                self.initiate_graceful_shutdown()
                return True
            keys_map = self.api_key_manager.get_map()
            if not keys_map.get(self.api_key) == self.worker_id:
                self.initiate_graceful_shutdown()
                return True
            if not keys_map.get(self.worker_id) == self.api_key:
                self.initiate_graceful_shutdown()
                return True
        except (RuntimeError, AttributeError, KeyError, TypeError) as exc:
            self._post_event('log_message', {'message': f"[WORKER-SESSION-WARN] Не удалось проверить key authority: {type(exc).__name__}: {exc}. Воркер завершится без новых claims."})
            self.initiate_graceful_shutdown()
            return True
        return True
    async def _process_single_task_with_retries(self, task_info):
        # Выполняет одну задачу и применяет решение ErrorAnalyzer без legacy mutation partial payload.
        """
        АСИНХРОННАЯ версия. Обрабатывает одну задачу, включая логику повторов и анализа ошибок.
        По завершении (успех/провал) вызывает _handle_task_result.
        """
        if not task_info:
            self._handle_task_result((None, True, 'IGNORED_NONE', 'Получена пустая задача.'))
            return
        task_history = self.task_manager.get_failure_history(task_info)
        try:
            # _execute_task теперь тоже async, так как вызывает async-хендлеры
            result = await self._execute_task(task_info)
            self._handle_task_result(result)
        except SuccessSignal as signal:
            self._handle_task_result((task_info, True, signal.status_code, signal.message))
        except TranslationDebtDeferredError:
            # Task уже атомарно переведен в held вместе с durable debt; worker просто освобождает execution slot.
            self._post_event('log_message', {'message': f'[DEBT] Задача {task_info[0]} ожидает batched recovery.'})
            return
        except GracefulShutdownInterrupt:
            # Это исключение используется для прерывания работы воркера
            self.is_shutting_down = True
            self.task_manager.task_requeued(self.worker_id, task_info)
            raise # Пробрасываем выше, чтобы цикл обработки завершился
        except Exception as exc:
            action, error_type, original_exc = self.error_analyzer.analyze_and_act(exc, task_info, task_history)
            diagnostics = getattr(self, 'run_diagnostics', None)
            if diagnostics:
                diagnostics.annotate_api_call(
                    stage='worker_action',
                    status='requeued' if action in (WorkerAction.RETRY_COUNTABLE, WorkerAction.RETRY_NON_COUNTABLE, WorkerAction.RETRY_FRESH_ONCE) else 'terminal_failure',
                    reason=f'{error_type.name}: {original_exc}',
                    decision=action.name.lower(),
                )
            if action == WorkerAction.ABORT_WORKER:
                self.is_shutting_down = True
                # Не переставляем задачу, она останется в in_progress и будет возвращена при перезапуске
                raise GracefulShutdownInterrupt()
            elif action == WorkerAction.RETRY_FRESH_ONCE:
                fresh_payload = _payload_for_fresh_translation_retry(task_info[1])
                resetter = getattr(self.task_manager, 'clear_terminal_translation_debt_for_fresh_retry', None)
                reset_result = resetter(task_info[0]) if callable(resetter) else {'allowed': False, 'deleted': 0, 'active': -1}
                if fresh_payload is None or not bool((reset_result or {}).get('allowed')):
                    active = (reset_result or {}).get('active', '?')
                    self._post_event('log_message', {'message': (
                        f"[FRESH-RETRY] '{self.task_manager._get_task_display_name(task_info[1])}': fresh retry отменен fail-closed; "
                        f"не удалось очистить terminal debt (active={active})."
                    )})
                    self._handle_task_result((task_info, False, 'PERMANENT_FAILURE', 'Fresh retry admission failed'))
                else:
                    deleted = int((reset_result or {}).get('deleted', 0) or 0)
                    requeued_task_info = (task_info[0], fresh_payload)
                    self._post_event('log_message', {'message': (
                        f"[FRESH-RETRY] '{self.task_manager._get_task_display_name(task_info[1])}': terminal targeted-recovery очищен "
                        f"({deleted} debt jobs); запускается один свежий полный перевод главы."
                    )})
                    self._handle_task_result((requeued_task_info, False, 'REQUEUED_FRESH_ONCE', 'Один свежий полный повтор после terminal recovery'))
            elif action in (WorkerAction.RETRY_COUNTABLE, WorkerAction.RETRY_NON_COUNTABLE):
                checkpoint = getattr(original_exc, 'recovery_checkpoint', None) if action == WorkerAction.RETRY_NON_COUNTABLE else None
                requeued_task_info = _task_info_with_recovery_checkpoint(task_info, checkpoint)
                status = 'REQUEUED_COUNTABLE' if action == WorkerAction.RETRY_COUNTABLE else 'REQUEUED_NON_COUNTABLE'
                self._handle_task_result((requeued_task_info, False, status, f'Возврат в очередь ({error_type.name})'))
            elif action == WorkerAction.FAIL_AND_ATTEMPT_CHUNK:
                split_result = self.emerger._handle_chunk_split(task_info, task_history)
                self._handle_task_result(split_result)
            elif action == WorkerAction.FAIL_PERMANENTLY:
                final_status_type = 'filtered' if error_type == ErrorType.CONTENT_FILTER else 'PERMANENT_FAILURE'
                error_message = f"Окончательный провал ({error_type.name})"
                self._handle_task_result((task_info, False, final_status_type, error_message))
    def _handle_task_result(self, result_tuple):
        # Коммитит task-result и атомарно передает размер canonization batch для parallel glossary discovery.
        """
        Централизованно обрабатывает результат выполнения задачи (успех/провал/перепостановка),
        обновляет TaskManager и отправляет событие в шину.
        """
        try:
            returned_task_info, success, status_type, message = result_tuple
            if returned_task_info is None: return
            is_requeued = 'REQUEUED' in status_type
            if is_requeued:
                recovery_checkpoint = _recovery_checkpoint_from_payload(returned_task_info[1])
                if 'NON_COUNTABLE' in status_type and recovery_checkpoint is None:
                    self.task_manager.task_requeued(self.worker_id, returned_task_info) # Обычный возврат в общую очередь
                else:
                    self.task_manager.task_requeued_for_retry(self.worker_id, returned_task_info) # Recovery/countable возврат в приоритетную очередь
            else:
                task_info_for_event, result_data_for_event = None, None
                if success and isinstance(returned_task_info, tuple) and len(returned_task_info) == 2 and isinstance(returned_task_info[0], tuple):
                    task_info_for_event, result_data_for_event = returned_task_info
                else:
                    task_info_for_event = returned_task_info
                task_id, task_payload = task_info_for_event
                task_type = task_payload[0]
                glossary_phase = task_payload[3].get('phase') if task_type == 'glossary_batch_task' and len(task_payload) > 3 and isinstance(task_payload[3], dict) else None
                if success:
                    self.error_analyzer.network_warnings = 0
                    self._post_event('api_connection_healthy')
                    # Для 'hello_task' не делаем ничего, просто считаем успехом
                    if task_type == 'hello_task':
                        return 
                    if task_type in ('epub_chunk', 'raw_text_translation'):
                        self.task_manager.task_done_with_content(
                            self.worker_id, task_info_for_event, result_data_for_event, self.api_provider_name
                        )
                    elif glossary_phase == 'discovery':
                        self.task_manager.task_done(
                            self.worker_id, task_info_for_event,
                            glossary_canonization_batch_size=getattr(self, 'new_terms_limit', 50)
                        )
                    else:
                        self.task_manager.task_done(self.worker_id, task_info_for_event)
                else:
                    if glossary_phase == 'discovery':
                        self.task_manager.task_failed_permanently(
                            self.worker_id, task_info_for_event,
                            glossary_canonization_batch_size=getattr(self, 'new_terms_limit', 50)
                        )
                    else:
                        self.task_manager.task_failed_permanently(self.worker_id, task_info_for_event)
                event_data = {
                    'task_info': task_info_for_event,
                    'result_data': result_data_for_event,
                    'success': success,
                    'error_type': status_type,
                    'message': message
                }
                self._post_event('task_finished', event_data)
        except Exception as e:
            tb = traceback.format_exc()
            self._post_event('log_message', {'message': f"[CRITICAL] Ошибка в _handle_task_result: {e}\n{tb}"})
    async def _execute_task(self, task_info):
        # Маршрутизирует task и привязывает ее identity к async diagnostics context на время processor execution.
        """
        Умный маршрутизатор.
        Версия 3.0: Учитывает PartialGenerationError как счетную ошибку,
        но сохраняет "второй шанс" для больших задач.
        """
        task_id, task_payload = task_info
        task_type = task_payload[0]
        task_history = self.task_manager.get_failure_history(task_info)
        # --- ИЗМЕНЕНИЕ 1: Теперь failure_count - это просто общее число ошибок ---
        failure_count = task_history.get('total_count', 0)
        task_name = self.task_manager._get_task_display_name(task_payload)
        # --- ИЗМЕНЕНИЕ 2: Упрощенная логика смены стратегии ---
        default_stream_mode = {
            'epub_batch': False, 'epub': True, 'epub_chunk': False,
            'glossary_batch_task': True, 'chapter_context_task': True, 'raw_text_translation': True, 'repair_verify_task': False
        }.get(task_type, True)
        use_stream = default_stream_mode
        should_log_strategy = False
        # Для "больших" задач (пакеты и целые главы)
        if task_type in ('epub', 'glossary_batch_task', 'chapter_context_task'):
            # Меняем стратегию только после ВТОРОЙ ошибки (failure_count >= 2).
            # То есть на 3-й и 4-й попытках пробуем альтернативный метод.
            if failure_count >= 2:
                # Если кол-во ошибок 2 или 3 (3-я и 4-я попытки) - инвертируем.
                # Если 4 или 5 (5-я и 6-я, если лимит позволит) - возвращаем дефолт.
                # Логика: (2//2)%2=1 (меняем), (3//2)%2=1 (меняем), (4//2)%2=0 (не меняем)
                if (failure_count // 2) % 2 != 0:
                    use_stream = not default_stream_mode
                should_log_strategy = True
            # Если failure_count == 1 (вторая попытка), мы сюда не заходим,
            # use_stream остается default (STREAM), и лог стратегии не пишется (как и должно быть).
        # Для "маленьких" задач (чанки и др.)
        else:
            # Меняем стратегию с ПЕРВОЙ же ошибки (т.е. когда failure_count >= 1)
            if failure_count > 0:
                # 1 ошибка (2 попытка) -> меняем
                # 2 ошибки (3 попытка) -> возвращаем дефолт
                if failure_count % 2 != 0:
                    use_stream = not default_stream_mode
                should_log_strategy = True
        if should_log_strategy:
            mode_text = "STREAM" if use_stream else "SINGLE"
            # failure_count - это количество уже произошедших ошибок.
            # Значит, текущая попытка - это failure_count + 1.
            self._post_event('log_message', {
                'message': f"⚙️ [STRATEGY] Задача '{task_name}': Попытка #{failure_count + 1}. Выбран режим API: {mode_text}"
            })
        # --- Делегирование выполнения стратегии ---
        processor_class = get_task_processor_class(task_type)
        if not processor_class:
            raise TypeError(f"Неизвестный тип задачи: {task_type}")
        # Создаем экземпляр стратегии, передавая ему себя (воркера) как контекст
        processor_instance = processor_class(self)
        diagnostics = getattr(self, 'run_diagnostics', None)
        task_token = diagnostics.bind_task(task_info) if diagnostics else None
        try:
            # Вызываем метод execute у конкретной стратегии
            return await processor_instance.execute(task_info, use_stream=use_stream)
        finally:
            if diagnostics:
                diagnostics.reset_task(task_token)
    async def _perform_warmup(self) -> bool:
        # Выполняет warmup через тот же request-level scheduler без отдельного task-claim RPM slot.
        """
        Выполняет асинхронный "прогрев" API.
        Возвращает True в случае успеха, False в случае провала.
        """
        hello_task_info = (uuid.uuid4(), ('hello_task',))
        try:
            # _process_single_task_with_retries теперь async и сам управляет своей логикой
            await self._process_single_task_with_retries(hello_task_info)
            # Если метод завершился без исключений SuccessSignal или других,
            # это значит, что он отправил результат в _handle_task_result.
            # Для hello_task успешное завершение без исключений - это успех.
            self._post_event('log_message', {'message': f"🔥 [WARMUP] Ритуал-приветствие для ключа …{self.api_key[-4:]} завершен."})
            return True
        except SuccessSignal:
            # Исключение SuccessSignal от hello_task также является успехом
            self._post_event('log_message', {'message': f"🔥 [WARMUP] Ритуал-приветствие для ключа …{self.api_key[-4:]} завершен."})
            return True
        except Exception as e:
            # Любое другое исключение - это провал.
            # analyze_and_act уже залогировал причину, нам не нужно дублировать.
            self._post_event('log_message', {'message': f"🔻 [WARMUP] Ритуал-приветствие для ключа …{self.api_key[-4:]} провален. Воркер будет остановлен."})
            return False
    def cancel(self):
        # Помечает воркер отмененным, пробуждает scheduler и возвращает его in-progress задачи в очередь.
        self.is_cancelled = True
        self._wake_scheduler()
        if hasattr(self, 'bus') and self.bus:
            try:
                self.bus.event_posted.disconnect(self.on_event)
            except (TypeError, RuntimeError):
                pass
        try:
            self.task_manager.rescue_task_by_worker_id(self.worker_id)
        except Exception:
            pass
