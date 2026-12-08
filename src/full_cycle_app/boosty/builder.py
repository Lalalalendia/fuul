from __future__ import annotations

from datetime import datetime, timedelta
from html import unescape
import re
from typing import Iterable

from bs4 import BeautifulSoup

from full_cycle_app.publishing.content import extract_title_and_body
from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart

from .models import BoostyChapterBlock, BoostyPlannedPost

DEFAULT_POST_CHAR_LIMIT = 90_000
CHAPTER_TITLE_BODY_SEPARATOR = "\n\n"
CHAPTER_BLOCK_SEPARATOR = "\n\n\n"


def _html_to_plain_text(value: str) -> str:
    """Keep paragraph breaks, but never split lines around inline <em>/<strong>.

    BeautifulSoup.get_text("\n") inserts a newline between every text node,
    including inline formatting, which mangles chapter dialogue and punctuation.
    """
    html = str(value or "").strip()
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select("script, style, noscript"):
        node.decompose()
    for node in list(soup.find_all("br")):
        node.replace_with("\n")
    for node in list(soup.find_all((
        "p", "div", "section", "article", "blockquote", "ul", "ol", "li",
        "h1", "h2", "h3", "h4", "h5", "h6", "pre", "tr",
    ))):
        node.insert_before("\n\n")
        node.insert_after("\n\n")
    text = unescape(soup.get_text("", strip=False))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.strip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _plain_text_title_and_body(chapter_index: int, translated_text: str) -> tuple[str, str] | None:
    """Extract the common translated-text shape without parsing HTML.

    Translation rows normally persist both ``translated_html`` and a plain-text
    mirror whose first non-empty line is the Russian chapter title. Boosty only
    needs plain text, so parsing the full HTML tree for every chapter made large
    books needlessly expensive. Keep the HTML path as a correctness fallback for
    unusual/legacy rows whose text does not carry a recognizable chapter title.
    """
    normalized = str(translated_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return None
    lines = normalized.split("\n")
    first_index = next((index for index, line in enumerate(lines) if line.strip()), None)
    if first_index is None:
        return None
    title = lines[first_index].strip()
    if extract_chapter_number_smart(title) is None:
        return None
    body = "\n".join(lines[first_index + 1 :]).strip()
    if not body:
        return None
    return title or f"Глава {int(chapter_index or 0)}", body


def build_chapter_block(row: dict, *, project_source_id: int) -> BoostyChapterBlock:
    chapter_index = int(row.get("chapter_index") or 0)
    if chapter_index <= 0:
        raise ValueError("Некорректный номер главы")

    translated_text = str(row.get("translated_text") or "")
    translated_html = str(row.get("translated_html") or "")
    if not translated_text.strip() and not translated_html.strip():
        raise ValueError(f"Глава #{chapter_index} не содержит перевода")

    plain = _plain_text_title_and_body(chapter_index, translated_text)
    if plain is not None:
        title, body = plain
        # A few old DB mirrors have all paragraphs flattened into one long line,
        # although translated_html still contains the real <p>/<br> structure.
        # Prefer HTML structure only when the normalized *characters are identical*;
        # never silently replace the book text with a divergent HTML payload.
        markup = translated_html.lower()
        if (translated_html.strip()
                and (markup.count("<p") + markup.count("<br")) > body.count("\n") + 1):
            _html_title, candidate_html = extract_title_and_body(
                chapter_index, translated_html, translated_text
            )
            html_body = _html_to_plain_text(candidate_html)
            if (html_body.count("\n") > body.count("\n")
                    and re.sub(r"\s+", "", html_body) == re.sub(r"\s+", "", body)):
                body = html_body
    else:
        title, body_html = extract_title_and_body(chapter_index, translated_html, translated_text)
        title = str(title or f"Глава {chapter_index}").strip() or f"Глава {chapter_index}"
        body = _html_to_plain_text(body_html)

    # Fallback for unusual translation payloads where HTML extraction produced no body.
    if not body:
        lines = [line.rstrip() for line in translated_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        while lines and not lines[0].strip():
            lines.pop(0)
        if lines and lines[0].strip() == title:
            lines.pop(0)
        body = "\n".join(lines).strip()

    if not body:
        raise ValueError(f"После отделения заголовка глава #{chapter_index} оказалась пустой")

    text = f"{title}{CHAPTER_TITLE_BODY_SEPARATOR}{body}"
    return BoostyChapterBlock(
        project_source_id=int(project_source_id),
        chapter_index=chapter_index,
        title=title,
        body=body,
        text=text,
    )


def pack_chapters(
    rows: Iterable[dict],
    *,
    project_source_id: int,
    char_limit: int = DEFAULT_POST_CHAR_LIMIT,
    max_chapters_per_part: int | None = None,
) -> list[tuple[BoostyChapterBlock, ...]]:
    limit = int(char_limit or 0)
    if limit <= 0:
        raise ValueError("Лимит символов должен быть больше нуля")
    if max_chapters_per_part is not None and int(max_chapters_per_part) <= 0:
        raise ValueError("Глав в части должно быть больше нуля")

    blocks = [build_chapter_block(row, project_source_id=project_source_id) for row in rows]
    blocks.sort(key=lambda item: item.chapter_index)
    if not blocks:
        return []

    packed: list[tuple[BoostyChapterBlock, ...]] = []
    current: list[BoostyChapterBlock] = []
    current_len = 0

    for block in blocks:
        block_len = block.char_count
        if block_len > limit:
            # By project invariant this should never happen, but fail loudly rather than silently cut a chapter.
            raise ValueError(
                f"Глава #{block.chapter_index} содержит {block_len} символов и не помещается в лимит {limit}"
            )

        added_len = block_len if not current else len(CHAPTER_BLOCK_SEPARATOR) + block_len
        if current and (current_len + added_len > limit or
                        (max_chapters_per_part is not None and len(current) >= max_chapters_per_part)):
            packed.append(tuple(current))
            current = [block]
            current_len = block_len
            continue

        current.append(block)
        current_len += added_len

    if current:
        packed.append(tuple(current))
    return packed


def build_post_plan(
    *,
    project_id: int,
    account_id: int,
    project_source_id: int,
    book_title: str,
    chapter_rows: Iterable[dict],
    first_part_number: int,
    first_publish_at: datetime,
    interval_days: int,
    access_mode: str = "subscribers",
    subscription_level_id: int | None = None,
    char_limit: int = DEFAULT_POST_CHAR_LIMIT,
    max_chapters_per_part: int | None = None,
) -> list[BoostyPlannedPost]:
    clean_title = str(book_title or "").strip()
    if not clean_title:
        raise ValueError("У проекта отсутствует русское название")
    part_start = int(first_part_number or 0)
    if part_start <= 0:
        raise ValueError("Номер первой части должен быть больше нуля")
    interval = int(interval_days or 0)
    if interval <= 0:
        raise ValueError("Интервал публикации должен быть не меньше одного дня")
    if not isinstance(first_publish_at, datetime):
        raise TypeError("first_publish_at должен быть datetime")

    packed = pack_chapters(
        chapter_rows,
        project_source_id=project_source_id,
        char_limit=char_limit,
        max_chapters_per_part=max_chapters_per_part,
    )
    result: list[BoostyPlannedPost] = []
    for offset, chapters in enumerate(packed):
        part_number = part_start + offset
        body_text = CHAPTER_BLOCK_SEPARATOR.join(chapter.text for chapter in chapters)
        result.append(
            BoostyPlannedPost(
                project_id=int(project_id),
                account_id=int(account_id),
                project_source_id=int(project_source_id),
                part_number=part_number,
                title=f"{clean_title}({part_number})",
                first_chapter_index=chapters[0].chapter_index,
                last_chapter_index=chapters[-1].chapter_index,
                body_text=body_text,
                char_count=len(body_text),
                scheduled_at=first_publish_at + timedelta(days=interval * offset),
                access_mode=str(access_mode or "subscribers"),
                subscription_level_id=(int(subscription_level_id) if subscription_level_id else None),
                chapters=chapters,
            )
        )
    return result
