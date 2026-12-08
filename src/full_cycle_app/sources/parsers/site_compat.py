from __future__ import annotations

from .site_profiles import get_site_parser_profile, normalize_profile_domain


def build_101kks_toc_url(domain: str, ext_id: int) -> str | None:
    """Compatibility shim: the source of truth is builtin_sites/site_101kks_com.py."""
    if normalize_profile_domain(domain) != "101kks.com":
        return None
    profile = get_site_parser_profile(domain)
    return profile.format_toc_url(ext_id) if profile is not None else None


def get_101kks_site_config(domain: str) -> dict | None:
    """Compatibility shim for older callers/tests."""
    if normalize_profile_domain(domain) != "101kks.com":
        return None
    profile = get_site_parser_profile(domain)
    return profile.catalog_config() if profile is not None else None
