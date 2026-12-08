"""JSON catalog export without credentials or writes to either source catalog.

Stream one book at a time, including its table-of-contents and sources, so a
large collection of discovered titles doesn't become one enormous Python list.
Writes to a temporary file and atomically replaces the explicitly chosen .json.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Iterable

from .portfolio import load_book_portfolio, load_china_book_details

_BOOK = ('cn_title', 'ru_title', 'en_title', 'chapter_count', 'rulate_url',
         'rulate_status', 'notes', 'created_at', 'updated_at', 'last_checked_at')
_SOURCE = ('domain', 'book_url', 'external_book_id', 'chapter_count',
           'is_primary', 'last_scan_status')
_TOC = ('chapter_index', 'chapter_title', 'chapter_url', 'source_url')
_TAG = ('raw_value', 'lang', 'cn_value', 'en_value', 'ru_value')


def export_book_catalog_json(
    data_dir: Path | str,
    destination: Path | str,
    *,
    external_china_db: Path | str | None = None,
    keys: Iterable[str] | None = None,
) -> int:
    """Export all found books or a visible subset, without account secrets.

    Legacy Rulate-only projects appear too.  An external catalog that vanished
    since the UI read fails closed instead of silently exporting incomplete data.
    """
    target = Path(destination)
    if target.suffix.lower() != '.json' or not target.parent.is_dir():
        raise ValueError('Choose a .json file in an existing directory')
    if external_china_db is not None and not Path(external_china_db).is_file():
        raise ValueError('The selected external China Manager database is unavailable')
    snap = load_book_portfolio(data_dir, external_china_db=external_china_db)
    if external_china_db is not None and any('external' in w.lower() for w in snap.warnings):
        raise ValueError('The external China Manager database is unavailable')
    selected_keys = None if keys is None else set(keys)
    found = {str(book['key']) for book in snap.books}
    if selected_keys is not None and not selected_keys.issubset(found):
        raise ValueError('Catalog changed; refresh before exporting the selection')
    stream_rows = (book for book in snap.books if selected_keys is None or book['key'] in selected_keys)
    tmp_name: str | None = None
    count = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', newline='\n', dir=target.parent,
            prefix=f'.{target.stem}.', suffix='.partial', delete=False,
        ) as out:
            tmp_name = out.name
            os.chmod(tmp_name, 0o600)
            out.write('{\n  "format": "full_cycle_book_catalog_v1",\n')
            out.write('  "generated_at": ')
            json.dump(datetime.now(timezone.utc).isoformat(), out)
            out.write(',\n  "books": [\n')
            for book in stream_rows:
                record = {
                    'key': book['key'],
                    'project_id': int(book['project_id']),
                    'catalog': book['catalog'] or None,
                    'catalog_book_id': int(book['china_book_id']),
                    'title': book['title'],
                    'funnel_stage': book['funnel_stage'],
                    'rulate_id': int(book['rulate_id']),
                    'rulate_status': book['rulate_status'],
                    'collected_chapters': int(book['collected']),
                    'translated_chapters': int(book['translated']),
                    'toc_count': int(book['toc_count']),
                    'source_url': book['source_url'],
                    'needs_review': bool(book['needs_review']),
                }
                if book['catalog'] and book['china_book_id']:
                    details = load_china_book_details(
                        data_dir, int(book['china_book_id']), catalog=book['catalog'],
                        external_china_db=external_china_db, max_toc=2**31 - 1,
                    )
                    if (details is None
                            or str(details.get('created_at') or '') != str(book.get('catalog_created_at') or '')
                            or str(details.get('cn_title') or '') != str(book.get('catalog_cn_title') or '')):
                        raise ValueError('Catalog book changed during export')
                    record['metadata'] = {k: details.get(k) for k in _BOOK}
                    record['sources'] = [{k: src.get(k) for k in _SOURCE} for src in details['sources']]
                    record['toc'] = [{k: ch.get(k) for k in _TOC} for ch in details['toc']]
                    record['tags'] = [{k: t.get(k) for k in _TAG} for t in details.get('tags', ())]
                if count:
                    out.write(',\n')
                out.write('    ')
                json.dump(record, out, ensure_ascii=False, separators=(',', ':'))
                count += 1
            out.write('\n  ],\n  "book_count": ' + str(count) + '\n}\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
    return count
