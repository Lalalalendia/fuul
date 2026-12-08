from __future__ import annotations

import re
import unicodedata

from bs4 import BeautifulSoup

from full_cycle_app.sources.parsers.site_profiles import ChapterTitleRules, SiteParserProfileStore


_TYPE_META = {
    "normal": {"icon": "", "label": "Обычная"},
    "sponsor_bonus": {"icon": "💰", "label": "За поддержку"},
    "bonus": {"icon": "🎁", "label": "Бонус"},
    "extra_update": {"icon": "➕", "label": "Доп. глава"},
    "side_story": {"icon": "📖", "label": "Side story"},
    "suspicious": {"icon": "⚠", "label": "Служебная?"},
}
_TYPE_PRIORITY = ("sponsor_bonus", "bonus", "extra_update", "side_story", "suspicious")

_RE_RU_CHAPTER_NUM = re.compile(r"(?i)\bглава\s*[._\-№#]*0*(\d+)\b")
_RE_EN_CHAPTER_NUM = re.compile(r"(?i)\b(?:chapter|ch)\s*[._\-№#]*0*(\d+)\b")
_RE_ZH_CHAPTER_NUM = re.compile(r"第\s*0*(\d+)\s*[章节回]\b")
_RE_RU_CHAPTER_START = re.compile(r"(?i)^\s*глава\b\s*(.*)$")
_RE_EN_CHAPTER_START = re.compile(r"(?i)^\s*(?:chapter|ch)\b\s*(.*)$")
_RE_CJK = re.compile(r"[\u3400-\u9fff]")

_RU_CARDINAL_UNITS = {
    "ноль": 0, "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
}
_RU_CARDINAL_TEENS = {
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
}
_RU_CARDINAL_TENS = {
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
    "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
}
_RU_CARDINAL_HUNDREDS = {
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
    "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
}
_RU_ORDINALS = {
    "первый": 1, "первая": 1, "первое": 1, "первую": 1, "первой": 1, "первого": 1,
    "второй": 2, "вторая": 2, "второе": 2, "вторую": 2, "второго": 2,
    "третий": 3, "третья": 3, "третье": 3, "третью": 3, "третьей": 3, "третьего": 3,
    "четвертый": 4, "четвертая": 4, "четвертое": 4, "четвертую": 4, "четвертой": 4,
    "пятый": 5, "пятая": 5, "пятое": 5, "пятую": 5, "пятой": 5,
    "шестой": 6, "шестая": 6, "шестое": 6, "шестую": 6, "шестого": 6,
    "седьмой": 7, "седьмая": 7, "седьмое": 7, "седьмую": 7, "седьмого": 7,
    "восьмой": 8, "восьмая": 8, "восьмое": 8, "восьмую": 8, "восьмого": 8,
    "девятый": 9, "девятая": 9, "девятое": 9, "девятую": 9, "девятого": 9,
    "десятый": 10, "десятая": 10, "десятое": 10, "десятую": 10,
    "одиннадцатый": 11, "одиннадцатая": 11, "двенадцатый": 12, "двенадцатая": 12,
    "тринадцатый": 13, "тринадцатая": 13, "четырнадцатый": 14, "четырнадцатая": 14,
    "пятнадцатый": 15, "пятнадцатая": 15, "шестнадцатый": 16, "шестнадцатая": 16,
    "семнадцатый": 17, "семнадцатая": 17, "восемнадцатый": 18, "восемнадцатая": 18,
    "девятнадцатый": 19, "девятнадцатая": 19,
    "двадцатый": 20, "двадцатая": 20, "тридцатый": 30, "тридцатая": 30,
    "сороковой": 40, "сороковая": 40, "пятидесятый": 50, "пятидесятая": 50,
    "шестидесятый": 60, "шестидесятая": 60, "семидесятый": 70, "семидесятая": 70,
    "восьмидесятый": 80, "восьмидесятая": 80, "девяностый": 90, "девяностая": 90,
}
_RU_THOUSANDS = {"тысяча", "тысячи", "тысяч"}


def normalize_chapter_title(value: str) -> str:
    # Нормализует Unicode, регистр и пробелы для устойчивого поиска маркеров в названиях глав.
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"\s+", " ", text).strip()


def _clean_title_shell(value: str) -> str:
    # Убирает markdown/BOM и одну внешнюю пару скобок перед разбором номера главы.
    text = unicodedata.normalize("NFKC", str(value or "")).lstrip("\ufeff\u200b\u200c\u200d\u2060")
    text = re.sub(r"^\s*#{1,6}\s*", "", text).strip()
    for left, right in (("【", "】"), ("[", "]"), ("(", ")"), ("「", "」"), ("『", "』"), ("《", "》"), ("〈", "〉"), ("{", "}")):
        if text.startswith(left) and text.endswith(right) and len(text) > 2:
            return text[1:-1].strip()
    return text


def _parse_russian_number_prefix(value: str) -> tuple[int | None, int]:
    # Разбирает числительное сразу после «Глава» и возвращает число с позицией конца использованного префикса.
    text = str(value or "")
    total = 0
    current = 0
    found = False
    consumed = 0
    for match in re.finditer(r"[А-Яа-яЁё]+", text):
        word = match.group(0).casefold().replace("ё", "е")
        if word in _RU_CARDINAL_HUNDREDS:
            current += _RU_CARDINAL_HUNDREDS[word]
        elif word in _RU_CARDINAL_TENS:
            current += _RU_CARDINAL_TENS[word]
        elif word in _RU_CARDINAL_TEENS:
            current += _RU_CARDINAL_TEENS[word]
        elif word in _RU_CARDINAL_UNITS:
            current += _RU_CARDINAL_UNITS[word]
        elif word in _RU_THOUSANDS:
            total += (current if current > 0 else 1) * 1000
            current = 0
        elif word in _RU_ORDINALS:
            current += _RU_ORDINALS[word]
            consumed = match.end()
            found = True
            return total + current, consumed
        elif found:
            break
        else:
            return None, 0
        consumed = match.end()
        found = True
    return (total + current, consumed) if found else (None, 0)


def extract_chapter_number_smart(title: str) -> int | None:
    # Извлекает цифровой/китайский/русский словесный номер главы по логике старого parser-а.
    text = _clean_title_shell(title)
    for pattern in (_RE_RU_CHAPTER_NUM, _RE_EN_CHAPTER_NUM, _RE_ZH_CHAPTER_NUM):
        match = pattern.search(text)
        if match:
            return int(match.group(1))
    match = re.search(r"(?i)\bглава\b\s*(.*)$", text)
    if not match:
        return None
    number, _end = _parse_russian_number_prefix(match.group(1))
    return number


def normalize_translated_chapter_title(title: str, *, expected_number: int | None = None) -> str:
    # Приводит «Глава четырнадцатая»/«Chapter 14» к «Глава 14» и при source-number исправляет ошибочный номер.
    text = _clean_title_shell(title)
    ru_match = _RE_RU_CHAPTER_START.match(text)
    en_match = _RE_EN_CHAPTER_START.match(text)
    match = ru_match or en_match
    if not match:
        return text
    rest = match.group(1) or ""
    digit = re.match(r"\s*[._\-№#]*0*(\d+)\b", rest)
    if digit:
        found = int(digit.group(1))
        tail = rest[digit.end():]
    else:
        found, end = _parse_russian_number_prefix(rest)
        if found is None:
            return text
        tail = rest[end:]
    number = int(expected_number or 0) if int(expected_number or 0) > 0 else int(found)
    tail = re.sub(r"^[\s.:：\-—–]+", "", tail).strip()
    return f"Глава {number}. {tail}" if tail else f"Глава {number}"


def extract_translated_title_from_html(html_text: str, fallback_text: str = "") -> str:
    # Извлекает heading либо первую похожую на заголовок строку/абзац перевода, не используя случайный body-текст.
    text = str(html_text or "").strip()
    candidates: list[str] = []
    if text:
        soup = BeautifulSoup(text, "lxml")
        root = soup.body or soup
        heading = root.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        if heading is not None:
            value = " ".join(heading.stripped_strings).strip()
            if value:
                return value
        candidates.extend(line.strip() for line in root.get_text("\n").splitlines()[:8] if line.strip())
    if fallback_text:
        candidates.extend(line.strip() for line in str(fallback_text).splitlines()[:8] if line.strip())
    for candidate in candidates:
        if re.match(r"(?i)^\s*(?:глава|chapter|ch)\b", candidate) and extract_chapter_number_smart(candidate) is not None:
            return candidate
    return ""


def editor_chapter_title(
    chapter_index: int,
    source_title: str,
    translated_html: str = "",
    translated_text: str = "",
) -> str:
    # Возвращает русское название для редактора, используя перевод и source-number как безопасный авторитет номера.
    raw = extract_translated_title_from_html(translated_html, translated_text)
    source_number = extract_chapter_number_smart(source_title)
    if raw:
        normalized = normalize_translated_chapter_title(raw, expected_number=source_number)
        if normalized and not _RE_CJK.search(normalized):
            return normalized
    source_clean = _clean_title_shell(source_title)
    if source_clean and not _RE_CJK.search(source_clean):
        return normalize_translated_chapter_title(source_clean, expected_number=source_number)
    fallback = int(source_number or 0) or int(chapter_index or 0)
    return f"Глава {fallback}" if fallback > 0 else "Глава"

def strip_leading_translated_title(text: str, title: str) -> str:
    # Убирает совпадающий первый heading только из QC/plain snapshot, не изменяя сохранённый перевод.
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    target = normalize_chapter_title(title)
    if not target:
        return raw
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if normalize_chapter_title(line) == target:
            del lines[index]
        break
    return "\n".join(lines).strip()


def _duplicate_title_key(value: str) -> str:
    # Сравнивает заголовки без различий в регистре, пробелах и пунктуации.
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("ё", "е")
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def remove_duplicate_leading_translated_title_html(html_text: str) -> tuple[str, str, bool]:
    # Удаляет первый body-блок, если он дублирует HTML-heading главы с отличиями только в пунктуации.
    original = str(html_text or "")
    if not original.strip():
        return original, "", False
    soup = BeautifulSoup(original, "html.parser")
    root = soup.body or soup
    heading = root.find(["h1", "h2", "h3", "h4", "h5", "h6"])
    if heading is None:
        return original, root.get_text(separator="\n", strip=True), False
    title_key = _duplicate_title_key(" ".join(heading.stripped_strings))
    if not title_key:
        return original, root.get_text(separator="\n", strip=True), False
    candidate = None
    for node in heading.find_all_next(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote"]):
        if heading in node.parents:
            continue
        text = " ".join(node.stripped_strings).strip()
        if not text:
            continue
        candidate = node
        break
    if candidate is None or _duplicate_title_key(" ".join(candidate.stripped_strings)) != title_key:
        return original, root.get_text(separator="\n", strip=True), False
    candidate.decompose()
    rendered = str(soup)
    rendered_root = soup.body or soup
    return rendered, rendered_root.get_text(separator="\n", strip=True), True


def classify_chapter_title(title: str, rules: ChapterTitleRules | None = None) -> dict:
    # Классифицирует одно название по редактируемым source/target маркерам и отмечает совпадения внутри скобок.
    active_rules = (rules or SiteParserProfileStore().load_title_rules()).normalized()
    original = str(title or "").strip()
    normalized = normalize_chapter_title(original)
    if not active_rules.enabled or not normalized:
        return _classification_payload("normal", original, [], [])
    bracketed = _extract_bracketed_segments(normalized, active_rules.bracket_pairs)
    matches_by_type: dict[str, list[dict]] = {}
    for category in _TYPE_PRIORITY:
        markers = active_rules.categories.get(category, {})
        found: list[dict] = []
        for language in ("source", "target"):
            for marker in markers.get(language, []):
                normalized_marker = normalize_chapter_title(marker)
                if not normalized_marker or normalized_marker not in normalized:
                    continue
                found.append({
                    "marker": str(marker),
                    "language": language,
                    "in_brackets": any(normalized_marker in segment for segment in bracketed),
                })
        if found:
            matches_by_type[category] = found
    category = next((name for name in _TYPE_PRIORITY if matches_by_type.get(name)), "normal")
    matches = matches_by_type.get(category, [])
    return _classification_payload(category, original, matches, bracketed)


def classify_chapter_title_pair(source_title: str, translated_title: str, rules: ChapterTitleRules | None = None) -> dict:
    # Сравнивает тип особой главы в оригинальном и переведённом заголовках и фиксирует потерю/добавление маркера.
    active_rules = (rules or SiteParserProfileStore().load_title_rules()).normalized()
    source = classify_chapter_title(source_title, active_rules)
    target = classify_chapter_title(translated_title, active_rules) if str(translated_title or "").strip() else _classification_payload("normal", "", [], [])
    source_type = source["category"]
    target_type = target["category"]
    if not str(translated_title or "").strip():
        consistency = "target_unavailable" if source_type != "normal" else "normal"
    elif source_type == "normal" and target_type == "normal":
        consistency = "normal"
    elif source_type == target_type:
        consistency = "confirmed"
    elif source_type != "normal" and target_type == "normal":
        consistency = "marker_lost"
    elif source_type == "normal" and target_type != "normal":
        consistency = "marker_added"
    else:
        consistency = "type_changed"
    effective_type = source_type if source_type != "normal" else target_type
    issue_code = {
        "marker_lost": "SPECIAL_CHAPTER_MARKER_LOST",
        "marker_added": "SPECIAL_CHAPTER_MARKER_ADDED",
        "type_changed": "SPECIAL_CHAPTER_TYPE_CHANGED",
    }.get(consistency, "")
    return {
        "source": source,
        "target": target,
        "consistency": consistency,
        "issue_code": issue_code,
        "effective_category": effective_type,
        "display": format_chapter_title_type(effective_type, warning=bool(issue_code)),
    }


def format_chapter_title_type(category: str, *, warning: bool = False) -> str:
    # Форматирует короткую подпись типа главы для таблиц редактора и publish diagnostics.
    meta = _TYPE_META.get(str(category or "normal"), _TYPE_META["normal"])
    prefix = "⚠ " if warning else ""
    icon = f"{meta['icon']} " if meta["icon"] else ""
    return f"{prefix}{icon}{meta['label']}".strip()


def format_chapter_title_tooltip(result: dict) -> str:
    # Формирует диагностический tooltip с source/target классификацией и конкретными сработавшими маркерами.
    source = dict(result.get("source") or {})
    target = dict(result.get("target") or {})
    lines = [f"Источник: {format_chapter_title_type(source.get('category', 'normal'))}"]
    source_matches = _format_matches(source.get("matches") or [])
    if source_matches:
        lines.append(f"Совпадения source: {source_matches}")
    if str(target.get("title") or "").strip():
        lines.append(f"Перевод: {format_chapter_title_type(target.get('category', 'normal'))}")
        target_matches = _format_matches(target.get("matches") or [])
        if target_matches:
            lines.append(f"Совпадения target: {target_matches}")
    consistency = str(result.get("consistency") or "normal")
    message = {
        "confirmed": "Маркер особой главы подтверждён на обоих языках.",
        "marker_lost": "Маркер есть в source, но не найден в переведённом заголовке.",
        "marker_added": "Маркер появился только в переведённом заголовке.",
        "type_changed": "Source и перевод классифицированы как разные типы особой главы.",
        "target_unavailable": "Переведённый heading не удалось извлечь; показан тип source-заголовка.",
    }.get(consistency)
    issue_code = str(result.get("issue_code") or "").strip()
    if message:
        lines.append(message)
    if issue_code:
        lines.append(f"Диагностика: {issue_code}")
    return "\n".join(lines)


def _classification_payload(category: str, title: str, matches: list[dict], bracketed: list[str]) -> dict:
    # Собирает единый словарь результата, чтобы UI и publisher не дублировали метаданные типов.
    meta = _TYPE_META.get(category, _TYPE_META["normal"])
    return {
        "category": category,
        "icon": meta["icon"],
        "label": meta["label"],
        "title": str(title or ""),
        "matches": [dict(item) for item in matches],
        "bracketed_segments": list(bracketed),
        "confidence": "high" if any(bool(item.get("in_brackets")) for item in matches) else "medium" if matches else "none",
    }


def _extract_bracketed_segments(text: str, pairs: list[str]) -> list[str]:
    # Извлекает текст внутри настроенных пар скобок/кавычек для усиления диагностической уверенности.
    result: list[str] = []
    for pair in pairs:
        chars = list(str(pair or ""))
        if len(chars) != 2:
            continue
        left, right = chars
        if left == right:
            pattern = re.escape(left) + r"([^" + re.escape(right) + r"]+)" + re.escape(right)
        else:
            pattern = re.escape(left) + r"(.*?)" + re.escape(right)
        for match in re.finditer(pattern, text):
            segment = str(match.group(1) or "").strip()
            if segment:
                result.append(segment)
    return result


def _format_matches(matches: list[dict]) -> str:
    # Форматирует сработавшие маркеры без дублей и помечает те, что находились внутри скобок.
    values: list[str] = []
    for match in matches:
        marker = str(match.get("marker") or "").strip()
        if not marker:
            continue
        label = f"{marker} (в скобках)" if match.get("in_brackets") else marker
        if label not in values:
            values.append(label)
    return ", ".join(values)
