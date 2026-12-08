from __future__ import annotations

import unicodedata


def _normalized_title_line(value: str) -> str:
    # Нормализует одну строку заголовка для безопасного exact-сравнения с началом текста главы.
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def _deduplicate_leading_title(title: str, body: str) -> str:
    # Удаляет только точный повтор заголовка первой непустой строкой, не трогая похожий обычный текст.
    text = str(body or "")
    if not title or not text:
        return text
    lines = text.splitlines()
    first_nonempty = next((index for index, line in enumerate(lines) if line.strip()), None)
    if first_nonempty is None:
        return text
    if _normalized_title_line(lines[first_nonempty]) != _normalized_title_line(title):
        return text
    del lines[first_nonempty]
    while first_nonempty < len(lines) and not lines[first_nonempty].strip():
        del lines[first_nonempty]
    return "\n".join(lines).strip()


def unpack_page(block: str) -> dict:
    # Разбирает один legacy block в отдельные title/body/error без изменения existing parser.
    raw = str(block or "")
    first_newline = raw.find("\n")
    header = raw[:first_newline].strip() if first_newline >= 0 else raw.strip()
    body = raw[first_newline + 1:] if first_newline >= 0 else ""
    body = body.lstrip("\r\n").rstrip()
    title = header[4:-4].strip() if header.startswith("=== ") and header.endswith(" ===") else ""
    prefix = "[ОШИБКА СКАЧИВАНИЯ:"
    is_error = body.startswith(prefix) and body.endswith("]")
    error = body[len(prefix):-1].strip() if is_error else ""
    clean_body = "" if is_error else _deduplicate_leading_title(title, body)
    return {"title": title, "text": clean_body, "status": "error" if is_error else "saved", "error": error}


def map_parse_pages_to_toc(entries: list[dict], pages: list[str]) -> list[dict]:
    # Сопоставляет legacy pages с исходным TOC по порядку и точному заголовку для записи отдельных глав в БД.
    toc = sorted((dict(entry) for entry in entries), key=lambda item: int(item.get("chapter_index") or 0))
    out: list[dict] = []
    cursor = 0
    for page in pages:
        parsed = unpack_page(page)
        title = str(parsed["title"] or "").strip()
        match_index = -1
        for idx in range(cursor, len(toc)):
            if str(toc[idx].get("chapter_title") or "").strip() == title:
                match_index = idx
                break
        if match_index < 0:
            raise RuntimeError(f"Не удалось сопоставить собранную главу с TOC: {title!r}")
        entry = toc[match_index]
        cursor = match_index + 1
        out.append(
            {
                "chapter_index": int(entry.get("chapter_index") or 0),
                "chapter_title": str(entry.get("chapter_title") or ""),
                "chapter_url": str(entry.get("chapter_url") or ""),
                "source_text": str(parsed["text"] or ""),
                "parse_status": str(parsed["status"] or "saved"),
                "parse_error": str(parsed["error"] or ""),
            }
        )
    return out
