from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from full_cycle_app.sources.china.service import extract_domain, extract_external_book_id

from .site_profiles import SiteParserProfileStore, get_site_parser_profile
from .site_runtime import get_site_runtime
from .builtin_sites.registry import legacy_unsupported_domains



@dataclass(frozen=True, slots=True)
class SourceParseRequest:
    source_url: str
    chrome_exe: str
    profile_dir: str
    start_chapter_index: int = 1
    end_chapter_index: int | None = 1
    timeout_sec: int = 20

    def validate(self) -> "SourceParseRequest":
        """Validate one-book source flow without imposing numeric IDs.

        Numeric ranges belong to the legacy mass scanner.  A selected/single book
        can use any ID accepted by its site profile (slug or alphanumeric included).
        """
        clean_url = str(self.source_url or "").strip()
        clean_chrome = str(self.chrome_exe or "").strip()
        clean_profile = str(self.profile_dir or "").strip()
        domain = extract_domain(clean_url)
        if not clean_url or not domain:
            raise ValueError("Некорректный URL исходной книги")

        clean_domain = str(domain or "").strip().lower().removeprefix("www.")
        if clean_domain in legacy_unsupported_domains():
            raise ValueError(f"Источник {clean_domain} помечен как legacy/unsupported")

        store = SiteParserProfileStore()
        if store.is_builtin_domain(clean_domain) and get_site_parser_profile(clean_domain) is None:
            raise ValueError(f"Встроенный источник {clean_domain} отключен или не поддерживается")

        external_book_id = _extract_external_book_id(clean_url)
        if not external_book_id:
            raise ValueError("Не удалось определить book ID из URL источника")

        if not clean_chrome:
            raise ValueError("Укажи путь к chrome.exe")
        if not Path(clean_chrome).is_file():
            raise ValueError(f"Не найден chrome.exe: {clean_chrome}")
        if not clean_profile:
            raise ValueError("Пустой путь Chrome profile")
        start_idx = max(1, int(self.start_chapter_index or 1))
        end_idx = None if self.end_chapter_index is None else max(start_idx, int(self.end_chapter_index))
        timeout_sec = max(5, int(self.timeout_sec or 20))
        return SourceParseRequest(
            source_url=clean_url,
            chrome_exe=clean_chrome,
            profile_dir=clean_profile,
            start_chapter_index=start_idx,
            end_chapter_index=end_idx,
            timeout_sec=timeout_sec,
        )

    @property
    def domain(self) -> str:
        return extract_domain(self.source_url)

    @property
    def external_book_id(self) -> str:
        return _extract_external_book_id(self.source_url)

    @property
    def canonical_book_url(self) -> str:
        return _build_url_template(self.domain, self.source_url).format(id=self.external_book_id)

    def scan_payload(self) -> dict:
        """Build a one-book payload; numeric range keys are compatibility-only."""
        request = self.validate()
        payload = {
            "domain": request.domain,
            "url_template": _build_url_template(request.domain, request.source_url),
            "external_book_id": request.external_book_id,
            "single_book": True,
            "timeout_sec": request.timeout_sec,
            "fetch_mode": (
                "external_chrome"
                if get_site_runtime(request.domain).catalog_transport_order() == ("BROWSER_NAV",)
                else "http_first"
            ),
            "chrome_exe": request.chrome_exe,
            "profile_dir": request.profile_dir,
            "reverse_order": False,
        }
        # Keep old range fields only where they are semantically valid.
        if request.external_book_id.isdigit():
            payload["id_from"] = int(request.external_book_id)
            payload["id_to"] = int(request.external_book_id)
        return payload


def _extract_external_book_id(source_url: str) -> str:
    """Extract through the authoritative profile first, then legacy numeric rules."""
    profile = get_site_parser_profile(source_url)
    profile_id = profile.extract_book_id(source_url) if profile is not None else ""
    if profile_id:
        return profile_id
    existing_id = extract_external_book_id(source_url)
    if existing_id:
        return existing_id
    # Compatibility for unknown sites. Built-in slug sites must define book_id_regex.
    match = re.search(r"/book/([^/?#]+)(?:/|$)", str(source_url or ""), flags=re.IGNORECASE)
    return str(match.group(1) or "").strip() if match else ""


def _build_url_template(domain: str, source_url: str = "") -> str:
    """Build a book URL without inventing a path for configured built-in sites."""
    profile = get_site_parser_profile(domain)
    if profile is not None and str(profile.book_url_template or "").strip():
        return str(profile.book_url_template).strip()

    clean_domain = str(domain or "").strip().lower()
    clean_url = str(source_url or "").strip()
    if clean_url:
        external_book_id = _extract_external_book_id(clean_url)
        if external_book_id:
            parts = urlsplit(clean_url)
            path, count = re.subn(re.escape(external_book_id), "{id}", parts.path, count=1)
            if count:
                return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))
            query, count = re.subn(re.escape(external_book_id), "{id}", parts.query, count=1)
            if count:
                return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))
        return clean_url

    # Compatibility only for truly unknown legacy domains. A built-in profile is
    # expected to own its URL shape and never reaches this path in normal flow.
    return f"https://{clean_domain}/book/{{id}}.html"
