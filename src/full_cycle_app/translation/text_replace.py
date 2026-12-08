from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup
from bs4.element import NavigableString


@dataclass(frozen=True, slots=True)
class TextReplaceOptions:
    search: str
    replacement: str = ""
    case_sensitive: bool = False
    whole_word: bool = False
    regex: bool = False


def compile_search_pattern(options: TextReplaceOptions) -> re.Pattern[str]:
    # Компилирует единый Unicode-pattern для поиска и массовой замены в переводах.
    needle = str(options.search or "")
    if not needle:
        raise ValueError("Строка поиска пуста")
    body = needle if options.regex else re.escape(needle)
    if options.whole_word:
        body = rf"(?<!\w)(?:{body})(?!\w)"
    flags = 0 if options.case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(body, flags)
    except re.error as exc:
        raise ValueError(f"Некорректное регулярное выражение: {exc}") from exc
    if pattern.search("") is not None:
        raise ValueError("Поисковое выражение не должно совпадать с пустой строкой")
    return pattern


def count_text_matches(text: str, options: TextReplaceOptions) -> int:
    # Считает совпадения в plain-text без изменения содержимого.
    pattern = compile_search_pattern(options)
    return sum(1 for _ in pattern.finditer(str(text or "")))


def replace_visible_html_text(html: str, options: TextReplaceOptions) -> tuple[str, str, int]:
    # Заменяет только видимые text nodes HTML, не затрагивая теги, атрибуты, script и style.
    pattern = compile_search_pattern(options)
    soup = BeautifulSoup(str(html or ""), "html.parser")
    replacements = 0
    for node in list(soup.find_all(string=True)):
        if not isinstance(node, NavigableString):
            continue
        parent_name = str(getattr(getattr(node, "parent", None), "name", "") or "").lower()
        if parent_name in {"script", "style", "noscript"}:
            continue
        source = str(node)
        try:
            if options.regex:
                replaced, count = pattern.subn(str(options.replacement or ""), source)
            else:
                replaced, count = pattern.subn(lambda _match: str(options.replacement or ""), source)
        except re.error as exc:
            raise ValueError(f"Некорректная строка замены: {exc}") from exc
        if count:
            node.replace_with(replaced)
            replacements += count
    rendered = str(soup)
    body = soup.body or soup
    plain_text = body.get_text(separator="\n", strip=True)
    return rendered, plain_text, replacements
