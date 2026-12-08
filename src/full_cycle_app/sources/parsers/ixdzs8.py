"""Compatibility facade for ixdzs8 parser behavior.

The implementation lives next to the ixdzs8 profile in
``builtin_sites/site_ixdzs8_com.py``.
"""
from __future__ import annotations

from .builtin_sites.site_ixdzs8_com import (
    expand_ixdzs8_catalog,
    extract_ixdzs8_toc_entries,
    parse_ixdzs8_toc_html,
)

__all__ = [
    "expand_ixdzs8_catalog",
    "extract_ixdzs8_toc_entries",
    "parse_ixdzs8_toc_html",
]
