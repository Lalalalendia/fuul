"""Compatibility facade for Qidiy parser behavior.

The implementation lives next to the Qidiy profile in
``builtin_sites/site_qidiy_com.py``.  Keep these names for old imports/tests.
"""
from __future__ import annotations

from .builtin_sites.site_qidiy_com import (
    clean_qidiy_chapter_page_text,
    collect_qidiy_toc_entries,
    extract_qidiy_toc_entries,
    is_qidiy_chapter_url,
    is_qidiy_domain,
    qidiy_book_id_from_url,
    qidiy_catalog_page_urls,
    qidiy_next_chapter_page_url,
)

__all__ = [
    "clean_qidiy_chapter_page_text",
    "collect_qidiy_toc_entries",
    "extract_qidiy_toc_entries",
    "is_qidiy_chapter_url",
    "is_qidiy_domain",
    "qidiy_book_id_from_url",
    "qidiy_catalog_page_urls",
    "qidiy_next_chapter_page_url",
]
