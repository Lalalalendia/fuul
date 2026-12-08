from __future__ import annotations

import math
import re
from typing import Any

from full_cycle_app.translation.gemini.api import config as api_config
from full_cycle_app.translation.gemini.utils.helpers import TokenCounter
from full_cycle_app.translation.gemini.utils.source_units import MAX_PROVIDER_TRANSLATION_UNITS, split_source_text_node

from full_cycle_app.common.performance import profiled_operation

from full_cycle_app.translation.epub_bridge import working_source_text

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _format_int(value: int) -> str:
    return f"{max(0, int(value or 0)):,}".replace(",", " ")


def _provider_unit_groups(text: str) -> list[int]:
    # Считает provider units напрямую по plain source-строкам без построения и рекурсивного парсинга HTML DOM.
    parts = [part.strip() for part in re.split(r"\n\s*\n|\r?\n", str(text or "")) if part.strip()]
    return [sum(1 for piece in split_source_text_node(part) if piece.strip()) for part in parts]


def _estimate_requests_from_unit_groups(unit_groups: list[int], max_units: int = MAX_PROVIDER_TRANSLATION_UNITS) -> int:
    # Повторяет balanced runtime splitting по unit-группам параграфов, не создавая BeautifulSoup на каждом recursive leaf.
    groups = [max(0, int(value or 0)) for value in unit_groups if int(value or 0) > 0]
    total = sum(groups)
    if total <= 0:
        return 0
    if max_units <= 0 or total <= max_units:
        return 1
    minimum_leaves = max(2, (total + max_units - 1) // max_units)
    target_left_units = max(1, min(max_units, round(total / minimum_leaves)))
    if len(groups) > 1:
        best_boundary = None
        left_units = 0
        best_score = None
        for boundary in range(1, len(groups)):
            left_units += groups[boundary - 1]
            right_units = total - left_units
            if left_units <= 0 or right_units <= 0:
                continue
            score = abs(left_units - target_left_units)
            if best_score is None or score < best_score:
                best_score = score
                best_boundary = boundary
        if best_boundary is not None:
            return (
                _estimate_requests_from_unit_groups(groups[:best_boundary], max_units)
                + _estimate_requests_from_unit_groups(groups[best_boundary:], max_units)
            )
    only_group = groups[0]
    if only_group <= 1:
        return 1
    left_units = max(1, min(only_group - 1, target_left_units))
    return (
        _estimate_requests_from_unit_groups([left_units], max_units)
        + _estimate_requests_from_unit_groups([only_group - left_units], max_units)
    )


def _estimate_one_text(text: str, counter: TokenCounter) -> tuple[int, int, float]:
    # Оценивает токены/RPD одной plain-text главы линейно, сохраняя runtime-equivalent provider-unit partition.
    clean = str(text or "")
    tokens = max(0, int(counter.estimate_tokens(clean)))
    requests = _estimate_requests_from_unit_groups(_provider_unit_groups(clean)) if clean.strip() else 1
    non_ws = max(1, len(re.sub(r"\s+", "", clean)))
    cjk_ratio = len(_CJK_RE.findall(clean)) / non_ws
    return tokens, max(1, requests), cjk_ratio


def estimate_translation_usage_from_average(
    average_chars: int,
    *,
    chapter_count: int = 1,
    options: dict[str, Any] | None = None,
    cjk_ratio: float = 0.85,
) -> dict[str, Any]:
    """Very cheap chooser preview from already stored chapter-length metadata.

    This deliberately avoids loading chapter bodies, TokenCounter and the runtime unit splitter.
    The exact selected-range estimate is still calculated on the next autorun step.
    """
    count = max(1, int(chapter_count or 1))
    avg_chars = max(1, int(average_chars or 6000))
    ratio = min(1.0, max(0.0, float(cjk_ratio or 0.0)))
    # CJK is close to ~1.5 chars/token in the existing estimator; non-CJK is closer to ~4 chars/token.
    chars_per_token = 1.5 if ratio >= 0.25 else 4.0
    source_tokens_one = max(1, round(avg_chars / chars_per_token))
    source_tokens = source_tokens_one * count
    opts = dict(options or {})
    task_size_limit = max(2500, int(opts.get("task_size_limit") or 30000))
    base_one = max(1, int(math.ceil(avg_chars / task_size_limit)))
    base_requests = base_one * count
    prompt = str(opts.get("custom_prompt") or api_config.default_prompt() or "")
    # Preview only: character ratio is enough here and avoids constructing a TokenCounter for every project row.
    prompt_tokens_one = max(0, round(len(prompt) / 4.0))
    input_tokens = source_tokens + prompt_tokens_one * base_requests + round(source_tokens * 0.12)
    output_ratio = 1.75 if ratio >= 0.25 else 1.20
    output_tokens = max(count, round(source_tokens * output_ratio))
    reserve_ratio = opts.get("rpd_recovery_reserve_ratio", 1.0)
    try:
        reserve_ratio = max(0.0, float(reserve_ratio))
    except (TypeError, ValueError):
        reserve_ratio = 1.0
    recovery_reserve = int(math.ceil(base_requests * reserve_ratio))
    context_prepass_requests = 0
    if bool(opts.get("chapter_context_enabled", False)):
        context_prepass_requests = count if avg_chars > task_size_limit else max(1, int(math.ceil((avg_chars * count) / task_size_limit)))
    return {
        "chapter_count": count,
        "known_chapters": 0,
        "estimated_chapters": count,
        "source_tokens": int(source_tokens),
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "base_requests": int(base_requests),
        "recovery_reserve_requests": int(recovery_reserve),
        "context_prepass_requests": int(context_prepass_requests),
        "planned_requests": int(base_requests + recovery_reserve + context_prepass_requests),
        "average_chars": avg_chars,
        "cjk_ratio": ratio,
    }


@profiled_operation("translation.launch", "estimate_translation_usage")
def estimate_translation_usage(
    project_store,
    project_source_id: int,
    chapter_indexes: list[int],
    *,
    options: dict[str, Any] | None = None,
    project_id: int = 0,
) -> dict[str, Any]:
    # Оценивает translation cost без EPUB/provider и без рекурсивного HTML parsing на GUI launch path.
    indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
    if not indexes:
        return {
            "chapter_count": 0,
            "known_chapters": 0,
            "estimated_chapters": 0,
            "source_tokens": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "base_requests": 0,
            "recovery_reserve_requests": 0,
            "context_prepass_requests": 0,
            "planned_requests": 0,
            "average_chars": 0,
            "cjk_ratio": 0.0,
        }

    options = dict(options or {})
    source_id = int(project_source_id or 0)
    counter = TokenCounter()
    rows = project_store.list_source_chapter_texts_by_indexes(source_id, indexes)
    by_index = {int(row.get("chapter_index") or 0): dict(row) for row in rows}

    known_samples: list[tuple[int, int, float, int]] = []
    source_tokens = 0
    base_requests = 0
    known_count = 0
    total_chars = 0
    cjk_weight = 0.0

    for index in indexes:
        row = by_index.get(index) or {}
        text = working_source_text(row).strip()
        if not text:
            continue
        tokens, requests, cjk_ratio = _estimate_one_text(text, counter)
        chars = len(text)
        known_samples.append((tokens, requests, cjk_ratio, chars))
        source_tokens += tokens
        base_requests += requests
        known_count += 1
        total_chars += chars
        cjk_weight += cjk_ratio * max(1, chars)

    # Autorun often asks about chapters that are not collected yet. Use the book's own observed
    # average before falling back to a conservative web-novel chapter size.
    if known_count < len(indexes):
        all_rows = project_store.list_source_chapter_text_samples(source_id, limit=80)
        fallback_samples: list[tuple[int, int, float, int]] = []
        for row in all_rows:
            text = working_source_text(row).strip()
            if not text:
                continue
            tokens, requests, cjk_ratio = _estimate_one_text(text, counter)
            fallback_samples.append((tokens, requests, cjk_ratio, len(text)))
            if len(fallback_samples) >= 80:
                break
        samples = fallback_samples or known_samples
        if samples:
            avg_tokens = max(1, round(sum(item[0] for item in samples) / len(samples)))
            avg_requests = max(1, round(sum(item[1] for item in samples) / len(samples)))
            avg_cjk = sum(item[2] for item in samples) / len(samples)
            avg_chars = max(1, round(sum(item[3] for item in samples) / len(samples)))
        else:
            avg_chars = 6000
            avg_cjk = 0.85
            synthetic = "中" * avg_chars
            avg_tokens, avg_requests, _ = _estimate_one_text(synthetic, counter)
        missing = len(indexes) - known_count
        source_tokens += avg_tokens * missing
        base_requests += avg_requests * missing
        total_chars += avg_chars * missing
        cjk_weight += avg_cjk * avg_chars * missing

    chapter_count = len(indexes)
    average_chars = max(1, round(total_chars / chapter_count))
    cjk_ratio = cjk_weight / max(1, total_chars)

    prompt = str(options.get("custom_prompt") or api_config.default_prompt() or "")
    prompt_tokens = max(0, int(counter.estimate_tokens(prompt))) * max(1, base_requests)

    # Dynamic glossary and request envelope overhead depend on concrete chapter terms. Keep this
    # estimate useful rather than pretending to be exact: 12% source overhead plus prompt payload.
    structural_overhead = round(source_tokens * 0.12)
    input_tokens = source_tokens + prompt_tokens + structural_overhead

    # CJK -> Russian usually expands visibly; non-CJK translation is closer to source size.
    output_ratio = 1.75 if cjk_ratio >= 0.25 else 1.20
    output_tokens = max(chapter_count, round(source_tokens * output_ratio))

    reserve_ratio = options.get("rpd_recovery_reserve_ratio", 1.0)
    try:
        reserve_ratio = max(0.0, float(reserve_ratio))
    except (TypeError, ValueError):
        reserve_ratio = 1.0
    recovery_reserve = int(math.ceil(base_requests * reserve_ratio))
    context_prepass_requests = 0
    if bool(options.get("chapter_context_enabled", False)):
        task_size_limit = max(2500, int(options.get("task_size_limit") or 30000))
        context_prepass_requests = chapter_count if average_chars > task_size_limit else max(1, int(math.ceil(total_chars / task_size_limit)))

    return {
        "project_id": max(0, int(project_id or 0)),
        "project_source_id": source_id,
        "chapter_count": chapter_count,
        "known_chapters": known_count,
        "estimated_chapters": max(0, chapter_count - known_count),
        "source_tokens": int(source_tokens),
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "base_requests": int(base_requests),
        "recovery_reserve_requests": int(recovery_reserve),
        "context_prepass_requests": int(context_prepass_requests),
        "planned_requests": int(base_requests + recovery_reserve + context_prepass_requests),
        "average_chars": int(average_chars),
        "cjk_ratio": float(cjk_ratio),
    }


def combine_usage_estimates(estimates: list[dict[str, Any]]) -> dict[str, Any]:
    items = [dict(item) for item in estimates if isinstance(item, dict)]
    keys = (
        "chapter_count", "known_chapters", "estimated_chapters", "source_tokens",
        "input_tokens", "output_tokens", "base_requests", "recovery_reserve_requests",
        "context_prepass_requests", "planned_requests",
    )
    result = {key: sum(max(0, int(item.get(key) or 0)) for item in items) for key in keys}
    total_chapters = result["chapter_count"]
    if total_chapters:
        result["average_chars"] = round(
            sum(max(0, int(item.get("average_chars") or 0)) * max(0, int(item.get("chapter_count") or 0)) for item in items)
            / total_chapters
        )
    else:
        result["average_chars"] = 0
    result["cjk_ratio"] = 0.0
    return result


def estimate_key_capacity(settings_manager, *, keys: list[str], model_name: str, rpd_limit: int = 0) -> dict[str, int]:
    """Return current daily request capacity of the keys selected for this session."""
    model = dict(api_config.all_models().get(str(model_name or "")) or {})
    model_id = str(model.get("id") or "")
    try:
        hard_limit = max(0, int(model.get("rpd") or 0))
    except (TypeError, ValueError):
        hard_limit = 0
    try:
        user_limit = max(0, int(rpd_limit or 0))
    except (TypeError, ValueError):
        user_limit = 0
    if hard_limit > 0:
        effective_limit = hard_limit if user_limit <= 0 else min(hard_limit, user_limit)
    else:
        effective_limit = user_limit

    clean_keys = list(dict.fromkeys(str(key or "").strip() for key in keys if str(key or "").strip()))
    remaining = 0
    active_count = 0
    for key in clean_keys:
        key_info = settings_manager.get_key_info(key)
        if not key_info:
            continue
        if model_id and settings_manager.is_key_limit_active(key_info, model_id):
            continue
        active_count += 1
        if effective_limit <= 0:
            continue
        used = max(0, int(settings_manager.get_request_count(key_info, model_id) or 0))
        remaining += max(0, effective_limit - used)
    return {
        "selected_keys": len(clean_keys),
        "active_keys": active_count,
        "effective_rpd": effective_limit,
        "remaining_requests": remaining,
    }


def format_usage_estimate(estimate: dict[str, Any], capacity: dict[str, int] | None = None) -> str:
    estimate = dict(estimate or {})
    chapters = int(estimate.get("chapter_count") or 0)
    missing = int(estimate.get("estimated_chapters") or 0)
    base_requests = int(estimate.get("base_requests") or 0)
    planned = int(estimate.get("planned_requests") or base_requests)
    context_requests = int(estimate.get("context_prepass_requests") or 0)
    text = (
        f"Оценка: {chapters} гл. · вход ~{_format_int(estimate.get('input_tokens', 0))} ток. · "
        f"выход ~{_format_int(estimate.get('output_tokens', 0))} ток. · "
        f"API ~{base_requests} перевод / ~{planned} всего с резервом"
    )
    if context_requests:
        text += f" · из них context pre-pass ~{context_requests}"
    if missing:
        text += f" · {missing} несобранных оценены по среднему"
    if capacity:
        selected = int(capacity.get("selected_keys") or 0)
        active = int(capacity.get("active_keys") or 0)
        limit = int(capacity.get("effective_rpd") or 0)
        remaining = int(capacity.get("remaining_requests") or 0)
        if limit > 0:
            delta = remaining - planned
            verdict = f"запас +{delta}" if delta >= 0 else f"не хватает ~{-delta}"
            text += f"\nКлючи: {active}/{selected} доступны · остаток сегодня ~{remaining} запросов · {verdict}."
        else:
            text += f"\nКлючи: {active}/{selected} доступны · RPD для модели не задан."
    return text
