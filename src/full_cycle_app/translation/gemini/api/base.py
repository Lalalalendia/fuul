import threading
import asyncio
import aiohttp
import re
from collections import Counter
from ..utils.async_helpers import run_sync
from .request_scheduler import ApiNetworkControllerRegistry, ApiRequestSchedulerRegistry
from .errors import (
    OperationCancelledError, ContentFilterError, RateLimitExceededError, LocationBlockedError,
    ModelNotFoundError, ValidationFailedError, ProviderRequestError, NetworkError, TransportStalledError, ProviderUnavailableError, PartialGenerationError, TemporaryRateLimitError,
    RequestBudgetExceededError, GracefulShutdownInterrupt, ApiKeyAuthenticationError
)
from full_cycle_app.common.performance import performance_profiler
_thread_local = threading.local()
try:
    import requests
    from requests.exceptions import RequestException as RequestsError
except ImportError:
    requests = None
    class RequestsError(Exception): pass
try:
    import socks
    from aiohttp_socks import ProxyConnector, ProxyType
    PROXY_ERRORS = (socks.ProxyError, socks.GeneralProxyError, socks.ProxyConnectionError)
except (ImportError, AttributeError):
    socks = None
    ProxyConnector = None
    ProxyType = None
    PROXY_ERRORS = ()
def get_worker_loop():
    """Получает или создает event loop для текущего потока воркера."""
    if not hasattr(_thread_local, "loop") or _thread_local.loop.is_closed():
        _thread_local.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_thread_local.loop)
    return _thread_local.loop
class BaseApiHandler:
    """
    Базовый класс-стратегия с умной гибридной логикой.
    Версия 5.0: Исправлена диспетчеризация асинхронных вызовов.
    """
    def __init__(self, worker):
        super().__init__()
        self.worker = worker
        self.is_async_native = self.worker.provider_config.get("is_async", False)
        self.proxy_settings = None
    def _proactive_session_init(self):
        api_timeout = self.worker.provider_config.get("base_timeout", 600)
        loop = get_worker_loop()
        loop.run_until_complete(self._get_or_create_session_internal(api_timeout))
    def setup_client(self, client_override=None, proxy_settings=None):
        """Базовая настройка."""
        self.proxy_settings = proxy_settings
        return True
    @staticmethod
    def _build_transport_trace_config():
        # Emits request-path milestones through trace_request_ctx without coupling the shared session to a worker instance.
        trace = aiohttp.TraceConfig()
        def request_ctx(trace_config_ctx):
            value = getattr(trace_config_ctx, "trace_request_ctx", None)
            return value if isinstance(value, dict) else {}
        async def emit(trace_config_ctx, stage, detail=""):
            ctx = request_ctx(trace_config_ctx)
            callback = ctx.get("stage_callback")
            if callable(callback):
                callback(stage, detail)
        async def dns_start(session, trace_config_ctx, params):
            await emit(trace_config_ctx, "DNS_STARTED", f"host={getattr(params, 'host', '-')}" )
        async def dns_end(session, trace_config_ctx, params):
            await emit(trace_config_ctx, "DNS_OK", f"host={getattr(params, 'host', '-')}" )
        async def dns_cache_hit(session, trace_config_ctx, params):
            await emit(trace_config_ctx, "DNS_CACHE_HIT", f"host={getattr(params, 'host', '-')}" )
        async def connect_start(session, trace_config_ctx, params):
            await emit(trace_config_ctx, "CONNECT_STARTED")
        async def connect_end(session, trace_config_ctx, params):
            await emit(trace_config_ctx, "CONNECTED", "TCP connection established")
            ctx = request_ctx(trace_config_ctx)
            if ctx.get("is_https"):
                await emit(trace_config_ctx, "TLS_OK", "HTTPS handshake completed")
        async def connection_reused(session, trace_config_ctx, params):
            await emit(trace_config_ctx, "CONNECTION_REUSED")
        async def request_chunk_sent(session, trace_config_ctx, params):
            chunk = getattr(params, "chunk", b"")
            try:
                size = len(chunk)
            except TypeError:
                size = 0
            await emit(trace_config_ctx, "REQUEST_SENT", f"body_chunk={size} bytes")
        trace.on_dns_resolvehost_start.append(dns_start)
        trace.on_dns_resolvehost_end.append(dns_end)
        trace.on_dns_cache_hit.append(dns_cache_hit)
        trace.on_connection_create_start.append(connect_start)
        trace.on_connection_create_end.append(connect_end)
        trace.on_connection_reuseconn.append(connection_reused)
        trace.on_request_chunk_sent.append(request_chunk_sent)
        return trace
    async def _get_or_create_session_internal(self, api_timeout=600):
        # Переиспользует thread-local session только при совпадении timeout/proxy transport-конфига.
        proxy_settings = self.proxy_settings or {}
        proxy_enabled = bool(proxy_settings.get('enabled'))
        session_signature = (
            float(api_timeout),
            proxy_enabled,
            proxy_settings.get('type', 'SOCKS5').lower() if proxy_enabled else None,
            proxy_settings.get('host') if proxy_enabled else None,
            proxy_settings.get('port') if proxy_enabled else None,
            proxy_settings.get('user') if proxy_enabled else None,
            proxy_settings.get('pass') if proxy_enabled else None,
        )
        session = getattr(_thread_local, "session", None)
        if session and not session.closed:
            client_session_type = getattr(aiohttp, "ClientSession", None)
            if not isinstance(client_session_type, type) or not isinstance(session, client_session_type):
                _thread_local.session_signature = session_signature
                return session
            if getattr(_thread_local, "session_signature", None) == session_signature:
                return session
            await session.close()
            delattr(_thread_local, "session")
            if hasattr(_thread_local, "session_signature"):
                delattr(_thread_local, "session_signature")
        connector = None
        if proxy_enabled:
            try:
                host = proxy_settings.get('host')
                port = proxy_settings.get('port')
                p_type = proxy_settings.get('type', 'SOCKS5').lower()
                user = proxy_settings.get('user')
                pwd = proxy_settings.get('pass')
                if host and port:
                    auth = f"{user}:{pwd}@" if user and pwd else ""
                    url = f"{p_type}://{auth}{host}:{port}"
                    connector = ProxyConnector.from_url(url, rdns=True)
            except Exception as e:
                print(f"[API ERROR] Не удалось создать прокси-коннектор: {e}")
        timeout = aiohttp.ClientTimeout(total=api_timeout)
        _thread_local.session = aiohttp.ClientSession(
            loop=get_worker_loop(),
            timeout=timeout,
            connector=connector,
            trace_configs=[self._build_transport_trace_config()],
        )
        _thread_local.session_signature = session_signature
        return _thread_local.session
    async def _close_thread_session_internal(self):
        """[Внутренний] Закрывает сессию для текущего потока."""
        if hasattr(_thread_local, "session"):
            session = getattr(_thread_local, "session")
            if session and not session.closed:
                await session.close()
            delattr(_thread_local, "session")
            if hasattr(_thread_local, "session_signature"):
                delattr(_thread_local, "session_signature")
    def _force_session_reset(self):
        """
        [Внутренний] Принудительно удаляет сессию из thread_local.
        Используется при критических ошибках соединения (ServerDisconnected и т.д.),
        чтобы следующий запрос гарантированно создал чистое подключение.
        """
        if hasattr(_thread_local, "session"):
            session = getattr(_thread_local, "session")
            # Пытаемся закрыть корректно, но не блокируемся, если это невозможно синхронно
            if session and not session.closed:
                try:
                    # Создаем задачу на закрытие в текущем лупе, не дожидаясь её
                    loop = get_worker_loop()
                    if loop.is_running():
                        loop.create_task(session.close())
                except Exception:
                    pass # Игнорируем ошибки закрытия, так как мы все равно удаляем ссылку
            delattr(_thread_local, "session")
            if hasattr(_thread_local, "session_signature"):
                delattr(_thread_local, "session_signature")
    def _request_budget_required(self, request_role: str) -> int:
        # Возвращает число RPD slots, которые должны оставаться до старта текущего quality-chain шага.
        return {'semantic_audit': 3, 'targeted_repair': 2}.get(request_role, 1)
    def _preflight_request_budget(self, request_role: str) -> tuple[int | None, int]:
        # Проверяет локальный RPD budget до increment/network и сохраняет recovery reserve для уже начатой главы.
        required = self._request_budget_required(request_role)
        manager = getattr(self.worker, 'settings_manager', None)
        remaining_getter = getattr(manager, 'get_remaining_request_budget', None)
        if not callable(remaining_getter):
            return None, required
        remaining = remaining_getter(
            getattr(self.worker, 'api_key', None),
            getattr(self.worker, 'model_id', None),
            getattr(self.worker, 'rpd_limit', 0),
        )
        if remaining is not None and remaining < required:
            raise RequestBudgetExceededError(
                f'Недостаточно RPD budget для {request_role}: осталось {remaining}, требуется {required}.',
                request_role=request_role,
                remaining=remaining,
                required=required,
            )
        return remaining, required
    def _request_scheduler_identity(self) -> tuple[str, str, str, int, int, float]:
        # Определяет provider/key/model bucket и configured RPM/TPM/RPS ceilings текущего handler instance.
        worker = self.worker
        provider_config = getattr(worker, 'provider_config', {}) or {}
        model_config = getattr(worker, 'model_config', {}) or {}
        provider_id = (
            getattr(self, 'api_provider_name', None)
            or getattr(worker, 'api_provider_name', None)
            or provider_config.get('display_name')
            or provider_config.get('handler_class')
            or type(self).__name__
        )
        session_id = getattr(worker, 'session_id', None)
        if session_id:
            provider_id = f'{session_id}|{provider_id}'
        api_key = getattr(self, 'api_key', None) or getattr(worker, 'api_key', '')
        model_id = getattr(self, 'model_id', None) or getattr(worker, 'model_id', None) or model_config.get('id') or 'unknown'
        rpm_limit = getattr(self, 'rpm_limit', None)
        if rpm_limit is None:
            rpm_limit = getattr(worker, 'rpm_limit', None)
        if rpm_limit is None:
            rpm_limit = getattr(worker, 'rpm_value', None)
        if rpm_limit is None:
            rpm_limit = model_config.get('rpm', provider_config.get('rpm', 0))
        tpm_limit = model_config.get('tpm', provider_config.get('tpm', 0))
        rps_limit = model_config.get('rps', provider_config.get('rps', 0))
        return str(provider_id), str(api_key or ''), str(model_id), max(0, int(rpm_limit or 0)), max(0, int(tpm_limit or 0)), max(0.0, float(rps_limit or 0.0))
    def _request_scheduler(self):
        # Возвращает общий scheduler и без ломки legacy ApiKeyManager применяет optional TPM/RPS ceilings.
        provider_id, api_key, model_id, rpm_limit, tpm_limit, rps_limit = self._request_scheduler_identity()
        key_manager = getattr(self.worker, 'api_key_manager', None)
        scheduler_getter = getattr(key_manager, 'get_request_scheduler', None)
        if callable(scheduler_getter):
            scheduler = scheduler_getter(provider_id, api_key, model_id, rpm_limit)
            snapshot_getter = getattr(scheduler, 'snapshot', None)
            snapshot = snapshot_getter() if callable(snapshot_getter) else {}
            if tpm_limit > 0 and (not snapshot.get('tpm_limit') or tpm_limit < snapshot['tpm_limit']):
                setter = getattr(scheduler, 'set_tpm', None)
                if callable(setter):
                    setter(tpm_limit)
            if rps_limit > 0 and (not snapshot.get('rps_limit') or rps_limit < snapshot['rps_limit']):
                setter = getattr(scheduler, 'set_rps', None)
                if callable(setter):
                    setter(rps_limit)
            return scheduler
        explicit = getattr(self.worker, 'api_request_scheduler', None)
        if explicit is not None and hasattr(explicit, 'acquire'):
            return explicit
        owner = getattr(self.worker, 'settings_manager', None) or self.worker
        registry = getattr(owner, '_api_request_scheduler_registry', None)
        if registry is None:
            registry = ApiRequestSchedulerRegistry()
            try:
                setattr(owner, '_api_request_scheduler_registry', registry)
            except (AttributeError, TypeError):
                registry = getattr(self, '_local_request_scheduler_registry', None) or registry
                self._local_request_scheduler_registry = registry
        return registry.get_scheduler(provider_id, api_key, model_id, rpm_limit, tpm_limit, rps_limit)
    def _raise_if_request_start_forbidden(self):
        # Запрещает новый provider start после cancellation или перехода worker в graceful drain.
        if getattr(self.worker, 'is_cancelled', False):
            raise OperationCancelledError('API-вызов отменен до provider start.')
        if getattr(self.worker, 'is_shutting_down', False):
            raise GracefulShutdownInterrupt('Worker перешел в graceful drain до provider start.')
    async def _acquire_request_slot(self, request_role: str, token_cost: int = 0):
        # Ожидает request-level RPM/RPS/TPM permit и снимает queued coroutine при cancellation/graceful drain.
        scheduler = self._request_scheduler()
        try:
            permit = await scheduler.acquire(
                request_role,
                token_cost=token_cost,
                is_cancelled=lambda: bool(getattr(self.worker, 'is_cancelled', False) or getattr(self.worker, 'is_shutting_down', False)),
            )
        except TypeError:
            permit = await scheduler.acquire(
                request_role,
                is_cancelled=lambda: bool(getattr(self.worker, 'is_cancelled', False) or getattr(self.worker, 'is_shutting_down', False)),
            )
        except OperationCancelledError:
            self._raise_if_request_start_forbidden()
            raise
        try:
            self._raise_if_request_start_forbidden()
        except (OperationCancelledError, GracefulShutdownInterrupt):
            scheduler.refund(permit)
            raise
        return scheduler, permit
    def _network_controller(self):
        # Возвращает session-wide network controller, общий для всех ключей и моделей текущего запуска.
        worker = self.worker
        key_manager = getattr(worker, 'api_key_manager', None)
        api_keys = getattr(key_manager, 'api_keys', None) or []
        key_count = max(1, len(api_keys))
        per_key_concurrency = max(1, int(getattr(worker, 'max_concurrent_requests', 0) or 1))
        provider_config = getattr(worker, 'provider_config', {}) or {}
        model_config = getattr(worker, 'model_config', {}) or {}
        max_inflight = getattr(worker, 'network_max_inflight', None)
        if max_inflight is None:
            max_inflight = key_count * per_key_concurrency
            configured_cap = model_config.get('global_max_concurrent_requests', provider_config.get('global_max_concurrent_requests'))
            try:
                configured_cap = int(configured_cap or 0)
            except (TypeError, ValueError):
                configured_cap = 0
            if configured_cap > 0:
                max_inflight = min(max_inflight, configured_cap)
        start_interval = getattr(worker, 'network_start_interval_seconds', None)
        if start_interval is None:
            start_interval = model_config.get(
                'global_request_start_interval_seconds',
                provider_config.get('global_request_start_interval_seconds', 0.20),
            )
        identity = str(getattr(worker, 'session_id', None) or 'default')
        controller_getter = getattr(key_manager, 'get_network_controller', None)
        if callable(controller_getter):
            return controller_getter(identity, max_inflight, start_interval)
        owner = getattr(worker, 'settings_manager', None) or worker
        registry = getattr(owner, '_api_network_controller_registry', None)
        if registry is None:
            registry = ApiNetworkControllerRegistry()
            try:
                setattr(owner, '_api_network_controller_registry', registry)
            except (AttributeError, TypeError):
                registry = getattr(self, '_local_network_controller_registry', None) or registry
                self._local_network_controller_registry = registry
        return registry.get_controller(identity, max_inflight, start_interval)
    async def _acquire_network_slot(self, request_role: str):
        # Ожидает global pacing/inflight permit и снимает queued coroutine при cancellation/graceful drain.
        controller = self._network_controller()
        try:
            permit = await controller.acquire(
                request_role,
                is_cancelled=lambda: bool(getattr(self.worker, 'is_cancelled', False) or getattr(self.worker, 'is_shutting_down', False)),
            )
        except OperationCancelledError:
            self._raise_if_request_start_forbidden()
            raise
        try:
            self._raise_if_request_start_forbidden()
        except (OperationCancelledError, GracefulShutdownInterrupt):
            controller.finish(permit, 'neutral')
            raise
        return controller, permit
    def _network_outcome_for_error(self, error: Exception) -> str:
        # A no-progress timeout is ambiguous: retry it, but do not declare the user's network OFFLINE.
        if isinstance(error, TransportStalledError):
            return 'neutral'
        if isinstance(error, ProviderUnavailableError):
            return 'provider_error'
        if isinstance(error, PartialGenerationError):
            reason = str(getattr(error, 'reason', '') or '').upper()
            if reason == 'TRANSPORT_STALLED':
                return 'neutral'
            if bool(getattr(error, 'is_network_partial', False)):
                return 'network_error'
        if isinstance(error, NetworkError):
            return 'network_error'
        if isinstance(error, OperationCancelledError):
            return 'neutral'
        return 'success'
    def _finish_network_request(self, controller, permit, outcome: str, error: Exception | None = None) -> dict:
        # Освобождает global inflight permit, прикрепляет diagnostics state и логирует только health-переходы.
        retry_after = float(getattr(error, 'delay_seconds', 0.0) or 0.0) if outcome == 'provider_error' else 0.0
        snapshot = controller.finish(permit, outcome, retry_after=retry_after)
        if error is not None:
            try:
                error.network_controller_state = snapshot
            except (AttributeError, TypeError):
                pass
        post_event = getattr(self.worker, '_post_event', None)
        if snapshot.get('state_changed') and callable(post_event):
            post_event('network_resilience_state_changed', snapshot)
            state = snapshot.get('state')
            previous_state = snapshot.get('previous_state')
            health_state = snapshot.get('health_state') or state
            failure_scope = snapshot.get('failure_scope')
            if state == 'open' and failure_scope == 'provider':
                post_event('log_message', {'message': f"☁️ Gemini временно недоступен: глобальная пауза {snapshot.get('circuit_remaining', 0.0):.1f}с для всех ключей, inflight {snapshot.get('max_inflight')}/{snapshot.get('base_max_inflight')}."})
            elif state == 'open':
                post_event('log_message', {'message': f"🌐 Сеть нестабильна: OFFLINE, общая пауза {snapshot.get('circuit_remaining', 0.0):.1f}с, inflight {snapshot.get('max_inflight')}/{snapshot.get('base_max_inflight')}."})
            elif outcome == 'provider_error' and state == 'degraded':
                post_event('log_message', {'message': f"☁️ Gemini отвечает нестабильно ({health_state}): inflight {snapshot.get('max_inflight')}/{snapshot.get('base_max_inflight')}, ошибки={float(snapshot.get('recent_error_ratio', 0.0) or 0.0) * 100:.0f}%, старт каждые {snapshot.get('start_interval_seconds', 0.0):.2f}с."})
            elif outcome == 'network_error' and state == 'degraded':
                post_event('log_message', {'message': f"🌐 Снижаю сетевую нагрузку ({health_state}): inflight {snapshot.get('max_inflight')}/{snapshot.get('base_max_inflight')}, ошибки={float(snapshot.get('recent_error_ratio', 0.0) or 0.0) * 100:.0f}%, старт каждые {snapshot.get('start_interval_seconds', 0.0):.2f}с."})
            elif outcome == 'success' and previous_state in {'open', 'half_open'}:
                if failure_scope == 'provider':
                    post_event('log_message', {'message': '☁️ Gemini снова отвечает. Нагрузка будет увеличиваться постепенно.'})
                else:
                    post_event('log_message', {'message': '🌐 Соединение восстановлено. Нагрузка будет увеличиваться постепенно.'})
        return snapshot
    def _apply_request_backoff(self, scheduler, error: Exception) -> None:
        # Применяет per-key cooldown только к provider rate-limit; transport pause принадлежит session-wide network controller.
        if isinstance(error, TemporaryRateLimitError):
            scheduler.apply_cooldown(getattr(error, 'delay_seconds', 60))
        if isinstance(error, TemporaryRateLimitError) and scheduler.get_rpm() > 1:
            before = scheduler.get_rpm()
            scheduler.decrease_rpm(percentage=25)
            error.scheduler_rpm_before = before
            error.scheduler_rpm_after = scheduler.get_rpm()
            error.scheduler_rpm_penalty_applied = True
        try:
            error.request_scheduler = scheduler
        except (AttributeError, TypeError):
            pass
    def _validate_request_envelope(self, prompt, max_output_tokens=None) -> dict:
        # Проверяет conservative input/output/context/payload ceilings до любого quota consumption или ожидания scheduler.
        worker = self.worker
        provider_config = getattr(worker, 'provider_config', {}) or {}
        model_config = getattr(worker, 'model_config', {}) or {}
        configured_output = max(0, int(model_config.get('max_output_tokens', 0) or 0))
        if max_output_tokens is None:
            output_limit = configured_output
        else:
            output_limit = int(max_output_tokens)
            if output_limit < 0:
                raise ValidationFailedError(f'max_output_tokens не может быть отрицательным: {output_limit}.')
            if configured_output > 0 and output_limit > configured_output:
                raise ValidationFailedError(f'max_output_tokens={output_limit} превышает лимит модели {configured_output}.')
        prompt_builder = getattr(worker, 'prompt_builder', None)
        system_instruction = getattr(prompt_builder, 'system_instruction', None) or ''
        prompt_bytes = len(str(prompt or '').encode('utf-8'))
        system_bytes = len(str(system_instruction).encode('utf-8'))
        input_token_upper_bound = prompt_bytes + system_bytes + 512
        payload_bytes = prompt_bytes + system_bytes + 4096
        context_limit = max(0, int(model_config.get('context_length', model_config.get('context_window', 0)) or 0))
        max_request_bytes = max(0, int(model_config.get('max_request_bytes', provider_config.get('max_request_bytes', 0)) or 0))
        tpm_limit = max(0, int(model_config.get('tpm', provider_config.get('tpm', 0)) or 0))
        conservative_token_cost = input_token_upper_bound + output_limit
        if context_limit > 0 and conservative_token_cost > context_limit:
            raise ValidationFailedError(
                f'Request envelope превышает context limit: safe_input={input_token_upper_bound}, output={output_limit}, context={context_limit}.'
            )
        if max_request_bytes > 0 and payload_bytes > max_request_bytes:
            raise ValidationFailedError(f'Request payload {payload_bytes} bytes превышает configured limit {max_request_bytes}.')
        if tpm_limit > 0 and conservative_token_cost > tpm_limit:
            raise ValidationFailedError(
                f'Один request требует conservative token budget {conservative_token_cost}, что превышает TPM={tpm_limit}.'
            )
        return {
            'input_token_upper_bound': input_token_upper_bound,
            'output_token_limit': output_limit,
            'conservative_token_cost': conservative_token_cost,
            'payload_bytes_upper_bound': payload_bytes,
            'context_limit': context_limit,
            'max_request_bytes': max_request_bytes,
            'tpm_limit': tpm_limit,
        }
    def _consume_request_budget_atomically(self, request_role: str) -> tuple[int | None, int | None, int]:
        # Атомарно потребляет один RPD slot после scheduler/network gates и сохраняет quality-chain reserve requirement.
        required = self._request_budget_required(request_role)
        manager = getattr(self.worker, 'settings_manager', None)
        atomic_consumer = getattr(manager, 'try_consume_request_budget', None)
        if callable(atomic_consumer):
            allowed, remaining_before, remaining_after = atomic_consumer(
                getattr(self.worker, 'api_key', None),
                getattr(self.worker, 'model_id', None),
                getattr(self.worker, 'rpd_limit', 0),
                required=required,
            )
            if not allowed:
                remaining = 0 if remaining_before is None else remaining_before
                raise RequestBudgetExceededError(
                    f'Недостаточно атомарного RPD budget для {request_role}: осталось {remaining}, требуется {required}.',
                    request_role=request_role,
                    remaining=remaining,
                    required=required,
                )
            return remaining_before, remaining_after, required
        remaining_before, required = self._preflight_request_budget(request_role)
        increment = getattr(manager, 'increment_request_count', None)
        if callable(increment):
            increment(getattr(self.worker, 'api_key', None), getattr(self.worker, 'model_id', None))
        remaining_after = None if remaining_before is None else max(0, remaining_before - 1)
        return remaining_before, remaining_after, required
    def _request_temperature_override(self, request_role: str) -> float | None:
        # Возвращает строгую generation temperature только для repair-ролей, не меняя пользовательский literary translation режим.
        return {
            'missing_repair': 0.20,
            'alignment_repair': 0.20,
            'completeness_repair': 0.25,
            'missing_unit_repair': 0.20,
            'repair_verify': 0.15,
            'deterministic_repair': 0.20,
            'targeted_repair': 0.20,
            'chapter_context': 0.15,
            'semantic_preflight': 0.15,
        }.get(str(request_role or ''))
    async def execute_api_call(self, prompt, log_prefix, allow_incomplete=False, debug=False, use_stream=True, max_output_tokens=None, request_role='translation'):
        # Выполняет provider request через hard envelope, RPM/RPS/TPM scheduler, network gate и атомарный fail-closed RPD admission.
        # Provider-specific prepare hook выполняется ДО RPD/scheduler admission, чтобы model failover
        # учитывался правильным model bucket уже на следующем requeue.
        prepare_request = getattr(self, 'prepare_request_model', None)
        if callable(prepare_request):
            prepare_request(request_role=request_role)
        diagnostics = getattr(self.worker, 'run_diagnostics', None)
        temperature_override = self._request_temperature_override(request_role)
        call_id = diagnostics.start_api_call(
            self.worker,
            prompt,
            log_prefix,
            allow_incomplete=allow_incomplete,
            use_stream=use_stream,
            debug=debug,
            max_output_tokens=max_output_tokens,
            request_role=request_role,
        ) if diagnostics else None
        if diagnostics:
            diagnostics.annotate_api_call(
                call_id, stage='generation_policy', status='configured',
                decision='role_temperature_override' if temperature_override is not None else 'user_temperature',
                details={
                    'request_role': request_role,
                    'effective_temperature': temperature_override if temperature_override is not None else getattr(self.worker, 'temperature', None),
                },
            )
        try:
            envelope = self._validate_request_envelope(prompt, max_output_tokens=max_output_tokens)
        except ValidationFailedError as error:
            if diagnostics:
                diagnostics.annotate_api_call(call_id, stage='hard_envelope', status='blocked', reason=str(error), decision='request_envelope_blocked')
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        if diagnostics:
            diagnostics.annotate_api_call(call_id, stage='hard_envelope', status='allowed', decision='request_envelope_allowed', details=envelope)
        try:
            remaining, required = self._preflight_request_budget(request_role)
        except RequestBudgetExceededError as error:
            if diagnostics:
                diagnostics.annotate_api_call(
                    call_id,
                    stage='rpd_budget',
                    status='blocked',
                    reason=str(error),
                    decision='rpd_budget_blocked',
                    details={'request_role': request_role, 'remaining': error.remaining, 'required': error.required},
                )
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        if diagnostics and remaining is not None:
            diagnostics.annotate_api_call(
                call_id,
                stage='rpd_budget',
                status='allowed',
                decision='rpd_budget_allowed',
                details={'request_role': request_role, 'remaining_before': remaining, 'required': required},
            )
        try:
            scheduler, permit = await self._acquire_request_slot(request_role, envelope['conservative_token_cost'])
        except GracefulShutdownInterrupt as error:
            if diagnostics:
                diagnostics.annotate_api_call(call_id, stage='request_scheduler', status='cancelled', reason=str(error), decision='graceful_requeue_before_provider', details={'request_role': request_role})
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        except OperationCancelledError as error:
            if diagnostics:
                diagnostics.annotate_api_call(call_id, stage='request_scheduler', status='cancelled', reason=str(error), decision='cancelled_before_provider', details={'request_role': request_role})
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        snapshot = scheduler.snapshot()
        performance_profiler.record(
            "api.wait",
            f"request_scheduler.{request_role}",
            duration_ms=max(0.0, float(getattr(permit, 'waited_seconds', 0.0) or 0.0)) * 1000.0,
            details={
                "model": str(getattr(self.worker, 'model_id', '') or ''),
                "rpm": int(getattr(permit, 'rpm_limit', 0) or 0),
                "queue_depth": int(getattr(permit, 'queue_depth', 0) or 0),
            },
        )
        if diagnostics:
            diagnostics.annotate_api_call(
                call_id,
                stage='request_scheduler',
                status='granted',
                decision='provider_start_allowed',
                details={
                    'request_role': request_role,
                    'wait_seconds': permit.waited_seconds,
                    'queue_depth_on_enqueue': permit.queue_depth,
                    'rpm': permit.rpm_limit,
                    'rps': getattr(permit, 'rps_limit', 0.0),
                    'tpm': getattr(permit, 'tpm_limit', 0),
                    'token_cost': getattr(permit, 'token_cost', 0),
                    'interval_seconds': permit.interval_seconds,
                    'queued_after_grant': snapshot['queue_depth'],
                    'cooldown_remaining': snapshot['cooldown_remaining'],
                    'tpm_remaining': snapshot.get('tpm_remaining'),
                },
            )
        try:
            remaining, required = self._preflight_request_budget(request_role)
        except RequestBudgetExceededError as error:
            scheduler.refund(permit)
            if diagnostics:
                diagnostics.annotate_api_call(
                    call_id,
                    stage='rpd_budget',
                    status='blocked',
                    reason=str(error),
                    decision='rpd_budget_blocked_after_wait',
                    details={'request_role': request_role, 'remaining': error.remaining, 'required': error.required},
                )
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        try:
            network_controller, network_permit = await self._acquire_network_slot(request_role)
        except GracefulShutdownInterrupt as error:
            scheduler.refund(permit)
            if diagnostics:
                diagnostics.annotate_api_call(call_id, stage='network_controller', status='cancelled', reason=str(error), decision='graceful_requeue_before_provider', details={'request_role': request_role})
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        except OperationCancelledError as error:
            scheduler.refund(permit)
            if diagnostics:
                diagnostics.annotate_api_call(call_id, stage='network_controller', status='cancelled', reason=str(error), decision='cancelled_before_provider', details={'request_role': request_role})
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        network_snapshot = network_controller.snapshot()
        performance_profiler.record(
            "api.wait",
            f"network_controller.{request_role}",
            duration_ms=max(0.0, float(getattr(network_permit, 'waited_seconds', 0.0) or 0.0)) * 1000.0,
            details={
                "model": str(getattr(self.worker, 'model_id', '') or ''),
                "max_inflight": int(getattr(network_permit, 'max_inflight', 0) or 0),
                "state": str(getattr(network_permit, 'state', '') or ''),
            },
        )
        if diagnostics:
            diagnostics.annotate_api_call(
                call_id,
                stage='network_controller',
                status='granted',
                decision='network_start_allowed',
                details={
                    'request_role': request_role,
                    'wait_seconds': network_permit.waited_seconds,
                    'inflight_at_grant': network_permit.inflight_at_grant,
                    'max_inflight': network_permit.max_inflight,
                    'start_interval_seconds': network_permit.start_interval_seconds,
                    'state': network_permit.state,
                    'queue_depth_after_grant': network_snapshot['queue_depth'],
                },
            )
        try:
            self._raise_if_request_start_forbidden()
        except (OperationCancelledError, GracefulShutdownInterrupt) as error:
            self._finish_network_request(network_controller, network_permit, 'neutral')
            scheduler.refund(permit)
            if diagnostics:
                diagnostics.annotate_api_call(call_id, stage='provider_start', status='cancelled', reason=str(error), decision='graceful_requeue_before_provider' if isinstance(error, GracefulShutdownInterrupt) else 'cancelled_before_provider', details={'request_role': request_role})
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        try:
            remaining_before, remaining_after, required = self._consume_request_budget_atomically(request_role)
        except RequestBudgetExceededError as error:
            self._finish_network_request(network_controller, network_permit, 'neutral')
            scheduler.refund(permit)
            if diagnostics:
                diagnostics.annotate_api_call(
                    call_id,
                    stage='rpd_budget',
                    status='blocked',
                    reason=str(error),
                    decision='atomic_rpd_budget_blocked',
                    details={'request_role': request_role, 'remaining': error.remaining, 'required': error.required},
                )
                diagnostics.finish_api_error(call_id, error, original_error=error)
            raise
        if diagnostics:
            diagnostics.annotate_api_call(
                call_id,
                stage='rpd_budget',
                status='committed',
                decision='atomic_provider_slot_consumed',
                details={'request_role': request_role, 'remaining_before': remaining_before, 'remaining_after': remaining_after, 'required': required},
            )
        provider_started = True
        try:
            with performance_profiler.span(
                "api.provider",
                f"{str(getattr(self.worker, 'model_id', '') or 'model')}.{request_role}",
                units=len(str(prompt or "")),
                details={
                    "provider": str(getattr(self, 'api_provider_name', '') or type(self).__name__),
                    "model": str(getattr(self.worker, 'model_id', '') or ''),
                    "role": request_role,
                    "stream": bool(use_stream),
                },
            ):
                if self.is_async_native:
                    result = await self._async_executor(prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override)
                else:
                    result = await self._sync_executor_wrapper(prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override)
            self._finish_network_request(network_controller, network_permit, 'success')
            provider_success = getattr(self, 'note_provider_success', None)
            if callable(provider_success):
                provider_success()
            if diagnostics:
                diagnostics.finish_api_success(call_id, result)
            return result
        except asyncio.CancelledError as error:
            if self.worker.is_cancelled:
                self._finish_network_request(network_controller, network_permit, 'neutral')
                processed_error = OperationCancelledError('Операция отменена системой (asyncio.CancelledError)')
                if diagnostics:
                    diagnostics.finish_api_error(call_id, processed_error, original_error=error)
                raise processed_error
            error_msg = 'Запрос прерван (CancelledError). Вероятная причина: таймаут DNS или сброс соединения.'
            try:
                self._process_exception_and_counters(NetworkError(error_msg, delay_seconds=10))
            except Exception as processed_error:
                outcome = self._network_outcome_for_error(processed_error) if provider_started else 'neutral'
                self._finish_network_request(network_controller, network_permit, outcome, processed_error)
                self._apply_request_backoff(scheduler, processed_error)
                if diagnostics:
                    diagnostics.finish_api_error(call_id, processed_error, original_error=error)
                raise
        except Exception as error:
            try:
                self._process_exception_and_counters(error)
            except Exception as processed_error:
                outcome = self._network_outcome_for_error(processed_error) if provider_started else 'neutral'
                self._finish_network_request(network_controller, network_permit, outcome, processed_error)
                self._apply_request_backoff(scheduler, processed_error)
                if diagnostics:
                    diagnostics.finish_api_error(call_id, processed_error, original_error=error)
                raise
    async def _await_api_or_cancellation(self, api_awaitable, api_timeout: float):
        # Соревнуется API-вызов с отменой воркера и гарантированно убирает обе asyncio-задачи.
        api_task = asyncio.create_task(asyncio.wait_for(api_awaitable, timeout=api_timeout))
        checker_task = asyncio.create_task(self._cancellation_checker())
        try:
            done, _ = await asyncio.wait({api_task, checker_task}, return_when=asyncio.FIRST_COMPLETED)
            if checker_task in done:
                api_task.cancel()
                await asyncio.gather(api_task, return_exceptions=True)
                raise OperationCancelledError("Отмена обнаружена во время ожидания API")
            return await api_task
        except asyncio.TimeoutError as exc:
            raise TransportStalledError(
                f"API call exceeded the global timeout ({api_timeout}s); local OFFLINE state is not proven.",
                delay_seconds=30,
                transport_stage='API_GLOBAL_TIMEOUT',
            ) from exc
        finally:
            if not api_task.done():
                api_task.cancel()
            if not checker_task.done():
                checker_task.cancel()
            await asyncio.gather(api_task, checker_task, return_exceptions=True)
    async def _async_executor(self, prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override):
        # Выполняет native-async API с единым контрактом отмены, таймаута и request-role generation policy.
        api_coroutine = self.call_api(
            prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override
        )
        api_timeout = self.worker.provider_config.get("base_timeout", 600)
        return await self._await_api_or_cancellation(api_coroutine, api_timeout)
    async def _sync_executor_wrapper(self, prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override):
        # Выполняет sync API в daemon-потоке, передавая ту же request-role generation policy, что и native-async путь.
        api_timeout = self.worker.provider_config.get("base_timeout", 600)
        api_coroutine = run_sync(
            self.call_api,
            prompt, log_prefix, allow_incomplete, use_stream, debug, max_output_tokens, temperature_override,
            timeout=None
        )
        return await self._await_api_or_cancellation(api_coroutine, api_timeout)
    async def _cancellation_checker(self):
        """Пингует флаг отмены каждые 200мс."""
        while not self.worker.is_cancelled:
            await asyncio.sleep(0.2)
    def call_api(self, prompt, log_prefix, allow_incomplete=False, use_stream=True, debug=False, max_output_tokens=None, temperature_override=None):
        # Определяет единый provider contract, включая optional request-role temperature override.
        """
        Основной метод. Реализации должны вызывать self._get_or_create_session_internal().
        """
        raise NotImplementedError
    def _process_exception_and_counters(self, e: Exception):
        # Классифицирует post-admission provider errors без unsafe RPD rollback после неопределенного network outcome.
        if isinstance(e, PartialGenerationError):
            if bool(getattr(e, 'is_network_partial', False)):
                self._force_session_reset()
                raise e
            # Проводим диагностику текста на зацикливание
            if self._detect_looping(e.partial_text):
                # ВМЕШАТЕЛЬСТВО: Если найден цикл, превращаем ошибку в ValidationFailedError.
                # Это заставит воркер сбросить текущий прогресс и начать генерацию заново,
                # вместо того чтобы продолжать дописывать повторяющийся бред.
                raise ValidationFailedError(f"Обнаружено зацикливание текста в прерванном ответе. Причина сброса: {e.reason}")
            # Если цикла нет - пробрасываем как есть (воркер попробует дописать)
            raise e
        # Стандартная обработка ошибок
        if isinstance(e, (
            OperationCancelledError, ContentFilterError, ValidationFailedError, ProviderRequestError, ApiKeyAuthenticationError
        )):
            raise e
        # После атомарного provider admission запрос считается потраченным fail-closed: transport/429 не доказывают отсутствие provider start.
        # ЛОГИКА СБРОСА СЕССИИ
        # Если это NetworkError или ошибка aiohttp, сбрасываем сессию,
        # так как коннектор может быть в "битом" состоянии.
        is_aiohttp_error = isinstance(e, (aiohttp.ClientError, asyncio.TimeoutError, OSError))
        # Проверяем также по тексту ошибки, если она завернута
        error_text = str(e).lower()
        is_disconnect = "disconnected" in error_text or "connection" in error_text or "closed" in error_text
        if is_aiohttp_error or is_disconnect or (isinstance(e, NetworkError) and not isinstance(e, ProviderUnavailableError)):
            self._force_session_reset()
        if ("http error" in error_text and "403" in error_text) or ("http 403" in error_text):
            raise LocationBlockedError(f"Ошибка доступа 403") from e
        # Далее стандартная классификация для ретраев
        if isinstance(e, (
            NetworkError, TemporaryRateLimitError, RateLimitExceededError, LocationBlockedError, ModelNotFoundError
        )):
            raise e
        if "cannot connect to host" in error_text or "getaddrinfo failed" in error_text:
            raise NetworkError(f"Нет связи с сервером, или нет интернета.", delay_seconds=60) from e
        if isinstance(e, aiohttp.ClientResponseError) and e.status == 429:
            raise TemporaryRateLimitError(f"Превышен минутный лимит (код 429)", delay_seconds=65) from e
        if isinstance(e, aiohttp.ClientPayloadError):
            error_msg = "Сетевой сбой: Некорректный ответ Сервера."
            raise NetworkError(error_msg, delay_seconds=30) from e
        if isinstance(e, aiohttp.ClientResponseError) and e.status in [401, 403]:
            raise NetworkError(f"Доступ запрещен (код {e.status}): {e.reason}", delay_seconds=30) from e
        if 'api key not valid' in error_text or 'permission denied' in error_text:
            raise ApiKeyAuthenticationError(f"Невалидный/заблокированный API ключ …{self.worker.api_key[-4:]}: {str(e)}") from e
        if "вам включили лимиты" in error_text or "quota_exceeded" in error_text:
            raise RateLimitExceededError(str(e))
        if "user location is not supported" in error_text:
            raise LocationBlockedError(f"Геоблок: {str(e)}") from e
        if "model" in error_text and ("not found" in error_text or "is not supported" in error_text):
            raise ModelNotFoundError(f"Модель не найдена: {str(e)}") from e
        if isinstance(e, (aiohttp.ClientError, asyncio.TimeoutError, RequestsError, OSError) + PROXY_ERRORS):
            error_msg = f"Сетевой сбой ({type(e).__name__}): {str(e)}"
            raise NetworkError(error_msg, delay_seconds=30) from e
        raise e
    def _detect_looping(self, text):
        """
        [Диагностика 2.0] Статистический анализ зацикливания.
        Проверяет периодичность повторов и кластеризацию повторяющихся блоков.
        """
        if not text: return False
        # 1. Парсинг и очистка
        raw_blocks = re.split(r'</p>|\n\s*\n', text)
        blocks = []
        for b in raw_blocks:
            clean = re.sub(r'<[^>]+>', '', b).strip()
            if clean: blocks.append(clean)
        if len(blocks) < 4: return False
        # 2. Картирование: Текст -> Список индексов вхождений
        index_map = {}
        for idx, block in enumerate(blocks):
            if block not in index_map: index_map[block] = []
            index_map[block].append(idx)
        # 3. Критерий А: Одиночный периодический цикл (Oscillation)
        # "Если один абзац имеет вхождения > 3 и дистанция повторяется в 70% случаев"
        for block, indices in index_map.items():
            count = len(indices)
            if count <= 1: continue
            # Для коротких фраз повышаем порог, чтобы не ловить "Он кивнул."
            is_short = len(block) < 30
            required_count = 5 if is_short else 4
            if count >= required_count:
                # Вычисляем дистанции (шаги) между вхождениями: [2, 5, 8] -> [3, 3]
                diffs = [indices[i+1] - indices[i] for i in range(len(indices)-1)]
                if not diffs: continue
                # Анализ частоты дистанций
                dist_counts = Counter(diffs)
                most_common_dist, freq = dist_counts.most_common(1)[0]
                # Если одна и та же дистанция встречается в >= 70% случаев -> это ритмичный цикл
                if freq / len(diffs) >= 0.70:
                    return True
        # 4. Критерий Б: Сценарная петля (Cluster Loop)
        # "Если три абзаца рядом имеют множественные вхождения"
        consecutive_repeats = 0
        for idx, block in enumerate(blocks):
            # Проверяем, встречается ли этот блок где-то еще в тексте
            if len(index_map[block]) > 1:
                consecutive_repeats += 1
            else:
                consecutive_repeats = 0
            # Если нашли цепочку из 3 подряд идущих блоков, которые есть где-то еще
            if consecutive_repeats >= 3:
                # Доп. проверка: суммарная длина должна быть значимой (исключаем диалог "Да/Нет/Да")
                b1 = blocks[idx]
                b2 = blocks[idx-1]
                b3 = blocks[idx-2]
                if (len(b1) + len(b2) + len(b3)) > 60:
                     return True
        return False
from abc import ABC, abstractmethod
class BaseServer(ABC):
    """
    Абстрактный базовый класс для локальных серверов (стратегия).
    Определяет интерфейс управления жизненным циклом и валидации.
    """
    def __init__(self, port=None):
        self.port = port
        self._is_running = False
    @abstractmethod
    def start(self, anonymous=True):
        """Запускает сервер в отдельном потоке."""
        pass
    @abstractmethod
    def stop(self):
        """Останавливает сервер."""
        pass
    @abstractmethod
    def is_running(self) -> bool:
        """Возвращает True, если сервер активен и отвечает."""
        pass
    @abstractmethod
    def get_url(self) -> str | None:
        """Возвращает базовый URL запущенного сервера (например http://127.0.0.1:PORT)."""
        pass
    @abstractmethod
    def validate_token(self, token: str) -> dict:
        """
        Проверяет один токен.
        Return: {'valid': bool, 'message': str, 'email': str, 'is_pro': bool}
        """
        pass
    @abstractmethod
    def validate_batch(self, tokens: list) -> list:
        """
        Проверяет список токенов.
        Return: list[dict] (результаты validate_token + поле 'token')
        """
        pass
