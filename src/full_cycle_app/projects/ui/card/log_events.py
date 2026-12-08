from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True, slots=True)
class ProjectLogEventSpec:
    """Human-facing projection of one raw project diagnostic line."""

    category: str
    severity: str
    title: str
    summary: str
    detail: str
    aggregate_key: str | None = None
    close_aggregate_key: str | None = None


_CHAPTER_RE = re.compile(r"chapter_\d+\.xhtml", re.IGNORECASE)
_HTTP_RE = re.compile(r"HTTP\s+(\d{3})", re.IGNORECASE)
_ELAPSED_RE = re.compile(r"elapsed=(\d+(?:\.\d+)?)s", re.IGNORECASE)
_TOTAL_TOKENS_RE = re.compile(r"tokens\([^)]*?total=(\d+)", re.IGNORECASE)
_CHARS_RE = re.compile(r"\bchars=(\d+)", re.IGNORECASE)
_RETRY_RE = re.compile(r"(?:повтор|пауза)(?:\s+через|\s+до)?\s+(\d+(?:\.\d+)?)\s*с", re.IGNORECASE)
_STALL_STAGE_RE = re.compile(r"last_stage=([A-Z_]+)", re.IGNORECASE)
_STALL_SECONDS_RE = re.compile(r"no_progress=(\d+(?:\.\d+)?)s", re.IGNORECASE)
_SESSION_RE = re.compile(r"Начало новой сессии:\s*([\w-]+)", re.IGNORECASE)
_AVAILABLE_RE = re.compile(r"Доступно\s+(\d+)\s+requests", re.IGNORECASE)
_RESERVE_RE = re.compile(r"recovery reserve=(\d+)", re.IGNORECASE)
_RECOMMENDED_RE = re.compile(r"recommended=(\d+)", re.IGNORECASE)


_TECHNICAL_STAGE_MARKERS = (
    ": API_STARTED",
    ": CONNECT_STARTED",
    ": DNS_STARTED",
    ": DNS_OK",
    ": DNS_CACHE_HIT",
    ": CONNECTED",
    ": TLS_OK",
    ": REQUEST_SENT",
    ": FIRST_RESPONSE",
    ": FIRST_ANSWER_TEXT",
    ": FIRST_TEXT",
)


def _chapter_name(text: str) -> str:
    match = _CHAPTER_RE.search(text)
    return match.group(0) if match else ""


def _retry_summary(text: str) -> str:
    match = _RETRY_RE.search(text)
    if not match:
        return "Ключ не штрафуется; задача будет повторена"
    seconds = float(match.group(1))
    rendered = f"{seconds:.0f}" if seconds.is_integer() else f"{seconds:.1f}"
    return f"Повтор через {rendered} с · ключ не штрафуется"


def _finished_summary(text: str) -> str:
    pieces: list[str] = []
    elapsed = _ELAPSED_RE.search(text)
    if elapsed:
        pieces.append(f"{float(elapsed.group(1)):.1f} с")
    total = _TOTAL_TOKENS_RE.search(text)
    if total:
        pieces.append(f"{int(total.group(1)):,}".replace(",", " ") + " токенов")
    chars = _CHARS_RE.search(text)
    if chars:
        pieces.append(f"{int(chars.group(1)):,}".replace(",", " ") + " символов")
    return " · ".join(pieces) or "Ответ получен полностью"


def _generic_category(text: str) -> str:
    upper = text.upper()
    if "ALICE" in upper:
        return "Alice"
    if "RULATE" in upper:
        return "Rulate"
    if any(token in upper for token in ("SOURCE", "PARSER", "TOC", "CRAWL")):
        return "Источник"
    if any(token in upper for token in ("QC", "QUALITY", "DEBT", "GLOSSARY", "DISCOVERY")):
        return "Качество"
    if any(token in upper for token in ("GEMINI", "PROVIDER", "RPD", "HTTP 429", "HTTP 503")):
        return "Gemini"
    if any(token in upper for token in ("DNS_", "TLS_", "CONNECT_", "NETWORK", "OFFLINE", "TRANSPORT")):
        return "Сеть"
    if "[TASK" in upper:
        return "Задачи"
    return "Система"


def parse_project_log_event(message: str) -> ProjectLogEventSpec | None:
    """Convert raw diagnostics to a compact operator event.

    Raw diagnostics remain available separately. This projection intentionally drops
    high-frequency transport/stream telemetry and keeps only state transitions,
    actionable failures, retries, recoveries and completed responses.
    """

    raw = str(message or "").strip()
    if not raw:
        return None
    upper = raw.upper()

    if "[ALICE]" in upper:
        clean = re.sub(r"^\[ALICE\](?:\[[^]]+\])?\s*", "", raw).strip()
        if len(clean) > 180:
            clean = clean[:177].rstrip() + "…"
        if any(token in upper for token in ("ERROR", "EXCEPTION", "FAILED", "ОШИБК")):
            return ProjectLogEventSpec(
                category="Alice", severity="error", title="Alice: ошибка", summary=clean, detail=raw
            )
        if any(token in upper for token in ("BLOCKED", "REJECTED", "ЗАБЛОК", "SAFE=0")):
            return ProjectLogEventSpec(
                category="Alice", severity="warning", title="Alice: правка заблокирована", summary=clean, detail=raw
            )
        if any(token in upper for token in ("APPLIED LOCALLY", "WORKER ЗАВЕРШИЛ", "COMPLETED |", "RESPONSE CHARS=")):
            return ProjectLogEventSpec(
                category="Alice", severity="success", title="Alice: этап завершён", summary=clean, detail=raw
            )
        # High-frequency Alice progress still remains visible in raw technical log.
        return None

    session = _SESSION_RE.search(raw)
    if session:
        return ProjectLogEventSpec(
            category="Система",
            severity="info",
            title="Новая сессия",
            summary=f"ID {session.group(1)}",
            detail=raw,
        )

    if "[RPD-PREFLIGHT]" in upper:
        available = _AVAILABLE_RE.search(raw)
        reserve = _RESERVE_RE.search(raw)
        recommended = _RECOMMENDED_RE.search(raw)
        pieces: list[str] = []
        if available:
            pieces.append(f"доступно {available.group(1)}")
        if reserve:
            pieces.append(f"резерв {reserve.group(1)}")
        if recommended:
            pieces.append(f"рекомендуется {recommended.group(1)}")
        return ProjectLogEventSpec(
            category="Gemini",
            severity="info",
            title="Бюджет Gemini",
            summary=" · ".join(pieces) or "Проверен лимит запросов",
            detail=raw,
        )

    # High-frequency raw telemetry is valuable for diagnostics but not for the operator feed.
    if "[GEMINI-STREAM]" in upper:
        return None
    if any(marker in raw for marker in _TECHNICAL_STAGE_MARKERS):
        return None

    if "RESPONSE_HEADERS" in upper:
        http = _HTTP_RE.search(raw)
        status = int(http.group(1)) if http else 0
        if status == 503:
            return ProjectLogEventSpec(
                category="Gemini",
                severity="warning",
                title="Gemini временно недоступен",
                summary="HTTP 503 · сервис не принял запрос",
                detail=raw,
                aggregate_key="gemini-provider-outage",
            )
        if status == 429:
            return ProjectLogEventSpec(
                category="Gemini",
                severity="warning",
                title="Gemini ограничил частоту",
                summary="HTTP 429 · запрос будет повторён после паузы",
                detail=raw,
                aggregate_key="gemini-rate-limit",
            )
        # HTTP 200 is followed by FIRST_RESPONSE / API_FINISHED and adds no operator value.
        if 200 <= status < 300:
            return None

    if "GEMINI ВРЕМЕННО НЕДОСТУПЕН" in upper:
        return ProjectLogEventSpec(
            category="Gemini",
            severity="warning",
            title="Gemini временно недоступен",
            summary=_retry_summary(raw),
            detail=raw,
            aggregate_key="gemini-provider-outage",
        )

    if "GEMINI ОТВЕЧАЕТ НЕСТАБИЛЬНО" in upper or "PROVIDER_DEGRADED" in upper:
        return ProjectLogEventSpec(
            category="Gemini",
            severity="warning",
            title="Gemini отвечает нестабильно",
            summary="Нагрузка автоматически снижена",
            detail=raw,
            aggregate_key="gemini-provider-outage",
        )

    if "GEMINI СНОВА ОТВЕЧАЕТ" in upper or "PROVIDER_RECOVERING" in upper:
        return ProjectLogEventSpec(
            category="Gemini",
            severity="success",
            title="Gemini восстановился",
            summary="Ответы снова приходят · нагрузка увеличивается постепенно",
            detail=raw,
            close_aggregate_key="gemini-provider-outage",
        )

    if "REQUEST_STALLED" in upper:
        stage = _STALL_STAGE_RE.search(raw)
        seconds = _STALL_SECONDS_RE.search(raw)
        summary_bits: list[str] = []
        if stage:
            summary_bits.append(f"после {stage.group(1).upper()}")
        if seconds:
            summary_bits.append(f"{float(seconds.group(1)):.0f} с без прогресса")
        summary_bits.append("OFFLINE не подтверждён")
        return ProjectLogEventSpec(
            category="Сеть",
            severity="warning",
            title="Ответ от Gemini завис",
            summary=" · ".join(summary_bits),
            detail=raw,
        )

    # Human explanation immediately following REQUEST_STALLED duplicates the event above.
    if "ТРАНСПОРТ ЗАВИС" in upper and "OFFLINE НЕ ПОДТВЕРЖДЕН" in upper:
        return None

    if "API_FINISHED" in upper:
        return ProjectLogEventSpec(
            category="Gemini",
            severity="success",
            title="Ответ Gemini завершён",
            summary=_finished_summary(raw),
            detail=raw,
            close_aggregate_key="gemini-provider-outage",
        )

    if "HTTP 429" in upper or "API ЗАПРОСИЛ ПАУЗУ" in upper:
        return ProjectLogEventSpec(
            category="Gemini",
            severity="warning",
            title="Gemini попросил снизить темп",
            summary=_retry_summary(raw),
            detail=raw,
            aggregate_key="gemini-rate-limit",
        )

    if "ПОМЕЧЕН КАК ИСЧЕРПАННЫЙ" in upper or "RPD RISK THRESHOLD" in upper:
        return ProjectLogEventSpec(
            category="Gemini",
            severity="warning",
            title="Ключ Gemini исчерпан",
            summary="Менеджер переключится на следующий доступный ключ",
            detail=raw,
        )

    chapter = _chapter_name(raw)
    if "[TASK]" in upper and ("ВЫПОЛНЕНА" in upper or "✅" in raw):
        return ProjectLogEventSpec(
            category="Задачи",
            severity="success",
            title="Задача выполнена",
            summary=chapter or raw.replace("[TASK]", "").strip(),
            detail=raw,
            close_aggregate_key=f"task-retry:{chapter}" if chapter else None,
        )

    if "[TASK]" in upper and "ВОЗВРАЩЕНА В НАЧАЛО ОЧЕРЕДИ" in upper:
        return ProjectLogEventSpec(
            category="Задачи",
            severity="warning",
            title="Задача возвращена в очередь",
            summary=chapter or "Будет выполнена повторно",
            detail=raw,
            aggregate_key=f"task-retry:{chapter}" if chapter else None,
        )

    # Assignment/worker chatter is visible in raw diagnostics only.
    if "[TASK]" in upper and ("ОТДАНА КЛЮЧУ" in upper or "ВЗЯЛ ЗАДАЧУ" in upper):
        return None
    if any(token in upper for token in ("[DISCOVERY] ЗАГРУЖЕНО", "[TASK-STAGE]")):
        return None

    is_error = any(token in upper for token in ("[ERROR]", "TRACEBACK", "EXCEPTION", " FAILED", "_FAILED")) or "❌" in raw
    is_warning = any(token in upper for token in ("[WARN]", "WARNING", "OFFLINE", "СЕТЕВОЙ СБОЙ")) or "⚠" in raw
    is_success = "✅" in raw or "УСПЕШ" in upper
    if is_error or is_warning or is_success:
        severity = "error" if is_error else "warning" if is_warning else "success"
        title = "Ошибка" if is_error else "Предупреждение" if is_warning else "Операция завершена"
        clean = re.sub(r"^\[[^]]+\]\s*", "", raw).strip()
        if len(clean) > 150:
            clean = clean[:147].rstrip() + "…"
        return ProjectLogEventSpec(
            category=_generic_category(raw),
            severity=severity,
            title=title,
            summary=clean,
            detail=raw,
        )

    return None
