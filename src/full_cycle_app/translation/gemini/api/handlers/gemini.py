import aiohttp
import asyncio
import codecs
import json
import traceback
import re
import time
import threading
from ..base import BaseApiHandler
from .. import config as api_config
from ..errors import (
    ContentFilterError, NetworkError, TransportStalledError, ProviderUnavailableError, LocationBlockedError, 
    RateLimitExceededError, ModelNotFoundError, ValidationFailedError, ProviderRequestError,
    TemporaryRateLimitError, PartialGenerationError, ApiKeyAuthenticationError
)
class GeminiApiHandler(BaseApiHandler):
    DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 120.0
    _MODEL_FAILOVER_LOCK = threading.RLock()

    def _model_failover_policy(self) -> dict:
        # Читает session model-failover policy из provider config; неизвестные/другие модели не переключаются самовольно.
        raw = (getattr(self.worker, 'provider_config', {}) or {}).get('model_failover') or {}
        if not isinstance(raw, dict):
            return {}
        chain = tuple(str(item or '').strip() for item in (raw.get('chain') or ()) if str(item or '').strip())
        try:
            threshold = max(1, int(raw.get('provider_error_threshold', 2) or 2))
        except (TypeError, ValueError):
            threshold = 2
        return {
            'enabled': bool(raw.get('enabled', False)),
            'threshold': threshold,
            'sticky_for_session': bool(raw.get('sticky_for_session', True)),
            'chain': chain,
        }

    def _model_config_by_id(self, model_id: str) -> dict | None:
        # Возвращает встроенную/runtime model card по API id без зависимости от display name.
        target = str(model_id or '').strip()
        if not target:
            return None
        if not api_config.api_providers():
            api_config.initialize_configs()
        provider = api_config.api_providers().get('gemini') or {}
        for config in (provider.get('models') or {}).values():
            if isinstance(config, dict) and str(config.get('id') or '').strip() == target:
                return dict(config)
        for config in (api_config.all_models() or {}).values():
            if isinstance(config, dict) and str(config.get('provider') or '') == 'gemini' and str(config.get('id') or '').strip() == target:
                result = dict(config)
                result.pop('provider', None)
                return result
        return None

    def _failover_state(self) -> dict:
        # Хранит sticky model state на ApiKeyManager: один state на session, общий для всех worker keys.
        owner = getattr(self.worker, 'api_key_manager', None) or getattr(self.worker, 'settings_manager', None) or self.worker
        registry = getattr(owner, '_gemini_model_failover_states', None)
        if not isinstance(registry, dict):
            registry = {}
            try:
                setattr(owner, '_gemini_model_failover_states', registry)
            except (AttributeError, TypeError):
                pass
        session_id = str(getattr(self.worker, 'session_id', None) or 'default')
        current = str(getattr(self.worker, 'model_id', None) or (getattr(self.worker, 'model_config', {}) or {}).get('id') or '').strip()
        state = registry.get(session_id)
        if not isinstance(state, dict):
            state = {
                'base_model_id': current,
                'active_model_id': current,
                'provider_error_streak': 0,
                'switch_count': 0,
                'last_failure': None,
            }
            registry[session_id] = state
        return state

    def _apply_runtime_model(self, model_id: str) -> bool:
        # Переключает worker на model card целиком, чтобы следующий RPD/RPM scheduler использовал правильный model bucket.
        model_id = str(model_id or '').strip()
        config = self._model_config_by_id(model_id)
        if not config:
            return False
        self.worker.model_config = dict(config)
        self.worker.model_id = model_id
        if 'rpm' in config:
            self.worker.rpm_value = int(config.get('rpm') or 0)
            self.worker.rpm_limit = int(config.get('rpm') or 0)
        if 'rpd' in config:
            self.worker.rpd_limit = int(config.get('rpd') or 0)
        if 'max_concurrent_requests' in config:
            self.worker.max_concurrent_requests = int(config.get('max_concurrent_requests') or 1)
            self.worker.brigade_size = max(1, self.worker.max_concurrent_requests)
        self.default_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        return True

    def prepare_request_model(self, request_role=None):
        # Синхронизирует каждый worker с session-wide active fallback ДО request admission.
        policy = self._model_failover_policy()
        if not policy.get('enabled'):
            return None
        with self._MODEL_FAILOVER_LOCK:
            state = self._failover_state()
            active = str(state.get('active_model_id') or '').strip()
        if active and active != str(getattr(self.worker, 'model_id', '') or ''):
            self._apply_runtime_model(active)
        return active or None

    def note_provider_success(self):
        # Только полный успешный provider call сбрасывает consecutive provider-outage streak текущей модели.
        policy = self._model_failover_policy()
        if not policy.get('enabled'):
            return
        with self._MODEL_FAILOVER_LOCK:
            state = self._failover_state()
            current = str(getattr(self.worker, 'model_id', '') or '')
            if current and current == str(state.get('active_model_id') or ''):
                state['provider_error_streak'] = 0

    def note_provider_transient(self, error: Exception) -> dict:
        # После двух последовательных provider 5xx/in-stream UNAVAILABLE делает sticky failover 3.8→3.7→3.6.
        policy = self._model_failover_policy()
        failure_model = str(getattr(error, 'model_id', None) or getattr(self.worker, 'model_id', '') or '').strip()
        result = {
            'enabled': bool(policy.get('enabled')),
            'switched': False,
            'failure_model_id': failure_model,
            'active_model_id': str(getattr(self.worker, 'model_id', '') or ''),
            'streak': 0,
            'threshold': int(policy.get('threshold') or 2),
            'next_model_id': None,
            'stale_failure': False,
        }
        if not policy.get('enabled') or not isinstance(error, ProviderUnavailableError):
            return result
        chain = policy.get('chain') or ()
        if failure_model not in chain:
            return result
        switch_to = None
        with self._MODEL_FAILOVER_LOCK:
            state = self._failover_state()
            active = str(state.get('active_model_id') or failure_model)
            result['active_model_id'] = active
            if failure_model != active:
                # Late response from an older in-flight model must not poison the new fallback streak.
                result['stale_failure'] = True
                return result
            state['provider_error_streak'] = int(state.get('provider_error_streak', 0) or 0) + 1
            state['last_failure'] = {
                'model_id': failure_model,
                'http_status': getattr(error, 'http_status', None),
                'provider_status': getattr(error, 'provider_status', None),
                'provider_reason': getattr(error, 'provider_reason', None),
                'failure_stage': getattr(error, 'failure_stage', None),
                'message': str(error),
            }
            result['streak'] = state['provider_error_streak']
            index = chain.index(failure_model)
            next_model = chain[index + 1] if index + 1 < len(chain) else None
            result['next_model_id'] = next_model
            if state['provider_error_streak'] >= int(policy.get('threshold') or 2) and next_model and self._model_config_by_id(next_model):
                state['active_model_id'] = next_model
                state['provider_error_streak'] = 0
                state['switch_count'] = int(state.get('switch_count', 0) or 0) + 1
                switch_to = next_model
        if not switch_to:
            return result
        result['switched'] = self._apply_runtime_model(switch_to)
        result['active_model_id'] = switch_to if result['switched'] else failure_model
        return result
    @staticmethod
    def _decode_json_string_prefix(fragment: str) -> str:
        # Декодирует максимально полный JSON-string prefix без требования закрывающей кавычки.
        result = []
        index = 0
        escapes = {'"': '"', '\\': '\\', '/': '/', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t'}
        while index < len(fragment):
            char = fragment[index]
            if char == '"':
                break
            if char != '\\':
                result.append(char)
                index += 1
                continue
            index += 1
            if index >= len(fragment):
                break
            escaped = fragment[index]
            if escaped == 'u':
                digits = fragment[index + 1:index + 5]
                if len(digits) < 4 or not re.fullmatch(r'[0-9a-fA-F]{4}', digits):
                    break
                result.append(chr(int(digits, 16)))
                index += 5
                continue
            result.append(escapes.get(escaped, escaped))
            index += 1
        return ''.join(result)
    @classmethod
    def _extract_partial_answer_from_json_prefix(cls, response_text: str) -> str:
        # Извлекает уже полученные answer text fields из физически оборванного Gemini JSON body.
        text = str(response_text or '')
        parts = []
        for match in re.finditer(r'"text"\s*:\s*"', text):
            start = match.end()
            decoded = cls._decode_json_string_prefix(text[start:])
            if not decoded:
                continue
            local_tail = text[start:start + max(300, len(decoded) + 120)]
            if re.search(r'"thought"\s*:\s*true', local_tail, flags=re.IGNORECASE):
                continue
            parts.append(decoded)
        return ''.join(parts)
    async def _read_nonstream_response(self, response, log_prefix: str) -> tuple[bytes, Exception | None]:
        # Читает non-stream body по chunks, сохраняя уже полученный prefix при ClientPayloadError/обрыве transport.
        chunks = []
        transport_error = None
        try:
            async for chunk in response.content.iter_any():
                if chunk:
                    chunks.append(bytes(chunk))
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            transport_error = exc
            self._post_task_stage(log_prefix, 'FULL_RESPONSE_TRUNCATED', f'bytes={sum(len(item) for item in chunks)} error={type(exc).__name__}')
        return b''.join(chunks), transport_error
    def _get_stream_idle_timeout(self) -> float:
        # Возвращает idle-timeout Gemini stream, не превышающий общий provider timeout.
        base_timeout = float(self.worker.provider_config.get("base_timeout", 600))
        raw_timeout = self.worker.provider_config.get("stream_idle_timeout", self.DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS)
        try:
            idle_timeout = float(raw_timeout)
        except (TypeError, ValueError):
            idle_timeout = self.DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
        if idle_timeout <= 0:
            idle_timeout = self.DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
        return min(idle_timeout, base_timeout)
    async def _iter_stream_chunks_with_idle_timeout(self, response, idle_timeout: float):
        # aiohttp sock_read не всегда прерывает уже открытый streaming body вовремя; watchdog ограничивает паузу между реальными body chunks.
        iterator = response.content.iter_any().__aiter__()
        while True:
            try:
                chunk = await asyncio.wait_for(iterator.__anext__(), timeout=idle_timeout)
            except StopAsyncIteration:
                return
            if chunk:
                yield chunk
    def _post_task_stage(self, log_prefix: str, stage: str, detail: str = "") -> None:
        # Публикует компактный progress-stage одного Gemini API-вызова без спама по каждому токену.
        suffix = f" ({detail})" if detail else ""
        self.worker._post_event('log_message', {'message': f"[TASK-STAGE] {log_prefix}: {stage}{suffix}"})
    def _new_transport_trace_state(self, log_prefix: str, url: str) -> dict:
        # Stores the latest concrete request-path milestone so a timeout can report where progress stopped.
        state = {
            'last_stage': 'INIT',
            'last_progress_at': time.monotonic(),
            'emitted_stages': set(),
            'is_https': str(url).lower().startswith('https://'),
        }
        def callback(stage: str, detail: str = '') -> None:
            self._record_transport_stage(state, log_prefix, stage, detail)
        state['stage_callback'] = callback
        return state
    def _record_transport_stage(self, state: dict, log_prefix: str, stage: str, detail: str = '') -> None:
        # De-duplicates trace callbacks that can fire once per body chunk while retaining the latest stage for failures.
        stage = str(stage or 'UNKNOWN')
        state['last_stage'] = stage
        state['last_progress_at'] = time.monotonic()
        emitted = state.setdefault('emitted_stages', set())
        if stage in emitted:
            return
        emitted.add(stage)
        self._post_task_stage(log_prefix, stage, detail)
    @staticmethod
    def _transport_failure_stage(error: Exception, state: dict) -> str:
        # Maps concrete aiohttp/OS failures to the narrowest stage supported by the available evidence.
        last_stage = str((state or {}).get('last_stage') or 'UNKNOWN').upper()
        text = f"{type(error).__name__}: {error}".lower()
        if 'dns' in text or 'getaddrinfo' in text or last_stage in {'DNS_STARTED', 'DNS_CACHE_MISS'}:
            return 'DNS_FAILED'
        if 'ssl' in text or 'certificate' in text or 'tls' in text:
            return 'TLS_FAILED'
        if last_stage == 'CONNECT_STARTED' or 'connect' in text or 'connector' in text:
            return 'CONNECT_FAILED'
        if last_stage in {'REQUEST_SENT', 'REQUEST_HEADERS_SENT'}:
            return 'RESPONSE_HEADERS_FAILED'
        return 'TRANSPORT_FAILED'
    @staticmethod
    def _transport_stall_detail(state: dict, idle_timeout: float) -> str:
        last_stage = str((state or {}).get('last_stage') or 'UNKNOWN')
        return f"last_stage={last_stage}, no_progress={idle_timeout:g}s, offline=unconfirmed"
    def _get_stream_log_interval(self) -> float:
        # Возвращает интервал heartbeat-логов Gemini stream с защитой от случайного log flood.
        raw_interval = self.worker.provider_config.get("stream_log_interval", 10.0)
        try:
            interval = float(raw_interval)
        except (TypeError, ValueError):
            interval = 10.0
        return max(1.0, interval)
    def _format_stream_progress(self, stats: dict, *, now: float, delta: dict | None = None) -> str:
        # Формирует один диагностический snapshot Gemini stream без содержимого пользовательского текста.
        elapsed = max(0.0, now - stats['started_at'])
        last_frame_age = None if stats['last_frame_at'] is None else max(0.0, now - stats['last_frame_at'])
        last_text_age = None if stats['last_text_at'] is None else max(0.0, now - stats['last_text_at'])
        last_answer_age = None if stats['last_answer_at'] is None else max(0.0, now - stats['last_answer_at'])
        last_thought_age = None if stats['last_thought_at'] is None else max(0.0, now - stats['last_thought_at'])
        if last_answer_age is not None and last_answer_age <= stats['heartbeat_interval'] * 1.5:
            state = "TEXT_PROGRESS"
        elif last_thought_age is not None and last_thought_age <= stats['heartbeat_interval'] * 1.5:
            state = "THINKING_PROGRESS"
        elif last_frame_age is not None and last_frame_age <= stats['heartbeat_interval'] * 1.5:
            state = "FRAMES_WITHOUT_TEXT"
        else:
            state = "NETWORK_IDLE"
        def age_text(value):
            # Форматирует возраст последнего события либо явное never для еще не наступившего события.
            return "never" if value is None else f"{value:.1f}s"
        detail = (
            f"state={state} elapsed={elapsed:.1f}s frames={stats['frames']} bytes={stats['bytes']} "
            f"json={stats['json_objects']} candidates={stats['candidates']} parts={stats['parts']} "
            f"text_parts={stats['text_parts']} chars={stats['collected_chars']} answer_chars={stats['answer_chars']} "
            f"thought_chars={stats['thought_chars']} TSEG={stats['tseg_count']} buffer={stats['buffer_chars']} "
            f"finish={stats['finish_reason'] or '-'} last_frame={age_text(last_frame_age)} "
            f"last_text={age_text(last_text_age)} last_answer={age_text(last_answer_age)} last_thought={age_text(last_thought_age)}"
        )
        if delta is not None:
            detail += (
                f" delta_frames=+{stats['frames'] - delta['frames']} delta_bytes=+{stats['bytes'] - delta['bytes']} "
                f"delta_chars=+{stats['collected_chars'] - delta['collected_chars']} "
                f"delta_answer=+{stats['answer_chars'] - delta['answer_chars']} "
                f"delta_thought=+{stats['thought_chars'] - delta['thought_chars']}"
            )
        usage = stats.get('usage') or {}
        if usage:
            prompt_tokens = usage.get('promptTokenCount', '-')
            output_tokens = usage.get('candidatesTokenCount', '-')
            thought_tokens = usage.get('thoughtsTokenCount', '-')
            total_tokens = usage.get('totalTokenCount', '-')
            detail += f" tokens(prompt={prompt_tokens}, output={output_tokens}, thought={thought_tokens}, total={total_tokens})"
        return detail
    async def _stream_progress_heartbeat(self, log_prefix: str, stats: dict, stop_event: asyncio.Event) -> None:
        # Логирует состояние Gemini stream независимо от того, отдает ли response.content новые chunks.
        previous = {
            'frames': 0,
            'bytes': 0,
            'collected_chars': 0,
            'answer_chars': 0,
            'thought_chars': 0,
        }
        interval = stats['heartbeat_interval']
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                now = time.monotonic()
                self.worker._post_event('log_message', {
                    'message': f"[GEMINI-STREAM] {log_prefix}: {self._format_stream_progress(stats, now=now, delta=previous)}"
                })
                previous = {
                    'frames': stats['frames'],
                    'bytes': stats['bytes'],
                    'collected_chars': stats['collected_chars'],
                    'answer_chars': stats['answer_chars'],
                    'thought_chars': stats['thought_chars'],
                }
    def setup_client(self, client_override=None, proxy_settings=None):
        super().setup_client(client_override, proxy_settings)
        if not client_override or not hasattr(client_override, 'api_key'):
            return False
        self.worker.api_key = str(client_override.api_key or "").strip()
        self.worker.model_id = self.worker.model_config["id"]
        # Не кладём секрет в URL: актуальный Gemini REST использует x-goog-api-key.
        self.default_url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.worker.model_id}:generateContent"
        self._proactive_session_init()
        return True
    async def call_api(self, prompt, log_prefix, allow_incomplete=False, use_stream=True, debug=False, max_output_tokens=None, temperature_override=None):
        # Выполняет Gemini request с request-role temperature override и сохраняет raw provider payload для диагностики.
        diagnostics = getattr(self.worker, 'run_diagnostics', None)
        session = await self._get_or_create_session_internal()
        url = self.default_url.replace(":generateContent", ":streamGenerateContent") if use_stream else self.default_url
        # debug=True
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.worker.api_key}
        contents = [{"parts": [{"text": prompt}]}]
        safety_settings = [{"category": c, "threshold": "BLOCK_NONE"} for c in ["HARM_CATEGORY_HATE_SPEECH", "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT", "HARM_CATEGORY_HARASSMENT"]]
        # Gemini 3.x deprecated the old sampling knobs (temperature/topP/topK).
        # Keep the exact request-role override expression for older models, but do not send it
        # when the selected model uses the modern Gemini 3 request contract.
        requested_temperature = self.worker.temperature if temperature_override is None else temperature_override
        model_id = str(self.worker.model_config.get("id") or getattr(self.worker, "model_id", "") or "").strip()
        omit_sampling_parameters = bool(self.worker.model_config.get("omit_sampling_parameters")) or model_id.startswith("gemini-3")
        generation_config_params = {}
        if not omit_sampling_parameters:
            generation_config_params["temperature"] = requested_temperature
        if max_output_tokens is not None:
            generation_config_params["maxOutputTokens"] = max_output_tokens
        elif allow_incomplete and not use_stream:
            max_tokens_from_config = self.worker.model_config.get("max_output_tokens", 8192)
            generation_config_params["maxOutputTokens"] = int(max_tokens_from_config * 0.98)
        if debug:
            print("\nSession Url:\n" + url + "\n\n")
        # Thinking Logic v2.3 (Strict Support Guard)
        # Получаем конфиг минимума. 
        # Если он строго равен False (bool), значит модель НЕ поддерживает Thinking.
        # В этом случае мы НИЧЕГО не добавляем в параметры, чтобы избежать 400 Bad Request.
        min_budget_cfg = self.worker.model_config.get("min_thinking_budget")
        if min_budget_cfg is not False:
            user_enabled = getattr(self.worker, 'thinking_enabled', False)
            user_level = getattr(self.worker, 'thinking_level', None)
            user_budget = getattr(self.worker, 'thinking_budget', 0)
            # Определяем режим: УРОВНИ (строка) или БЮДЖЕТ (число)
            # Если минимум задан строкой (напр. "minimal") - это уровневая модель.
            is_level_mode = isinstance(min_budget_cfg, str)
            # --- ЛОГИКА УРОВНЕЙ ---
            if is_level_mode:
                final_level = None
                # 1. Приоритет: выбор пользователя
                if user_enabled and user_level:
                    final_level = user_level
                # 2. Фолбэк: жесткий минимум из конфига (даже если юзер выключил)
                elif isinstance(min_budget_cfg, str):
                    final_level = min_budget_cfg 
                if final_level:
                    generation_config_params["thinkingConfig"] = {
                        "thinkingLevel": str(final_level).strip().lower()
                    }
            # --- ВЕТКА Б: БЮДЖЕТ (BUDGET) ---
            else:
                final_budget = None
                # Приводим минимум к числу. None -> 0.
                min_val = min_budget_cfg if isinstance(min_budget_cfg, (int, float)) else 0
                # Строгий минимум - это число > 0. 
                # (-1 не является строгим минимумом, это "рекомендованный дефолт")
                has_strict_min = (min_val > 0)
                if user_enabled:
                    # Пользователь включил:
                    if user_budget == -1:
                        final_budget = -1
                    else:
                        # Если min_val положительный, не даем опуститься ниже.
                        # Если min_val = -1 или 0, просто берем user_budget.
                        final_budget = max(user_budget, min_val) if has_strict_min else user_budget
                else:
                    # Пользователь выключил:
                    if has_strict_min:
                        # Не можем выключить, модель требует минимум (напр. 1024).
                        final_budget = min_val
                    else:
                        # Модель позволяет выключение.
                        # ВАЖНО: Мы обязаны отправить 0, иначе API использует дефолт (часто -1).
                        final_budget = 0
                # Отправляем значение (даже если это 0), так как 0 != None
                if final_budget is not None:
                    generation_config_params["thinkingConfig"] = {"thinkingBudget": final_budget}
        payload = {"contents": contents, "generationConfig": generation_config_params, "safetySettings": safety_settings}
        api_timeout = float(self.worker.provider_config.get("base_timeout", 600))
        stream_idle_timeout = self._get_stream_idle_timeout()
        stream_log_interval = self._get_stream_log_interval()
        request_timeout = aiohttp.ClientTimeout(total=api_timeout, sock_read=stream_idle_timeout)
        if self.worker.prompt_builder.system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": self.worker.prompt_builder.system_instruction}]}
        if diagnostics:
            diagnostics.record_provider_request(payload)
        if debug:
            # --- ЧАСТЬ 1: ДАМП ЗАПРОСА ---
            debug_payload_str = json.dumps(payload, indent=2, ensure_ascii=True)
            print(f"--- GEMINI DEBUG REQUEST PAYLOAD ---\n{debug_payload_str}\n----------------------------------")
        transport_trace = self._new_transport_trace_state(log_prefix, url)
        self._record_transport_stage(
            transport_trace,
            log_prefix,
            "API_STARTED",
            f"idle-timeout {stream_idle_timeout:g}с, heartbeat {stream_log_interval:g}с",
        )
        try:
            async with session.post(
                url,
                headers=headers,
                json=payload,
                timeout=request_timeout,
                trace_request_ctx=transport_trace,
            ) as response:
                self._record_transport_stage(transport_trace, log_prefix, "RESPONSE_HEADERS", f"HTTP {response.status}")
                if diagnostics:
                    diagnostics.record_http_status(response.status)
                if response.status == 200:
                    mark_auth = getattr(getattr(self.worker, "settings_manager", None), "mark_key_auth_status", None)
                    if callable(mark_auth):
                        try:
                            mark_auth(self.worker.api_key, "verified", reason="provider_accepted", http_status=200)
                        except Exception:
                            pass
                if response.status != 200:
                    # В случае ошибки мы тоже хотим видеть сырой ответ
                    if debug:
                        raw_error_text = await response.text()
                        print(f"--- GEMINI DEBUG ERROR RESPONSE ---\n{raw_error_text}\n-----------------------------------")
                    await self._handle_error_response(response, None)
                # --- ВЕТКА 1: ПРОФЕССИОНАЛЬНЫЙ СТРИМИНГ ---
                if use_stream:
                    collected_text = ""
                    final_finish_reason = None
                    buffer = ""
                    decoder = json.JSONDecoder()
                    utf8_decoder = codecs.getincrementaldecoder('utf-8')()
                    if debug:
                        debug_stream_chunks = [] # Буфер для сырого дампа
                    diagnostic_stream_chunks = [] if diagnostics else None
                    first_response_seen = False
                    first_text_seen = False
                    first_answer_seen = False
                    first_thought_seen = False
                    tseg_tail = ""
                    heartbeat_interval = stream_log_interval
                    stream_stats = {
                        'started_at': time.monotonic(),
                        'heartbeat_interval': heartbeat_interval,
                        'last_frame_at': None,
                        'last_text_at': None,
                        'last_answer_at': None,
                        'last_thought_at': None,
                        'frames': 0,
                        'bytes': 0,
                        'json_objects': 0,
                        'candidates': 0,
                        'parts': 0,
                        'text_parts': 0,
                        'answer_chars': 0,
                        'thought_chars': 0,
                        'collected_chars': 0,
                        'tseg_count': 0,
                        'buffer_chars': 0,
                        'finish_reason': None,
                        'usage': {},
                    }
                    heartbeat_stop = asyncio.Event()
                    heartbeat_task = asyncio.create_task(self._stream_progress_heartbeat(log_prefix, stream_stats, heartbeat_stop))
                    try:
                        try:
                            async for chunk_bytes in self._iter_stream_chunks_with_idle_timeout(response, stream_idle_timeout):
                                now = time.monotonic()
                                stream_stats['frames'] += 1
                                stream_stats['bytes'] += len(chunk_bytes)
                                stream_stats['last_frame_at'] = now
                                if not first_response_seen:
                                    first_response_seen = True
                                    self._record_transport_stage(transport_trace, log_prefix, "FIRST_RESPONSE", f"frame_bytes={len(chunk_bytes)}")
                                chunk_str = utf8_decoder.decode(chunk_bytes, final=False)
                                if debug:
                                    debug_stream_chunks.append(chunk_str) # Собираем сырой дамп
                                if diagnostic_stream_chunks is not None:
                                    diagnostic_stream_chunks.append(chunk_str)
                                buffer += chunk_str
                                stream_stats['buffer_chars'] = len(buffer)
                                if buffer.strip().startswith('['): buffer = buffer.strip()[1:]
                                while buffer:
                                    buffer = buffer.lstrip()
                                    if buffer.startswith(','): buffer = buffer[1:].lstrip()
                                    if buffer.startswith(']'): buffer = ""; break
                                    try:
                                        chunk_data, end_index = decoder.raw_decode(buffer)
                                        buffer = buffer[end_index:]
                                        stream_stats['buffer_chars'] = len(buffer)
                                        stream_stats['json_objects'] += 1
                                        usage = chunk_data.get('usageMetadata')
                                        if isinstance(usage, dict):
                                            stream_stats['usage'] = usage
                                        # --- 1. ПРОВЕРКА НА ОШИБКУ ВНУТРИ СТРИМА (FIX) ---
                                        if 'error' in chunk_data:
                                            error_details = chunk_data['error'] or {}
                                            error_msg = error_details.get('message', 'Unknown Stream Error')
                                            error_status = str(error_details.get('status', 'API_ERROR')).upper()
                                            error_code = error_details.get('code')
                                            if error_code == 503 and (error_status == 'UNAVAILABLE' or 'high demand' in error_msg.lower()):
                                                raise ProviderUnavailableError(
                                                    f"Gemini временно недоступен (503): {error_msg}",
                                                    delay_seconds=20,
                                                    http_status=503,
                                                    provider_status=error_status,
                                                    provider_reason=(self._provider_error_reasons(error_details) or (None,))[0],
                                                    failure_stage="STREAM_ERROR",
                                                    model_id=self.worker.model_id,
                                                )
                                            # Мы прерываемся, но СОХРАНЯЕМ накопленный текст (collected_text)
                                            raise PartialGenerationError(
                                                f"Gemini Stream Error: {error_msg}",
                                                partial_text=collected_text,
                                                reason=error_status
                                            )
                                        # --- 2. Стандартная обработка ---
                                        if chunk_data.get('promptFeedback', {}).get('blockReason'):
                                            raise ContentFilterError(f"Блокировка на уровне промпта: {chunk_data['promptFeedback']['blockReason']}")
                                        if 'candidates' in chunk_data and chunk_data['candidates']:
                                            stream_stats['candidates'] += len(chunk_data['candidates'])
                                            candidate = chunk_data['candidates'][0]
                                            parts = candidate.get('content', {}).get('parts', [])
                                            stream_stats['parts'] += len(parts)
                                            for part in parts:
                                                text_part = part.get('text', '')
                                                if not text_part:
                                                    continue
                                                part_now = time.monotonic()
                                                stream_stats['text_parts'] += 1
                                                stream_stats['last_text_at'] = part_now
                                                is_thought = part.get('thought') is True
                                                if is_thought:
                                                    stream_stats['thought_chars'] += len(text_part)
                                                    stream_stats['last_thought_at'] = part_now
                                                    if not first_thought_seen:
                                                        first_thought_seen = True
                                                        self._post_task_stage(log_prefix, "FIRST_THOUGHT", f"+{len(text_part)} символов")
                                                else:
                                                    collected_text += text_part
                                                    tseg_window = tseg_tail + text_part
                                                    stream_stats['tseg_count'] += tseg_window.count('TSEG_')
                                                    tseg_tail = tseg_window[-4:]
                                                    stream_stats['collected_chars'] = len(collected_text)
                                                    stream_stats['answer_chars'] += len(text_part)
                                                    stream_stats['last_answer_at'] = part_now
                                                    if not first_answer_seen:
                                                        first_answer_seen = True
                                                        self._post_task_stage(log_prefix, "FIRST_ANSWER_TEXT", f"+{len(text_part)} символов")
                                                if not first_text_seen:
                                                    first_text_seen = True
                                                    self._post_task_stage(log_prefix, "FIRST_TEXT", f"+{len(text_part)} символов")
                                            if candidate.get('finishReason'):
                                                final_finish_reason = candidate.get('finishReason')
                                                stream_stats['finish_reason'] = final_finish_reason
                                    except json.JSONDecodeError:
                                        stream_stats['buffer_chars'] = len(buffer)
                                        break
                            try:
                                utf8_decoder.decode(b'', final=True)
                            except UnicodeDecodeError as decode_error:
                                snapshot = self._format_stream_progress(stream_stats, now=time.monotonic())
                                self._post_task_stage(log_prefix, "STREAM_TRUNCATED_UTF8", snapshot)
                                if collected_text:
                                    raise PartialGenerationError(
                                        f"Gemini stream оборвался внутри UTF-8 символа: {decode_error}",
                                        partial_text=collected_text,
                                        reason="STREAM_TRUNCATED",
                                        delay_seconds=10,
                                    ) from decode_error
                                raise NetworkError("Gemini stream оборвался внутри UTF-8 символа.", delay_seconds=10) from decode_error
                        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as stream_e:
                            snapshot = self._format_stream_progress(stream_stats, now=time.monotonic())
                            is_stall = isinstance(stream_e, (asyncio.TimeoutError, aiohttp.ServerTimeoutError))
                            stall_detail = self._transport_stall_detail(transport_trace, stream_idle_timeout)
                            if collected_text:
                                self._post_task_stage(log_prefix, "STREAM_STALLED", f"{stall_detail}; {snapshot}")
                                raise PartialGenerationError(
                                    f"Gemini stream stopped making progress: {stream_e}",
                                    partial_text=collected_text,
                                    reason="TRANSPORT_STALLED" if is_stall else "NETWORK_ERROR",
                                    delay_seconds=10,
                                ) from stream_e
                            self._post_task_stage(log_prefix, "STREAM_STALLED", f"{stall_detail}; {snapshot}")
                            if is_stall:
                                raise TransportStalledError(
                                    "Gemini stream stopped making progress before answer text was received.",
                                    delay_seconds=10,
                                    transport_stage=transport_trace.get('last_stage'),
                                ) from stream_e
                            raise
                    finally: # Гарантируем остановку heartbeat и сохранение сырого stream даже при ошибке
                        heartbeat_stop.set()
                        heartbeat_task.cancel()
                        await asyncio.gather(heartbeat_task, return_exceptions=True)
                        if diagnostics:
                            diagnostics.record_provider_response(
                                "".join(diagnostic_stream_chunks or []),
                                usage=stream_stats.get('usage') or {},
                                transport_meta=stream_stats,
                            )
                            if collected_text and final_finish_reason != "STOP":
                                diagnostics.record_text_artifact('response.partial.txt', collected_text)
                        if debug:
                            # --- ЧАСТЬ 2 (STREAM): ДАМП ОТВЕТА ---
                            full_raw_stream = "".join(debug_stream_chunks)
                            print(f"--- GEMINI DEBUG RAW STREAM RESPONSE ---\n{full_raw_stream}\n--------------------------------------")
                    if final_finish_reason == "STOP":
                        self._post_task_stage(log_prefix, "API_FINISHED", self._format_stream_progress(stream_stats, now=time.monotonic()))
                        return collected_text
                    # FIX: Если причина None, но текст есть — ставим дефолтную причину
                    safe_reason = final_finish_reason if final_finish_reason else "UNKNOWN_INTERRUPT"
                    if collected_text:
                        raise PartialGenerationError(f"Генерация прервана (причина: {safe_reason})", collected_text, safe_reason)
                    if safe_reason in ["SAFETY", "PROHIBITED_CONTENT"]:
                        raise ContentFilterError(f"Ответ заблокирован (причина: {safe_reason})")
                    raise ValidationFailedError(f"Генерация без результата (причина: {safe_reason})")
                # --- ВЕТКА 2: ОБЫЧНЫЙ ЗАПРОС ---
                else:
                    # --- ЧАСТЬ 2 (FULL): ДАМП ОТВЕТА + salvage физически оборванного body ---
                    raw_response_bytes, transport_error = await self._read_nonstream_response(response, log_prefix)
                    response_text_for_log = raw_response_bytes.decode('utf-8', 'replace')
                    if debug:
                        print(f"--- GEMINI DEBUG RAW FULL RESPONSE ---\n{response_text_for_log}\n------------------------------------")
                    if transport_error is not None:
                        partial_answer = self._extract_partial_answer_from_json_prefix(response_text_for_log)
                        is_stall = isinstance(transport_error, (asyncio.TimeoutError, aiohttp.ServerTimeoutError))
                        if diagnostics:
                            diagnostics.record_provider_response(
                                response_text_for_log,
                                transport_meta={
                                    'bytes': len(raw_response_bytes),
                                    'stream': False,
                                    'truncated': True,
                                    'transport_error': type(transport_error).__name__,
                                },
                            )
                        if partial_answer:
                            raise PartialGenerationError(
                                f"Non-stream Gemini response stopped before completion ({type(transport_error).__name__}).",
                                partial_text=partial_answer,
                                reason='TRANSPORT_STALLED' if is_stall else 'TRANSPORT_TRUNCATED',
                                delay_seconds=10,
                            ) from transport_error
                        if is_stall:
                            raise TransportStalledError(
                                "Non-stream Gemini response stopped making progress.",
                                delay_seconds=10,
                                transport_stage='RESPONSE_BODY',
                            ) from transport_error
                        raise NetworkError(
                            f"Non-stream Gemini response transport failed ({type(transport_error).__name__}): {transport_error}",
                            delay_seconds=10,
                        ) from transport_error
                    try:
                        response_data = json.loads(raw_response_bytes)
                    except (json.JSONDecodeError, UnicodeDecodeError) as decode_error:
                        partial_answer = self._extract_partial_answer_from_json_prefix(response_text_for_log)
                        content_length = getattr(response, 'content_length', None)
                        length_truncated = isinstance(content_length, int) and content_length > len(raw_response_bytes)
                        looks_truncated = length_truncated or (
                            bool(partial_answer)
                            and response_text_for_log.lstrip().startswith(('{', '['))
                            and not response_text_for_log.rstrip().endswith(('}', ']'))
                        )
                        if looks_truncated and partial_answer:
                            raise PartialGenerationError(
                                f"Non-stream JSON Gemini физически усечён: {decode_error}",
                                partial_text=partial_answer,
                                reason='TRANSPORT_TRUNCATED',
                                delay_seconds=10,
                            ) from decode_error
                        if looks_truncated:
                            raise NetworkError(f"Non-stream JSON Gemini физически усечён: {decode_error}", delay_seconds=10) from decode_error
                        raise ValidationFailedError(f"Gemini вернул невалидный JSON body: {decode_error}") from decode_error
                    if diagnostics:
                        diagnostics.record_provider_response(
                            response_text_for_log,
                            usage=response_data.get('usageMetadata') or {},
                            transport_meta={'bytes': len(raw_response_bytes), 'stream': False},
                        )
                    if response_data.get('promptFeedback', {}).get('blockReason'):
                        raise ContentFilterError(f"Блокировка на уровне промпта: {response_data['promptFeedback']['blockReason']}")
                    if 'candidates' in response_data and response_data['candidates']:
                        candidate = response_data['candidates'][0]
                        finish_reason = candidate.get('finishReason')
                        text_content = ''.join(
                            part.get('text', '')
                            for part in candidate.get('content', {}).get('parts', [])
                            if part.get('thought') is not True
                        )
                        if finish_reason == "STOP":
                            self._post_task_stage(log_prefix, "API_FINISHED", f"{len(text_content)} символов")
                            return text_content
                        if text_content:
                            raise PartialGenerationError(f"Генерация прервана (причина: {finish_reason})", text_content, finish_reason)
                        if finish_reason in ["SAFETY", "PROHIBITED_CONTENT"]:
                           raise ContentFilterError(f"Ответ заблокирован (причина: {finish_reason})")
                        raise ValidationFailedError(f"Генерация без результата (причина: {finish_reason})")
                    return ""
        except (asyncio.TimeoutError, aiohttp.ServerTimeoutError) as e:
            detail = self._transport_stall_detail(transport_trace, stream_idle_timeout)
            self._post_task_stage(log_prefix, "REQUEST_STALLED", detail)
            raise TransportStalledError(
                f"Gemini request made no progress for more than {stream_idle_timeout:g}s; local OFFLINE state is not proven.",
                delay_seconds=10,
                transport_stage=transport_trace.get('last_stage'),
            ) from e
        except (aiohttp.ClientError, OSError) as e:
            failure_stage = self._transport_failure_stage(e, transport_trace)
            self._post_task_stage(log_prefix, failure_stage, f"{type(e).__name__}: {e}")
            error_msg = f"Transport/SSL failure ({type(e).__name__}): {e}"
            raise NetworkError(error_msg, delay_seconds=30) from e
        except (RateLimitExceededError, ContentFilterError, NetworkError, 
                PartialGenerationError, ModelNotFoundError, LocationBlockedError, 
                ValidationFailedError, ProviderRequestError, TemporaryRateLimitError, ApiKeyAuthenticationError) as e:
            raise e
        except Exception as e:
            traceback.print_exc()
            raise Exception(f"Критическая ошибка при работе с Gemini REST API: {e}")
    @staticmethod
    def _provider_error_reasons(value) -> tuple[str, ...]:
        # Извлекает machine-readable reason из google.rpc.ErrorInfo и похожих вложенных структур.
        reasons = []

        def visit(node):
            if isinstance(node, dict):
                reason = node.get("reason")
                if reason:
                    normalized = str(reason).strip().upper()
                    if normalized and normalized not in reasons:
                        reasons.append(normalized)
                for child in node.values():
                    visit(child)
            elif isinstance(node, list):
                for child in node:
                    visit(child)

        visit(value)
        return tuple(reasons)

    @staticmethod
    def _is_explicit_api_key_error(error_message: str, provider_reasons: tuple[str, ...]) -> bool:
        # Не считаем любой 400 с упоминанием `api key` ошибкой ключа: нужен явный provider reason/текст.
        if "API_KEY_INVALID" in provider_reasons:
            return True
        text = str(error_message or "").strip().lower()
        explicit_phrases = (
            "api key not valid",
            "api key is invalid",
            "invalid api key",
            "api key not found",
            "api key expired",
            "please pass a valid api key",
        )
        return any(phrase in text for phrase in explicit_phrases)

    async def _handle_error_response(self, response, response_json_arg):
        # Получает error body, архивирует его и классифицирует provider failure.
        error_dict = {}
        error_text_raw = ""
        try:
            error_text_raw = await response.text()
            diagnostics = getattr(self.worker, 'run_diagnostics', None)
            if diagnostics:
                diagnostics.record_provider_response(error_text_raw, transport_meta={'http_status': response.status, 'stream': False})
            error_dict = json.loads(error_text_raw)
        except Exception:
            error_dict = {'error': {'message': f"Status {response.status}: {error_text_raw[:500]}"}}
        if isinstance(error_dict, list) and error_dict:
            error_dict = error_dict[0]
        if not isinstance(error_dict, dict):
            error_dict = {'error': {'message': f"Unknown error format: {str(error_dict)}"}}
        error_details = error_dict.get('error', {})
        if not isinstance(error_details, dict):
            error_details = {'message': str(error_details)}
        error_message = str(error_details.get('message') or str(error_dict))
        error_str = error_message.lower()
        provider_status = str(error_details.get('status') or '').strip().upper() or None
        provider_reasons = self._provider_error_reasons(error_details)
        provider_reason = provider_reasons[0] if provider_reasons else None

        # 400 означает INVALID_ARGUMENT: отличаем ключ от malformed/model request.
        if response.status == 400:
            if "user location" in error_str:
                raise LocationBlockedError("Геоблокировка Gemini (User location is not supported).")
            if self._is_explicit_api_key_error(error_message, provider_reasons):
                raise ApiKeyAuthenticationError(
                    f"Gemini отклонил API key …{self.worker.api_key[-4:]}: {error_message}",
                    http_status=400, provider_status=provider_status, provider_reason=provider_reason,
                )
            if ("model" in error_str and any(marker in error_str for marker in ("not found", "not supported", "unsupported"))) or provider_reason == "MODEL_NOT_FOUND":
                raise ModelNotFoundError(f"Модель не найдена или не поддерживается: {error_message}")
            status_text = provider_status or "INVALID_ARGUMENT"
            reason_text = f", reason={provider_reason}" if provider_reason else ""
            raise ProviderRequestError(
                f"Gemini отклонил запрос для модели {self.worker.model_id} "
                f"(HTTP 400, {status_text}{reason_text}): {error_message}",
                http_status=400,
                provider_status=provider_status,
                provider_reason=provider_reason,
            )
        # 401/403: distinguish concrete credential rejection from model/project request denial.
        if response.status in [401, 403]:
            if "user location" in error_str:
                raise LocationBlockedError("Геоблокировка Gemini.")
            if "model" in error_str and any(marker in error_str for marker in ("not found", "not supported", "unavailable")):
                raise ModelNotFoundError(f"Модель недоступна: {error_message}")
            auth_markers = (
                "api key", "credential", "authentication", "unauthenticated",
                "access_token_type_unsupported", "access token type unsupported",
            )
            if response.status == 401 or provider_status == "UNAUTHENTICATED" or any(marker in error_str for marker in auth_markers):
                raise ApiKeyAuthenticationError(
                    f"Gemini не принял API key …{self.worker.api_key[-4:]} (HTTP {response.status}): {error_message}",
                    http_status=response.status, provider_status=provider_status, provider_reason=provider_reason,
                )
            raise ProviderRequestError(
                f"Gemini запретил запрос (HTTP {response.status}, {provider_status or 'PERMISSION_DENIED'}): {error_message}",
                http_status=response.status, provider_status=provider_status, provider_reason=provider_reason,
            )
        if response.status == 404:
            if "model" in error_str:
                raise ModelNotFoundError(f"Модель недоступна: {error_message}")
        if response.status == 429:
            if "perday" in error_str:
                raise RateLimitExceededError(f"Суточный лимит для ключа …{self.worker.api_key[-4:]} исчерпан: {error_message}")
            retry_delay_seconds = self._extract_retry_delay(error_details, error_message)
            if retry_delay_seconds is not None:
                final_delay = retry_delay_seconds + 2
                raise TemporaryRateLimitError(
                    f"API запросил паузу на {final_delay}с. ({error_message[:100]})",
                    delay_seconds=final_delay,
                )
            raise TemporaryRateLimitError("Временный лимит запросов (429).", delay_seconds=60)
        if response.status >= 500:
            delay = 20 if response.status == 503 else 25
            raise ProviderUnavailableError(
                f"Gemini временно недоступен (HTTP {response.status}): {error_message}",
                delay_seconds=delay,
                http_status=response.status,
                provider_status=provider_status,
                provider_reason=provider_reason,
                failure_stage="RESPONSE_HEADERS",
                model_id=self.worker.model_id,
            )
        raise Exception(f"Неизвестная ошибка Gemini ({response.status}): {error_message}")
    def _extract_retry_delay(self, error_details: dict, error_message: str) -> int | None:
        """
        Универсальный поисковик времени задержки.
        Ищет retryDelay в JSON (рекурсивно) или в тексте сообщения.
        """
        # --- 1. ЯВНАЯ ПРОВЕРКА (Самый частый путь Google) ---
        try:
            details_list = error_details.get('details', [])
            if details_list and isinstance(details_list, list) and isinstance(details_list[0], dict):
                 metadata = details_list[0].get('metadata', {})
                 if metadata:
                     delay_str = metadata.get('retryInfo', {}).get('retryDelay', {}).get('seconds')
                     if delay_str is not None:
                         return int(delay_str)
        except (ValueError, TypeError, IndexError, AttributeError):
            pass
        # --- 2. ГЛУБОКИЙ РЕКУРСИВНЫЙ ПОИСК ---
        def _parse_delay_value(value) -> int | None:
            try:
                if isinstance(value, (int, float)): return int(value)
                if isinstance(value, str):
                    value_lower = value.lower()
                    if value_lower.endswith('s'): return int(float(value_lower[:-1]))
                    return int(float(value))
            except (ValueError, TypeError): return None
            return None
        def _find_delay_recursively(data) -> int | None:
            if isinstance(data, dict):
                for key, value in data.items():
                    key_lower = key.lower()
                    if 'retry' in key_lower and 'delay' in key_lower:
                        delay = _parse_delay_value(value)
                        if delay is not None: return delay
                        # Google иногда кладет структуру {'seconds': '60'}
                        if isinstance(value, dict):
                             delay_from_seconds = _parse_delay_value(value.get('seconds'))
                             if delay_from_seconds is not None: return delay_from_seconds
                    found_in_value = _find_delay_recursively(value)
                    if found_in_value is not None: return found_in_value
            elif isinstance(data, list):
                for item in data:
                    found_in_item = _find_delay_recursively(item)
                    if found_in_item is not None: return found_in_item
            return None
        delay_from_structure = _find_delay_recursively(error_details)
        if delay_from_structure is not None:
            return delay_from_structure
        # --- 3. ПОИСК В ТЕКСТЕ (Regex) ---
        match = re.search(r"retry in ([\d.]+)s", error_message)
        if match:
            try:
                return int(float(match.group(1)))
            except (ValueError, IndexError):
                pass
        return None