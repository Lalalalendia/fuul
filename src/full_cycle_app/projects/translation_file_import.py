"""Prepare user-supplied completed translations for the normal Rulate publish pipeline.

This module never performs network calls and never translates source text. It keeps
chapter numbering explicit so a partial book (e.g. chapters 301-350) stays aligned.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from full_cycle_app.publishing.content import text_to_html
from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart
from full_cycle_app.sources.importers.files import inspect_epub_chapters, load_epub_chapters
from full_cycle_app.sources.importers.n21_documents import convert_document_to_text


class TranslationFileImportError(ValueError):
    pass


def suggested_translation_chapter_index(title: str, fallback: int) -> int:
    """A chapter's explicit number outranks the file position; never guess from prose."""
    heading = str(title or '').strip()
    parsed = extract_chapter_number_smart(heading)
    if parsed is not None and parsed > 0:
        return parsed
    # Numbered files like `0032. Some title.txt` are a common off-line export.
    match = re.match(r'^\s*0*(\d{1,6})\s*[.)_\- ]', heading)
    if match and int(match.group(1)) > 0:
        return int(match.group(1))
    return max(1, int(fallback))


def make_translation_candidate(*, title: str, body: str, ordinal: int, origin: str) -> dict[str, Any]:
    body_text = str(body or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not body_text:
        raise TranslationFileImportError(f'Пустой перевод: {title or origin}')
    clean_title = str(title or '').strip() or f'Глава {int(ordinal)}'
    return {
        'candidate_id': int(ordinal),
        'chapter_index': suggested_translation_chapter_index(clean_title, ordinal),
        'chapter_title': clean_title,
        'translated_text': body_text,
        'translated_html': text_to_html(body_text),
        'origin': str(origin),
        'chars': len(body_text),
    }


def _natural_file_key(path: Path) -> list[object]:
    return [int(value) if value.isdigit() else value.casefold() for value in re.split(r'(\d+)', path.name)]


def load_translation_epub(epub_path: str | Path) -> list[dict[str, Any]]:
    path = Path(epub_path)
    chapters = inspect_epub_chapters(path)
    if not chapters:
        raise TranslationFileImportError(f'Не найдены главы в EPUB: {path.name}')
    loaded = load_epub_chapters(path, [item.internal_path for item in chapters])
    result: list[dict[str, Any]] = []
    for ordinal, row in enumerate(loaded, start=1):
        body = str(row.get('source_text') or '').strip()
        if not body:
            continue
        title = str(row.get('chapter_title') or f'Глава {ordinal}')
        result.append(make_translation_candidate(
            title=title, body=body, ordinal=ordinal,
            origin=f'{path.name} / {row.get("internal_path") or ordinal}',
        ))
    if not result:
        raise TranslationFileImportError(f'Нет непустых глав в EPUB: {path.name}')
    return result


def load_translation_documents_as_chapters(paths: list[str | Path]) -> list[dict[str, Any]]:
    """When several documents are selected, each one is exactly one chapter."""
    files = sorted((Path(path) for path in paths), key=_natural_file_key)
    result: list[dict[str, Any]] = []
    for ordinal, path in enumerate(files, start=1):
        if path.suffix.lower() == '.epub':
            raise TranslationFileImportError('Несколько EPUB не объединяются. Выберите один EPUB или отдельные TXT/DOCX.')
        converted = convert_document_to_text(path)
        body = str(converted.text or '').strip()
        title = path.stem.replace('_', ' ').strip() or f'Глава {ordinal}'
        # If the first text line already is this chapter's heading, do not publish it twice.
        lines = body.splitlines()
        if lines and len(lines) > 1 and extract_chapter_number_smart(lines[0]) == suggested_translation_chapter_index(title, ordinal):
            body = '\n'.join(lines[1:]).strip()
            if not body:
                raise TranslationFileImportError(f'Нет текста после заголовка: {path.name}')
        result.append(make_translation_candidate(title=title, body=body, ordinal=ordinal, origin=path.name))
    return result


def import_translations_as_html(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the user-approved heading as a real HTML heading for the normal uploader.

    Existing prepare_chapter_for_publish() removes that heading and publishes it
    as the Rulate title. The translated_text remains body-only for QC/export.
    """
    from html import escape
    translated: list[dict[str, Any]] = []
    for item in items:
        index = int(item.get('chapter_index') or 0)
        if index <= 0:
            raise TranslationFileImportError('Номер главы должен быть больше нуля')
        title = str(item.get('chapter_title') or '').strip() or f'Глава {index}'
        body = str(item.get('translated_text') or '').strip()
        if not body:
            raise TranslationFileImportError(f'Пустой перевод главы #{index}')
        translated.append({
            'chapter_index': index,
            'chapter_title': title,
            'translated_text': body,
            'translated_html': f'<h2>{escape(title)}</h2>\n{text_to_html(body)}',
            'on_conflict': str(item.get('on_conflict') or 'skip'),
            'expected_translation_hash': str(item.get('expected_translation_hash') or ''),
        })
    return translated


def imported_translation_source_identity(database_path: str | Path, project_id: int) -> dict[str, str]:
    """Stable local-only source per Rulate project, independent of selected files."""
    pid = int(project_id or 0)
    if pid <= 0:
        raise TranslationFileImportError('Некорректный проект')
    base = Path(database_path).resolve().parent / 'imported_translations'
    return {
        'domain': 'file',
        'external_book_id': f'prepared-translations-project-{pid}',
        'source_url': (base / f'project_{pid}.txt').as_uri(),
        'display_title': 'Готовые переводы',
    }


def ensure_imported_translation_source(store, project_id: int, source_database_path: str | Path) -> int:
    from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
    # Один стабильный synthetic source на проект; не создаём новый при каждом импорте.

    pid = int(project_id or 0)
    identity = imported_translation_source_identity(source_database_path, pid)
    for source in store.list_sources(pid):
        if (
            str(source.get('domain') or '') == identity['domain']
            and str(source.get('external_book_id') or '') == identity['external_book_id']
            and int(source.get('id') or 0) > 0
        ):
            # Imported text sources have no remote TOC to poll.
            store.set_source_auto_check(int(source['id']), False)
            return int(source['id'])
    db = ChineseProjectsDatabase(source_database_path)
    try:
        book = db.find_book_by_source(identity['domain'], identity['external_book_id'])
        if book is None:
            book_id = db.create_book(
                cn_title=f"Импортированные переводы проекта #{pid}",
                ru_title=str((store.get_project(pid) or {}).get('title_ru') or ''),
                chapter_count=0,
                notes='Локальный источник готовых переводов без оригинальных текстов',
            )
        else:
            book_id = int(book['id'])
        db.add_or_update_source(
            book_id=book_id, domain=identity['domain'],
            book_url=identity['source_url'], external_book_id=identity['external_book_id'],
            chapter_count=0, is_primary=False,
        )
    finally:
        db.close()
    project_source_id = store.add_or_update_source(
        project_id=pid, source_book_id=book_id,
        source_url=identity['source_url'], domain=identity['domain'],
        external_book_id=identity['external_book_id'], toc_count=0,
    )
    store.set_source_auto_check(project_source_id, False)
    return project_source_id

