from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from full_cycle_app.translation.gemini.api.base import get_worker_loop
from full_cycle_app.translation.gemini.api.errors import OperationCancelledError
from full_cycle_app.translation.gemini.core.prepared_chapter import prepare_target_snapshot


LOGGER = logging.getLogger("full_cycle_app.alice_literary")
ALICE_LITERARY_VERSION = 2
ALICE_PROVIDER_MODEL_ID = "alice-direct-0.9.0"
ALICE_LITERARY_CATEGORIES = {
    "DIALOGUE_FRAGMENT",
    "PUNCTUATION",
    "GRAMMAR",
    "TAUTOLOGY",
    "CALQUE",
    "STYLE_FLOW",
    "TYPO",
}
ALICE_LITERARY_ACTIONS = {"replace", "merge_next"}
ALICE_SELECTION_MAX_CHARS = 12000
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?<!\w)\d+(?:[.,]\d+)*(?!\w)")
_URL_RE = re.compile(r"https?://[^\s<>\"]+|www\.[^\s<>\"]+", re.IGNORECASE)
_CJK_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af"
    r"\U00020000-\U0002EE5F\U0002F800-\U0002FA1F\U00030000-\U000323AF]"
)
_LEGAL_LOCK_RE = re.compile(
    r"\b(?:гпк|ук|упк|коап|гражданск(?:ий|ого|ому|им)|уголовн(?:ый|ого|ому|ым)|"
    r"кодекс|стать[ьяи]|постановлени[ея]|судебн(?:ый|ого|ому|ым)|прокуратур[аые]|иск(?:а|у|ом)?|"
    r"ответчик|истец|приговор|определение|апелляц|кассац)\b",
    re.IGNORECASE,
)
_EDITABLE_TAGS = {"p", "blockquote", "li"}
_SELECTION_ACTIONS = {"replace_fragment", "merge_next"}
_DIALOGUE_CONTINUATION_RE = re.compile(r"^[—–-]\s*(?:…|\.\.\.)\s*\S", re.UNICODE)


@dataclass(frozen=True, slots=True)
class AliceLiteraryWindow:
    prompt: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AliceSelectionRequest:
    prompt: str
    payload: dict[str, Any]


def _normalize_selected_text(value: str) -> str:
    return str(value or "").replace("\u2029", "\n").replace("\u2028", "\n").strip()


def _clean_json(raw_text: str) -> str:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = _CODE_FENCE_RE.sub("", text).strip()
    return text


def _visible_nodes(soup: BeautifulSoup) -> list[NavigableString]:
    root = soup.body or soup
    return [
        node
        for node in root.find_all(string=True)
        if not isinstance(node, Comment)
        and str(node).strip()
        and not node.find_parent(["script", "style"])
    ]


def _slot_rows(translated_html: str) -> list[dict[str, Any]]:
    prepared = prepare_target_snapshot(str(translated_html or ""))
    rows: list[dict[str, Any]] = []
    for index, slot in enumerate(prepared.target_slots):
        signature = prepared.slot_signature[index] if index < len(prepared.slot_signature) else ((), "", 0, 0, "")
        tag = str(signature[1] or "").lower()
        rows.append(
            {
                "target_slot_id": str(slot["target_slot_id"]),
                "text": str(slot["text"]),
                "tag": tag,
                "editable": tag in _EDITABLE_TAGS,
            }
        )
    return rows


def _glossary_locks(glossary: list[dict[str, Any]] | None) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for item in glossary or []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("rus") or "").strip()
        if len(target) < 2:
            continue
        folded = target.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        values.append(target)
    return values


def _window_payloads(
    slots: list[dict[str, Any]],
    *,
    max_chars: int,
    overlap_slots: int,
) -> list[dict[str, Any]]:
    editable_indexes = [index for index, slot in enumerate(slots) if slot.get("editable")]
    if not editable_indexes:
        return []
    max_chars = max(4000, int(max_chars or 12000))
    overlap_slots = max(1, int(overlap_slots or 2))
    windows: list[dict[str, Any]] = []
    cursor = 0
    while cursor < len(editable_indexes):
        core: list[int] = []
        used = 0
        while cursor < len(editable_indexes):
            index = editable_indexes[cursor]
            cost = len(str(slots[index].get("text") or "")) + 96
            if core and used + cost > max_chars:
                break
            core.append(index)
            used += cost
            cursor += 1
        first = core[0]
        last = core[-1]
        start = max(0, first - overlap_slots)
        end = min(len(slots), last + overlap_slots + 2)  # +1 keeps immediate merge_next evidence visible.
        editable_ids = {slots[index]["target_slot_id"] for index in core}
        window_slots = []
        for index in range(start, end):
            row = dict(slots[index])
            row["editable"] = row["target_slot_id"] in editable_ids and bool(row.get("editable"))
            window_slots.append(row)
        windows.append({"target_slots": window_slots, "editable_slot_ids": sorted(editable_ids)})
    return windows


def build_alice_literary_windows(
    translated_html: str,
    *,
    glossary: list[dict[str, Any]] | None = None,
    chapter_label: str = "",
    max_chars: int = 12000,
    overlap_slots: int = 2,
) -> list[AliceLiteraryWindow]:
    """Build bounded target-only Alice edit windows with explicit immutable slot identities."""
    slots = _slot_rows(translated_html)
    locks = _glossary_locks(glossary)
    windows: list[AliceLiteraryWindow] = []
    for raw_payload in _window_payloads(slots, max_chars=max_chars, overlap_slots=overlap_slots):
        payload = {
            "chapter": str(chapter_label or ""),
            "target_slots": raw_payload["target_slots"],
            "editable_slot_ids": raw_payload["editable_slot_ids"],
            "glossary_locks": locks,
        }
        prompt = (
            "Ты — художественный редактор русского перевода китайского веб-романа. "
            "Редактируй консервативно: улучшай естественность русского, грамматику, пунктуацию, "
            "явные кальки, тавтологии и искусственные разрывы одной реплики. Сохраняй авторский тон, юмор и разговорность.\n"
            "НЕЛЬЗЯ менять факты, юридический смысл, имена, числа, даты, названия организаций и канонические термины. "
            "Не добавляй новых сведений и не пересказывай текст.\n"
            "Работай только с target slots, где editable=true. Контекстные slots с editable=false можно только читать.\n"
            "Разрешены ровно два действия:\n"
            "1) replace — заменить текст одного editable slot целиком.\n"
            "2) merge_next — только когда текущий абзац и СЛЕДУЮЩИЙ slot очевидно являются одной искусственно разорванной репликой/фразой; "
            "верни единый edited_text. Не используй merge_next для обычных соседних абзацев.\n"
            "Если текст уже хорош, ничего не меняй. Не переписывай главу целиком и не делай вкусовые переписывания ради разнообразия.\n"
            "Для каждого изменения confidence от 0 до 1. Верни ТОЛЬКО строгий JSON без markdown:\n"
            '{"changes":[{"action":"replace","target_slot_id":"TGT_000001","edited_text":"...",'
            '"category":"STYLE_FLOW","reason":"краткое объяснение на русском","confidence":0.93},'
            '{"action":"merge_next","target_slot_id":"TGT_000010","next_target_slot_id":"TGT_000011",'
            '"edited_text":"...","category":"DIALOGUE_FRAGMENT","reason":"...","confidence":0.98}]}\n\n'
            "КАНОНИЧЕСКИЕ ФОРМЫ, КОТОРЫЕ НЕЛЬЗЯ ПЕРЕИМЕНОВЫВАТЬ:\n"
            + json.dumps(locks, ensure_ascii=False)
            + "\n\nCHAPTER: "
            + str(chapter_label or "")
            + "\nTARGET_SLOTS:\n"
            + json.dumps(payload["target_slots"], ensure_ascii=False, indent=2)
        )
        windows.append(AliceLiteraryWindow(prompt=prompt, payload=payload))
    return windows


def _nearest_selection_block(node: NavigableString) -> Tag | None:
    block_tags = _EDITABLE_TAGS | {"h1", "h2", "h3", "h4", "h5", "h6", "div", "section", "article", "td", "th", "pre"}
    for parent in node.parents:
        if isinstance(parent, Tag) and str(parent.name or "").lower() in block_tags:
            return parent
    return None


def _selection_segments(translated_html: str, selected_text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Map a QTextEdit-style selection to exact immutable target text slots.

    Adjacent text nodes that belong to the same block are concatenated without a separator;
    a single newline is inserted between different block owners. This mirrors Qt's paragraph
    separator closely enough to support a manually selected range across several paragraphs
    while keeping every actual edit local to its original DOM text node.
    """
    selected = _normalize_selected_text(selected_text)
    if len(selected) < 2:
        raise ValueError("Выделите хотя бы 2 символа русского текста")
    if len(selected) > ALICE_SELECTION_MAX_CHARS:
        raise ValueError(
            f"Выделение слишком большое для точечного Alice-редакта: {len(selected)} символов. "
            f"Разбейте его на фрагменты до {ALICE_SELECTION_MAX_CHARS} символов."
        )

    source_html = str(translated_html or "")
    slots = _slot_rows(source_html)
    soup = BeautifulSoup(source_html, "html.parser")
    nodes = _visible_nodes(soup)
    if len(nodes) != len(slots):
        raise ValueError("Target DOM изменился при подготовке Alice selection")

    mapped: list[dict[str, Any]] = []
    parts: list[str] = []
    cursor = 0
    previous_owner: Tag | None = None
    for index, (row, node) in enumerate(zip(slots, nodes)):
        owner = _nearest_selection_block(node)
        if parts and owner is not previous_owner:
            parts.append("\n")
            cursor += 1
        node_text = str(row.get("text") or "")
        start = cursor
        parts.append(node_text)
        cursor += len(node_text)
        mapped.append(
            {
                "slot_index": index,
                "target_slot_id": str(row.get("target_slot_id") or ""),
                "before_text": node_text,
                "start": start,
                "end": cursor,
                "editable": bool(node.find_parent(list(_EDITABLE_TAGS))),
                "tag": str(row.get("tag") or ""),
            }
        )
        previous_owner = owner

    composite = "".join(parts)
    starts: list[int] = []
    search_from = 0
    while True:
        found = composite.find(selected, search_from)
        if found < 0:
            break
        starts.append(found)
        search_from = found + 1
    if not starts:
        raise ValueError(
            "Не удалось привязать выделение к target slots. "
            "Выделите непрерывный русский фрагмент без захвата заголовка или служебных элементов."
        )
    if len(starts) != 1:
        raise ValueError("Выделенный текст повторяется в главе. Выделите более длинный уникальный фрагмент.")

    selection_start = starts[0]
    selection_end = selection_start + len(selected)
    segments: list[dict[str, Any]] = []
    for item in mapped:
        overlap_start = max(selection_start, int(item["start"]))
        overlap_end = min(selection_end, int(item["end"]))
        if overlap_start >= overlap_end:
            continue
        if not bool(item.get("editable")):
            raise ValueError(
                "Выделение затрагивает заголовок или другой read-only элемент. "
                "Выделите только текст обычных абзацев."
            )
        local_start = overlap_start - int(item["start"])
        local_end = overlap_end - int(item["start"])
        before = str(item.get("before_text") or "")
        fragment = before[local_start:local_end]
        if not fragment:
            continue
        segments.append(
            {
                "selection_id": f"SEL_{len(segments) + 1:03d}",
                "target_slot_id": str(item.get("target_slot_id") or ""),
                "before_text": before,
                "selected_text": fragment,
                "selection_start": local_start,
                "selection_end": local_end,
                "slot_index": int(item.get("slot_index") or 0),
                "tag": str(item.get("tag") or ""),
                "full_slot_selected": local_start == 0 and local_end == len(before),
            }
        )
    if not segments:
        raise ValueError("В выделении нет редактируемого русского текста")
    return slots, segments, selected


def _selection_fragment_candidates(selections: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Find only strong cross-paragraph fragmentation evidence inside the manual selection."""
    out: list[dict[str, str]] = []
    for current, nxt in zip(selections, selections[1:]):
        if not bool(current.get("full_slot_selected")) or not bool(nxt.get("full_slot_selected")):
            continue
        if str(current.get("tag") or "").lower() != "p" or str(nxt.get("tag") or "").lower() != "p":
            continue
        if int(nxt.get("slot_index", -1)) != int(current.get("slot_index", -2)) + 1:
            continue
        left = str(current.get("selected_text") or "").strip()
        right = str(nxt.get("selected_text") or "").strip()
        reason = ""
        if _DIALOGUE_CONTINUATION_RE.match(right):
            reason = "next_paragraph_starts_dash_ellipsis"
        elif left.endswith(("…", "...")) and right.startswith(("—", "–", "-")):
            reason = "ellipsis_then_dash_continuation"
        if reason:
            out.append({
                "selection_id": str(current.get("selection_id") or ""),
                "next_selection_id": str(nxt.get("selection_id") or ""),
                "reason": reason,
            })
    return out


def build_alice_selection_request(
    translated_html: str,
    selected_text: str,
    *,
    glossary: list[dict[str, Any]] | None = None,
    chapter_label: str = "",
    context_slots: int = 2,
) -> AliceSelectionRequest:
    """Build an active but guarded edit request for one manually selected range.

    Manual selection is a stronger user intent than batch post-review. Alice may improve
    style proactively, but structural ownership remains bounded: only exact selected
    fragments may be replaced, and merge_next is allowed only for two fully selected,
    physically adjacent plain paragraph slots.
    """
    slots, selections, selected = _selection_segments(translated_html, selected_text)
    first_index = min(int(item["slot_index"]) for item in selections)
    last_index = max(int(item["slot_index"]) for item in selections)
    context_slots = max(1, min(6, int(context_slots or 2)))
    start = max(0, first_index - context_slots)
    end = min(len(slots), last_index + context_slots + 1)
    by_slot = {str(item["target_slot_id"]): dict(item) for item in selections}
    context: list[dict[str, Any]] = []
    for pos in range(start, end):
        item = dict(slots[pos])
        item["editable"] = False
        selected_item = by_slot.get(str(item.get("target_slot_id") or ""))
        if selected_item is not None:
            item["selection_id"] = selected_item["selection_id"]
            item["selected_fragment"] = selected_item["selected_text"]
            item["selection_start"] = selected_item["selection_start"]
            item["selection_end"] = selected_item["selection_end"]
            item["full_slot_selected"] = bool(selected_item.get("full_slot_selected"))
        context.append(item)

    locks = _glossary_locks(glossary)
    fragment_candidates = _selection_fragment_candidates(selections)
    payload: dict[str, Any] = {
        "chapter": str(chapter_label or ""),
        "selected_text": selected,
        "selections": selections,
        "context_slots": context,
        "glossary_locks": locks,
        "fragment_candidates": fragment_candidates,
        "selection_mode": "active_manual_edit",
    }
    if len(selections) == 1:
        only = selections[0]
        payload.update(
            {
                "target_slot_id": only["target_slot_id"],
                "before_text": only["before_text"],
                "selection_start": only["selection_start"],
                "selection_end": only["selection_end"],
            }
        )

    prompt = (
        "Ты — художественный редактор русского перевода китайского веб-романа. "
        "Пользователь ВРУЧНУЮ выделил этот фрагмент и явно просит редакторскую правку. "
        "Это активный edit-pass, а не пассивная проверка: не ограничивайся только грубыми ошибками. "
        "Если фразу можно заметно сделать естественнее, ритмичнее, яснее или литературнее без изменения смысла — предложи правку.\n"
        "FullCycle разбил выделение на SELECTIONS. Для обычной правки меняй только selected_text конкретного selection_id. "
        "Не возвращай XHTML, не меняй факты, имена, числа, даты, отрицания, юридический смысл, названия организаций и канонические термины. "
        "Не добавляй новых сведений. Не переписывай соседний текст: read-only context нужен только для понимания. "
        "Структурное правило: не переноси слова между абзацами, кроме одного явно разрешённого действия merge_next для доказанной искусственной границы.\n"
        "Разрешены действия:\n"
        "1) replace_fragment — заменить только selected_text внутри одного selection_id.\n"
        "2) merge_next — только для ДВУХ полностью выделенных соседних <p>, когда это очевидно одна искусственно разорванная реплика/фраза. "
        "В merge_next укажи selection_id текущего абзаца и next_selection_id следующего; edited_fragment должен содержать уже объединённый текст. "
        "Не используй merge_next для нормальных соседних абзацев.\n"
        "Особенно проверь FRAGMENT_CANDIDATES: FullCycle нашёл там сильный формальный признак разорванной реплики.\n"
        "Если changes пуст, это допустимо ТОЛЬКО когда весь выделенный фрагмент действительно publication-ready. "
        "Тогда верни status=publish_ready и короткую reason, почему улучшение не требуется.\n"
        "Верни ТОЛЬКО строгий JSON без markdown. Примеры:\n"
        '{"status":"edited","changes":[{"action":"replace_fragment","selection_id":"SEL_001","edited_fragment":"...","category":"STYLE_FLOW","reason":"кратко по-русски","confidence":0.95}]}\n'
        '{"status":"edited","changes":[{"action":"merge_next","selection_id":"SEL_002","next_selection_id":"SEL_003","edited_fragment":"...","category":"DIALOGUE_FRAGMENT","reason":"искусственный разрыв одной реплики","confidence":0.98}]}\n'
        '{"status":"publish_ready","changes":[],"reason":"краткое объяснение"}'
        "\nРазрешённые category: " + ", ".join(sorted(ALICE_LITERARY_CATEGORIES)) +
        "\nКАНОНИЧЕСКИЕ ФОРМЫ: " + json.dumps(locks, ensure_ascii=False) +
        "\nCHAPTER: " + str(chapter_label or "") +
        "\nFRAGMENT_CANDIDATES:\n" + json.dumps(fragment_candidates, ensure_ascii=False, indent=2) +
        "\nSELECTIONS:\n" + json.dumps(selections, ensure_ascii=False, indent=2) +
        "\nREAD_ONLY_CONTEXT_SLOTS:\n" + json.dumps(context, ensure_ascii=False, indent=2)
    )
    return AliceSelectionRequest(prompt=prompt, payload=payload)


def build_alice_selection_no_change_retry_prompt(payload: dict[str, Any]) -> str:
    """One bounded second opinion when deterministic evidence contradicts an empty answer."""
    candidates = [dict(item) for item in payload.get("fragment_candidates") or [] if isinstance(item, dict)]
    if not candidates:
        return ""
    return (
        "Повторная проверка FullCycle. Предыдущий ответ не предложил изменений, но детерминированный анализ нашёл "
        "сильные признаки искусственного разрыва абзацев. Пересмотри ТОЛЬКО пары ниже. "
        "Если это одна реплика/фраза — верни merge_next. Если это действительно отдельные абзацы — верни "
        '{"status":"publish_ready","changes":[],"reason":"почему каждая подозрительная граница корректна"}. '
        "Никакого markdown, только JSON.\nFRAGMENT_CANDIDATES:\n" +
        json.dumps(candidates, ensure_ascii=False, indent=2)
    )


def _selection_base_fields(change: dict[str, Any], selected: str) -> tuple[str, str, float]:
    category = str(change.get("category") or "").strip().upper()
    reason = str(change.get("reason") or "").strip()
    try:
        confidence = float(change.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = -1.0
    return category, reason, confidence


def _selection_replace_proposal(change: dict[str, Any], selection: dict[str, Any], glossary_locks: list[str]) -> tuple[dict[str, Any], str]:
    selected = str(selection.get("selected_text") or "")
    before = str(selection.get("before_text") or "")
    edited = str(change.get("edited_fragment") or change.get("edited_text") or "").strip()
    category, reason, confidence = _selection_base_fields(change, selected)
    reject = ""
    start = int(selection.get("selection_start") or 0)
    end = int(selection.get("selection_end") or 0)
    if not selected or start < 0 or end <= start or before[start:end] != selected:
        reject = "selection_drift"
    elif not edited or not reason:
        reject = "missing_fields"
    elif category not in ALICE_LITERARY_CATEGORIES:
        reject = "bad_category"
    elif not 0.0 <= confidence <= 1.0 or confidence < 0.72:
        reject = "low_confidence"
    elif edited == selected.strip():
        reject = "no_change"
    elif _LEGAL_LOCK_RE.search(selected) and category in {"STYLE_FLOW", "CALQUE"}:
        reject = "legal_selection_style_guard"
    if not reject:
        ok, why = _same_protected_tokens(selected, edited)
        if not ok:
            reject = why
    if not reject:
        ok, missing = _glossary_preserved(selected, edited, glossary_locks)
        if not ok:
            reject = f"glossary_removed:{missing}"
    if not reject and not _length_guard(selected, edited, merge=False):
        reject = "length_guard"
    safe_to_apply = not reject and confidence >= 0.86
    if not reject and not safe_to_apply:
        reject = "below_safe_threshold"
    proposal = {
        "action": "replace_fragment",
        "selection_id": str(selection.get("selection_id") or ""),
        "target_slot_id": str(selection.get("target_slot_id") or ""),
        "before_text": before,
        "selected_text": selected,
        "selection_start": start,
        "selection_end": end,
        "edited_text": edited,
        "category": category,
        "reason": reason,
        "confidence": confidence,
        "safe_to_apply": not reject,
    }
    return proposal, reject


def _selection_merge_proposal(
    change: dict[str, Any],
    selection: dict[str, Any],
    next_selection: dict[str, Any] | None,
    glossary_locks: list[str],
) -> tuple[dict[str, Any], str]:
    current_text = str(selection.get("selected_text") or "")
    next_text = str((next_selection or {}).get("selected_text") or "")
    combined = current_text + "\n" + next_text
    edited = str(change.get("edited_fragment") or change.get("edited_text") or "").strip()
    category, reason, confidence = _selection_base_fields(change, combined)
    reject = ""
    if next_selection is None:
        reject = "unknown_next_selection_id"
    elif not bool(selection.get("full_slot_selected")) or not bool(next_selection.get("full_slot_selected")):
        reject = "merge_requires_full_selected_slots"
    elif str(selection.get("tag") or "").lower() != "p" or str(next_selection.get("tag") or "").lower() != "p":
        reject = "merge_requires_paragraphs"
    elif int(next_selection.get("slot_index", -1)) != int(selection.get("slot_index", -2)) + 1:
        reject = "next_selection_not_adjacent"
    elif not edited or not reason:
        reject = "missing_fields"
    elif category not in ALICE_LITERARY_CATEGORIES:
        reject = "bad_category"
    elif not 0.0 <= confidence <= 1.0 or confidence < 0.72:
        reject = "low_confidence"
    elif edited == combined.replace("\n", " ").strip():
        reject = "no_change"
    elif _LEGAL_LOCK_RE.search(combined) and category in {"STYLE_FLOW", "CALQUE"}:
        reject = "legal_selection_style_guard"
    if not reject:
        ok, why = _same_protected_tokens(combined, edited)
        if not ok:
            reject = why
    if not reject:
        ok, missing = _glossary_preserved(combined, edited, glossary_locks)
        if not ok:
            reject = f"glossary_removed:{missing}"
    if not reject and not _length_guard(combined, edited, merge=True):
        reject = "length_guard"
    safe_to_apply = not reject and confidence >= 0.86
    if not reject and not safe_to_apply:
        reject = "below_safe_threshold"
    proposal = {
        "action": "merge_next",
        "selection_id": str(selection.get("selection_id") or ""),
        "next_selection_id": str((next_selection or {}).get("selection_id") or ""),
        "target_slot_id": str(selection.get("target_slot_id") or ""),
        "next_target_slot_id": str((next_selection or {}).get("target_slot_id") or ""),
        "before_text": str(selection.get("before_text") or ""),
        "next_before_text": str((next_selection or {}).get("before_text") or ""),
        "selected_text": combined,
        "selection_start": int(selection.get("selection_start") or 0),
        "selection_end": int(selection.get("selection_end") or 0),
        "next_selection_start": int((next_selection or {}).get("selection_start") or 0),
        "next_selection_end": int((next_selection or {}).get("selection_end") or 0),
        "edited_text": edited,
        "category": category,
        "reason": reason,
        "confidence": confidence,
        "safe_to_apply": not reject,
    }
    return proposal, reject


def parse_alice_selection_response(raw_text: str, payload: dict[str, Any]) -> dict[str, Any]:
    parsed = json.loads(_clean_json(raw_text))
    if not isinstance(parsed, dict):
        raise ValueError("Alice должна вернуть JSON object для выделенного фрагмента")
    selections = [dict(item) for item in payload.get("selections") or [] if isinstance(item, dict)]
    if not selections and payload.get("target_slot_id"):
        selections = [{
            "selection_id": "SEL_001",
            "target_slot_id": str(payload.get("target_slot_id") or ""),
            "before_text": str(payload.get("before_text") or ""),
            "selected_text": str(payload.get("selected_text") or ""),
            "selection_start": int(payload.get("selection_start") or 0),
            "selection_end": int(payload.get("selection_end") or 0),
            "full_slot_selected": False,
            "slot_index": 0,
            "tag": "",
        }]
    by_id = {str(item.get("selection_id") or ""): item for item in selections}

    changes = parsed.get("changes")
    if changes is None and len(selections) == 1 and "edited_fragment" in parsed:
        legacy = dict(parsed)
        legacy["selection_id"] = selections[0]["selection_id"]
        legacy.setdefault("action", "replace_fragment")
        changes = [legacy]
    if not isinstance(changes, list):
        raise ValueError("Alice должна вернуть поле changes=array")

    proposals: list[dict[str, Any]] = []
    rejected_changes: list[dict[str, Any]] = []
    claimed_ids: set[str] = set()
    locks = [str(v) for v in payload.get("glossary_locks") or []]
    for raw_change in changes:
        if not isinstance(raw_change, dict):
            rejected_changes.append({"reason": "change_not_object", "change": raw_change})
            continue
        selection_id = str(raw_change.get("selection_id") or "")
        if selection_id not in by_id:
            rejected_changes.append({"reason": "unknown_selection_id", "change": dict(raw_change)})
            continue
        action = str(raw_change.get("action") or "replace_fragment").strip().lower()
        if action == "replace":
            action = "replace_fragment"
        if action not in _SELECTION_ACTIONS:
            rejected_changes.append({"reason": "bad_action", "change": dict(raw_change)})
            continue
        touched = {selection_id}
        if action == "merge_next":
            next_id = str(raw_change.get("next_selection_id") or "")
            touched.add(next_id)
            proposal, reject = _selection_merge_proposal(raw_change, by_id[selection_id], by_id.get(next_id), locks)
        else:
            proposal, reject = _selection_replace_proposal(raw_change, by_id[selection_id], locks)
        if claimed_ids.intersection(touched):
            reject = reject or "overlapping_selection_change"
            proposal["safe_to_apply"] = False
        if not reject:
            claimed_ids.update(touched)
        proposals.append(proposal)
        if reject:
            rejected_changes.append({"reason": reject, "proposal": dict(proposal)})

    safe = [item for item in proposals if bool(item.get("safe_to_apply"))]
    result: dict[str, Any] = {
        "completed": True,
        "proposals": proposals,
        "safe_proposals": safe,
        "rejected_changes": rejected_changes,
        "selected_segments": len(selections),
        "no_change": len(changes) == 0,
        "no_change_reason": str(parsed.get("reason") or "").strip(),
        "response_status": str(parsed.get("status") or "").strip().lower(),
    }
    if len(selections) == 1:
        proposal = proposals[0] if proposals else None
        result["proposal"] = proposal
        result["rejected"] = bool(proposal is not None and not proposal.get("safe_to_apply"))
        result["reject_reason"] = (
            str(rejected_changes[0].get("reason") or "") if rejected_changes and proposal is not None else ""
        )
    return result

def apply_alice_selection_edits(translated_html: str, proposals: list[dict[str, Any]]) -> tuple[str, str, int]:
    """Atomically apply confirmed manual-selection edits with bounded paragraph merges."""
    normalized = [dict(item) for item in proposals if isinstance(item, dict)]
    if not normalized:
        return str(translated_html or ""), BeautifulSoup(str(translated_html or ""), "html.parser").get_text(separator="\n", strip=True), 0

    source_html = str(translated_html or "")
    soup = BeautifulSoup(source_html, "html.parser")
    nodes = _visible_nodes(soup)
    snapshot = prepare_target_snapshot(source_html)
    if len(nodes) != len(snapshot.target_slots):
        raise ValueError("Target DOM изменился: число slots не совпадает")
    slot_index = {str(slot["target_slot_id"]): index for index, slot in enumerate(snapshot.target_slots)}

    planned: list[tuple[int, dict[str, Any], str]] = []
    occupied: set[str] = set()
    for proposal in normalized:
        action = str(proposal.get("action") or "").strip().lower()
        if action not in _SELECTION_ACTIONS:
            raise ValueError("Некорректный Alice selection proposal")
        if not bool(proposal.get("safe_to_apply")):
            raise ValueError("Alice selection proposal не прошёл safe-to-apply gate")
        slot_id = str(proposal.get("target_slot_id") or "")
        if slot_id not in slot_index:
            raise ValueError("Выделенный target slot больше не существует")
        touched = {slot_id}
        next_slot_id = ""
        if action == "merge_next":
            next_slot_id = str(proposal.get("next_target_slot_id") or "")
            if next_slot_id not in slot_index or slot_index[next_slot_id] != slot_index[slot_id] + 1:
                raise ValueError("merge_next больше не указывает на соседний target slot")
            touched.add(next_slot_id)
        if occupied.intersection(touched):
            raise ValueError("Alice selection proposals перекрываются")
        occupied.update(touched)

        index = slot_index[slot_id]
        current = str(nodes[index])
        before = str(proposal.get("before_text") or "")
        edited = str(proposal.get("edited_text") or "").strip()
        if current != before:
            raise ValueError("Текст абзаца изменился после отправки в Alice")
        if not edited:
            raise ValueError("Alice вернула пустую правку")

        if action == "replace_fragment":
            selected = str(proposal.get("selected_text") or "")
            start = int(proposal.get("selection_start") or 0)
            end = int(proposal.get("selection_end") or 0)
            if start < 0 or end <= start or current[start:end] != selected:
                raise ValueError("Выделенный фрагмент больше не совпадает с текущим текстом")
        else:
            next_index = slot_index[next_slot_id]
            next_current = str(nodes[next_index])
            if next_current != str(proposal.get("next_before_text") or ""):
                raise ValueError("Следующий абзац изменился после отправки в Alice")
            current_start = int(proposal.get("selection_start") or 0)
            current_end = int(proposal.get("selection_end") or 0)
            next_start = int(proposal.get("next_selection_start") or 0)
            next_end = int(proposal.get("next_selection_end") or 0)
            if current_start != 0 or current_end != len(current) or next_start != 0 or next_end != len(next_current):
                raise ValueError("merge_next разрешён только для полностью выделенных соседних абзацев")
            current_parent = nodes[index].parent
            next_parent = nodes[next_index].parent
            if not isinstance(current_parent, Tag) or not isinstance(next_parent, Tag):
                raise ValueError("merge_next требует paragraph parents")
            if current_parent.name != "p" or next_parent.name != "p":
                raise ValueError("merge_next разрешён только между соседними <p>")
            sibling = current_parent.find_next_sibling()
            while sibling is not None and not isinstance(sibling, Tag):
                sibling = sibling.next_sibling
            if sibling is not next_parent:
                raise ValueError("merge_next paragraphs больше не соседние")
            if _single_visible_text_node(current_parent) is None or _single_visible_text_node(next_parent) is None:
                raise ValueError("merge_next не применяется к параграфам со вложенной разметкой")
        planned.append((index, proposal, current))

    for index, proposal, current in sorted(planned, key=lambda item: item[0], reverse=True):
        action = str(proposal.get("action") or "").strip().lower()
        edited = str(proposal.get("edited_text") or "").strip()
        if action == "replace_fragment":
            start = int(proposal["selection_start"])
            end = int(proposal["selection_end"])
            nodes[index].replace_with(current[:start] + edited + current[end:])
        else:
            next_index = slot_index[str(proposal.get("next_target_slot_id") or "")]
            next_parent = nodes[next_index].parent
            nodes[index].replace_with(edited)
            if isinstance(next_parent, Tag):
                next_parent.extract()

    rendered = str(soup)
    root = soup.body or soup
    plain_text = root.get_text(separator="\n", strip=True)
    return rendered, plain_text, len(planned)

def apply_alice_selection_edit(translated_html: str, proposal: dict[str, Any]) -> tuple[str, str, int]:
    """Backward-compatible wrapper for one confirmed selection proposal."""
    return apply_alice_selection_edits(translated_html, [proposal])

def _same_protected_tokens(before: str, after: str) -> tuple[bool, str]:
    if sorted(_NUMBER_RE.findall(before)) != sorted(_NUMBER_RE.findall(after)):
        return False, "numbers_changed"
    if sorted(_URL_RE.findall(before)) != sorted(_URL_RE.findall(after)):
        return False, "urls_changed"
    if len(_CJK_RE.findall(after)) > len(_CJK_RE.findall(before)):
        return False, "cjk_increased"
    return True, ""


def _glossary_preserved(before: str, after: str, locks: list[str]) -> tuple[bool, str]:
    before_folded = before.casefold()
    after_folded = after.casefold()
    for term in locks:
        folded = term.casefold()
        if folded in before_folded and folded not in after_folded:
            return False, term
    return True, ""


def _length_guard(before: str, after: str, *, merge: bool) -> bool:
    old = max(1, len(before.strip()))
    new = len(after.strip())
    if new <= 0:
        return False
    low = 0.45 if merge else 0.50
    high = 1.55 if merge else 1.65
    if not (old * low <= new <= old * high):
        return False
    return abs(new - old) <= max(500, int(old * 0.55))


def parse_alice_literary_response(raw_text: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate Alice edit proposals against exact slots and fail closed on identity/content drift."""
    parsed = json.loads(_clean_json(raw_text))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("changes"), list):
        raise ValueError("Alice худредактор должен вернуть JSON object с массивом changes.")
    slots_list = [dict(item) for item in payload.get("target_slots") or [] if isinstance(item, dict)]
    slots = {str(item.get("target_slot_id") or ""): item for item in slots_list}
    slot_order = [str(item.get("target_slot_id") or "") for item in slots_list]
    editable = {str(value) for value in payload.get("editable_slot_ids") or []}
    locks = [str(value) for value in payload.get("glossary_locks") or [] if str(value).strip()]
    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    claimed_slots: set[str] = set()

    for raw in parsed["changes"]:
        reason_reject = ""
        if not isinstance(raw, dict):
            rejected.append({"reason": "not_object"})
            continue
        action = str(raw.get("action") or "").strip().lower()
        slot_id = str(raw.get("target_slot_id") or "").strip()
        next_slot_id = str(raw.get("next_target_slot_id") or "").strip()
        edited_text = str(raw.get("edited_text") or "").strip()
        category = str(raw.get("category") or "").strip().upper()
        reason = str(raw.get("reason") or "").strip()
        try:
            confidence = float(raw.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = -1.0
        slot = slots.get(slot_id)
        if action not in ALICE_LITERARY_ACTIONS:
            reason_reject = "bad_action"
        elif slot is None or slot_id not in editable or not bool(slot.get("editable")):
            reason_reject = "slot_not_editable"
        elif category not in ALICE_LITERARY_CATEGORIES:
            reason_reject = "bad_category"
        elif not 0.0 <= confidence <= 1.0 or confidence < 0.72:
            reason_reject = "low_confidence"
        elif not reason or not edited_text:
            reason_reject = "missing_fields"

        before = str(slot.get("text") or "") if slot else ""
        combined_before = before
        if not reason_reject and action == "replace":
            next_slot_id = ""
            if edited_text == before.strip():
                reason_reject = "no_change"
        elif not reason_reject and action == "merge_next":
            if slot_id not in slot_order:
                reason_reject = "slot_missing"
            else:
                index = slot_order.index(slot_id)
                expected_next = slot_order[index + 1] if index + 1 < len(slot_order) else ""
                next_slot = slots.get(next_slot_id)
                if not next_slot_id or next_slot_id != expected_next or next_slot is None:
                    reason_reject = "next_slot_not_adjacent"
                elif str(slot.get("tag") or "").lower() != "p" or str(next_slot.get("tag") or "").lower() != "p":
                    reason_reject = "merge_requires_paragraphs"
                else:
                    combined_before = before + "\n" + str(next_slot.get("text") or "")

        if (
            not reason_reject
            and _LEGAL_LOCK_RE.search(combined_before)
            and category in {"STYLE_FLOW", "CALQUE"}
        ):
            reason_reject = "legal_slot_style_guard"
        if not reason_reject:
            protected_ok, protected_reason = _same_protected_tokens(combined_before, edited_text)
            if not protected_ok:
                reason_reject = protected_reason
        if not reason_reject:
            glossary_ok, missing_term = _glossary_preserved(combined_before, edited_text, locks)
            if not glossary_ok:
                reason_reject = f"glossary_removed:{missing_term}"
        if not reason_reject and not _length_guard(combined_before, edited_text, merge=action == "merge_next"):
            reason_reject = "length_guard"

        signature = (action, slot_id, next_slot_id)
        touched = {slot_id} | ({next_slot_id} if next_slot_id else set())
        if not reason_reject and (signature in seen or claimed_slots.intersection(touched)):
            reason_reject = "overlapping_change"

        if reason_reject:
            rejected.append({
                "reason": reason_reject,
                "action": action,
                "target_slot_id": slot_id,
                "next_target_slot_id": next_slot_id,
            })
            continue

        seen.add(signature)
        claimed_slots.update(touched)
        valid.append({
            "action": action,
            "target_slot_id": slot_id,
            "next_target_slot_id": next_slot_id,
            "before_text": before,
            "next_before_text": str(slots[next_slot_id].get("text") or "") if next_slot_id else "",
            "edited_text": edited_text,
            "category": category,
            "reason": reason,
            "confidence": confidence,
            "safe_to_apply": confidence >= 0.86,
        })
    return {"completed": True, "changes": valid, "rejected_changes": rejected}


def merge_alice_literary_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Deduplicate overlap-window proposals, preferring the highest-confidence exact action."""
    candidates: dict[tuple[str, str, str], dict[str, Any]] = {}
    rejected: list[dict[str, Any]] = []
    for result in results:
        rejected.extend([dict(item) for item in result.get("rejected_changes") or [] if isinstance(item, dict)])
        for item in result.get("changes") or []:
            if not isinstance(item, dict):
                continue
            key = (
                str(item.get("action") or ""),
                str(item.get("target_slot_id") or ""),
                str(item.get("next_target_slot_id") or ""),
            )
            current = candidates.get(key)
            if current is None or float(item.get("confidence") or 0.0) > float(current.get("confidence") or 0.0):
                candidates[key] = dict(item)
    ordered = sorted(candidates.values(), key=lambda item: (
        str(item.get("target_slot_id") or ""),
        str(item.get("next_target_slot_id") or ""),
    ))
    # Second overlap guard across window boundaries.
    final: list[dict[str, Any]] = []
    touched: set[str] = set()
    for item in sorted(ordered, key=lambda value: float(value.get("confidence") or 0.0), reverse=True):
        slots = {str(item.get("target_slot_id") or "")}
        if str(item.get("next_target_slot_id") or ""):
            slots.add(str(item.get("next_target_slot_id") or ""))
        if touched.intersection(slots):
            rejected.append({"reason": "cross_window_overlap", **{k: item.get(k) for k in ("action", "target_slot_id", "next_target_slot_id")}})
            continue
        touched.update(slots)
        final.append(item)
    final.sort(key=lambda item: str(item.get("target_slot_id") or ""))
    return {"completed": True, "changes": final, "rejected_changes": rejected}


def _single_visible_text_node(tag: Tag) -> NavigableString | None:
    nodes = [
        child
        for child in tag.descendants
        if isinstance(child, NavigableString)
        and not isinstance(child, Comment)
        and str(child).strip()
        and child.find_parent(["script", "style"]) is None
    ]
    if len(nodes) != 1:
        return None
    if any(isinstance(child, Tag) for child in tag.children):
        return None
    return nodes[0]


def apply_alice_literary_changes(translated_html: str, changes: list[dict[str, Any]]) -> tuple[str, str, int]:
    """Apply already-reviewed slot edits to the exact current XHTML, preserving DOM order and failing closed."""
    source_html = str(translated_html or "")
    soup = BeautifulSoup(source_html, "html.parser")
    nodes = _visible_nodes(soup)
    snapshot = prepare_target_snapshot(source_html)
    if len(nodes) != len(snapshot.target_slots):
        raise ValueError("Target DOM изменился: число slots не совпадает")
    slot_index = {str(slot["target_slot_id"]): index for index, slot in enumerate(snapshot.target_slots)}
    normalized: list[tuple[int, dict[str, Any]]] = []
    touched: set[int] = set()
    for raw in changes:
        if not isinstance(raw, dict) or not bool(raw.get("safe_to_apply", True)):
            continue
        action = str(raw.get("action") or "").lower()
        slot_id = str(raw.get("target_slot_id") or "")
        if action not in ALICE_LITERARY_ACTIONS or slot_id not in slot_index:
            raise ValueError("Alice proposal больше не соответствует текущей главе")
        index = slot_index[slot_id]
        if str(nodes[index]) != str(raw.get("before_text") or ""):
            raise ValueError(f"Slot {slot_id} изменился после Alice-проверки")
        indexes = {index}
        if action == "merge_next":
            next_id = str(raw.get("next_target_slot_id") or "")
            if next_id not in slot_index or slot_index[next_id] != index + 1:
                raise ValueError("merge_next больше не указывает на соседний slot")
            next_index = slot_index[next_id]
            if str(nodes[next_index]) != str(raw.get("next_before_text") or ""):
                raise ValueError(f"Slot {next_id} изменился после Alice-проверки")
            current_parent = nodes[index].parent
            next_parent = nodes[next_index].parent
            if not isinstance(current_parent, Tag) or not isinstance(next_parent, Tag):
                raise ValueError("merge_next требует DOM paragraph parents")
            if current_parent.name != "p" or next_parent.name != "p":
                raise ValueError("merge_next разрешён только между соседними <p>")
            sibling = current_parent.find_next_sibling()
            while sibling is not None and not isinstance(sibling, Tag):
                sibling = sibling.next_sibling
            if sibling is not next_parent:
                raise ValueError("merge_next paragraphs больше не соседние")
            if _single_visible_text_node(current_parent) is None or _single_visible_text_node(next_parent) is None:
                raise ValueError("merge_next не применяется к параграфам со вложенной разметкой")
            indexes.add(next_index)
        if touched.intersection(indexes):
            raise ValueError("Alice proposals перекрываются")
        touched.update(indexes)
        normalized.append((index, dict(raw)))

    applied = 0
    for index, item in sorted(normalized, key=lambda pair: pair[0], reverse=True):
        action = str(item.get("action") or "").lower()
        edited = str(item.get("edited_text") or "").strip()
        if not edited:
            raise ValueError("Alice proposal содержит пустой edited_text")
        node = nodes[index]
        if action == "replace":
            node.replace_with(edited)
        else:
            next_index = slot_index[str(item.get("next_target_slot_id") or "")]
            current_parent = node.parent
            next_parent = nodes[next_index].parent
            node.replace_with(edited)
            if isinstance(next_parent, Tag):
                next_parent.extract()
        applied += 1

    rendered = str(soup)
    root = soup.body or soup
    plain_text = root.get_text(separator="\n", strip=True)
    return rendered, plain_text, applied


class AliceLiteraryClient:
    """Synchronous QThread-friendly facade over bundled Alice Provider 0.9.0.

    A chapter uses one short-lived explicit dialog so its bounded windows share one
    physical websocket. The dialog is destroyed at the chapter boundary, preventing
    literary memory from leaking into the next chapter.
    """

    def __init__(
        self,
        *,
        stop_event: threading.Event | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self._stop_event = stop_event or threading.Event()
        self._log_fn = log_fn
        self._client = None
        self._dialog = None
        self.model_id = ALICE_PROVIDER_MODEL_ID

    @property
    def is_cancelled(self) -> bool:
        return self._stop_event.is_set()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _log(self, value: str) -> None:
        message = str(value)
        LOGGER.info(message)
        if callable(self._log_fn):
            try:
                self._log_fn(message)
            except Exception:
                pass

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        try:
            from full_cycle_app.integrations.alice_provider import AliceClient
        except Exception as exc:
            raise RuntimeError(
                "Alice Provider не загрузился. В R15.1.17 websockets 16.0 уже встроен; проверьте целостность hotfix/overlay."
            ) from exc
        self._client = AliceClient(max_sessions=1)
        return self._client


    def begin_chapter(self) -> None:
        if self.is_cancelled:
            raise OperationCancelledError("Alice literary edit cancelled by user")
        client = self._ensure_client()
        if self._dialog is not None:
            raise RuntimeError("Alice chapter dialog уже открыт")
        self._dialog = client.new_dialog()
        self._log("Alice dialog opened")

    def end_chapter(self) -> None:
        dialog = self._dialog
        self._dialog = None
        client = self._client
        if dialog is None or client is None:
            return
        try:
            get_worker_loop().run_until_complete(client.close_dialog(dialog))
            self._log("Alice dialog closed")
        except Exception as exc:
            self._log(f"Alice dialog close warning: {type(exc).__name__}: {exc}")

    def call(self, prompt: str, *, label: str = "[ALICE LITERARY]") -> str:
        if self.is_cancelled:
            raise OperationCancelledError("Alice literary edit cancelled by user")
        client = self._ensure_client()
        loop = get_worker_loop()

        from full_cycle_app.integrations.alice_provider import AliceIncompleteResponseError

        async def run_call(dialog_for_attempt) -> str:
            return await client.ask(str(prompt or ""), dialog=dialog_for_attempt, mode="Pro", preset="")

        last_incomplete: BaseException | None = None
        for attempt in range(2):
            if self.is_cancelled:
                raise OperationCancelledError("Alice literary edit cancelled by user")
            if attempt == 0:
                self._log(f"{label}: request sent; waiting for Alice response")
            else:
                self._log(f"{label}: retry 1/1 sent on fresh dialog; waiting for Alice response")
            try:
                text = str(loop.run_until_complete(run_call(self._dialog)) or "")
            except AliceIncompleteResponseError as exc:
                if self.is_cancelled:
                    raise OperationCancelledError("Alice literary edit cancelled by user")
                last_incomplete = exc
                message = str(exc)
                terminal_without_text = "terminal response without textual content" in message.lower()
                self._log(f"{label}: incomplete terminal response | {message}")
                if attempt == 0 and terminal_without_text:
                    old_dialog = self._dialog
                    if old_dialog is not None:
                        try:
                            loop.run_until_complete(client.close_dialog(old_dialog))
                        except Exception as close_exc:
                            self._log(
                                f"{label}: retry dialog close warning: "
                                f"{type(close_exc).__name__}: {close_exc}"
                            )
                        self._dialog = client.new_dialog()
                    self._log(
                        f"{label}: terminal-without-text; retrying once with a fresh Alice dialog"
                    )
                    continue
                raise RuntimeError(
                    "Alice завершила запрос без текстового ответа. "
                    "Повтор на новом dialog не помог; это upstream/protocol no-text response. "
                    "Попробуйте ещё раз позже или отправьте меньший фрагмент. "
                    f"Диагностика: {message}"
                ) from exc
            except Exception:
                if self.is_cancelled:
                    raise OperationCancelledError("Alice literary edit cancelled by user")
                raise

            if self.is_cancelled:
                raise OperationCancelledError("Alice literary edit cancelled by user")
            if not text.strip():
                raise RuntimeError("Alice вернула пустой ответ")
            self._log(f"{label}: response chars={len(text)}")
            return text

        if last_incomplete is not None:
            raise RuntimeError(
                "Alice завершила два запроса без текстового ответа; повтор исчерпан."
            ) from last_incomplete
        raise RuntimeError("Alice literary call завершился без результата")

    def close(self) -> None:
        self.end_chapter()
        client = self._client
        self._client = None
        if client is None:
            return
        try:
            get_worker_loop().run_until_complete(client.aclose())
        except Exception:
            pass


def alice_provider_status() -> dict[str, Any]:
    try:
        from full_cycle_app.integrations.alice_provider import __version__ as provider_version
        try:
            import websockets
            ws_source = "external"
        except Exception:
            from full_cycle_app._vendor import websockets
            ws_source = "bundled"
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    ws_version = str(getattr(websockets, "__version__", "unknown"))
    try:
        ws_major = int(ws_version.split(".", 1)[0])
    except (TypeError, ValueError):
        ws_major = 0
    if ws_major and not 14 <= ws_major < 17:
        return {
            "available": False,
            "error": f"websockets {ws_version} вне поддерживаемого диапазона >=14,<17",
            "provider_version": str(provider_version),
        }
    return {
        "available": True,
        "provider_version": str(provider_version),
        "websockets_version": ws_version,
        "websockets_source": ws_source,
        "model_id": ALICE_PROVIDER_MODEL_ID,
    }
