from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from full_cycle_app.sources.parsers.constants import CONFIG_PATH


_DEFAULT_BOOK_WAIT = [".booknav2", ".booknav2 h1", ".bookbox", ".mybox", "h1"]
_DEFAULT_TOC_WAIT = ["#allchapter li a", "#tab_chapters ul li a", "ul.gustime li a", ".catalog li a", ".catalog a", "#loadmore"]
_DEFAULT_TOC_LINKS = ["#allchapter li a", "#tab_chapters ul li a", "ul.gustime li a", ".catalog li a", ".catalog a"]
_DEFAULT_TOC_EXPAND = ["a#loadmore", "#loadmore", "a.more-btn"]


def _default_chapter_title_categories() -> dict[str, dict[str, list[str]]]:
    # Возвращает стартовые двуязычные маркеры особых глав без автоматического skip/publish решения.
    return {
        "sponsor_bonus": {
            "source": ["為打賞", "为打赏", "打賞加更", "打赏加更", "感謝打賞", "感谢打赏", "贊助", "赞助", "盟主加更", "月票加更", "推薦票加更", "推荐票加更", "首訂加更", "首订加更", "訂閱加更", "订阅加更"],
            "target": ["для читателей-спонсоров", "для спонсоров", "для поддержавших", "за пожертвование", "за пожертвования", "за донат", "за донаты", "за поддержку", "спонсорская глава", "бонусная глава для читателей", "дополнительная глава для читателей", "бонусная глава для спонсоров"],
        },
        "bonus": {
            "source": ["福利章", "福利章节", "福利章節", "粉絲福利", "粉丝福利", "彩蛋章"],
            "target": ["бонусная глава", "бонус-глава", "бонусная"],
        },
        "extra_update": {
            "source": ["加更", "額外更新", "额外更新", "額外章節", "额外章节", "特別加更", "特别加更", "今日加更", "補更", "补更"],
            "target": ["дополнительная глава", "доп. глава", "экстра-глава", "внеплановая глава"],
        },
        "side_story": {
            "source": ["番外篇", "番外", "特別篇", "特别篇", "外傳", "外传"],
            "target": ["побочная история", "специальная глава", "спецглава", "интерлюдия", "side story"],
        },
        "suspicious": {
            "source": ["作者的話", "作者的话", "作者說", "作者说", "感言", "公告", "通知", "請假", "请假", "上架感言", "完本感言"],
            "target": ["от автора", "примечание автора", "слово автора", "объявление", "уведомление", "техническая глава"],
        },
    }


@dataclass(slots=True)
class ChapterTitleRules:
    enabled: bool = True
    bracket_pairs: list[str] = field(default_factory=lambda: ["()", "（）", "[]", "【】", "〔〕", "{}", "《》", "〈〉", "「」", "『』", "“”", '""'])
    categories: dict[str, dict[str, list[str]]] = field(default_factory=_default_chapter_title_categories)

    def normalized(self) -> "ChapterTitleRules":
        defaults = _default_chapter_title_categories()
        categories: dict[str, dict[str, list[str]]] = {}
        for category, default_languages in defaults.items():
            raw_languages = self.categories.get(category) if isinstance(self.categories, dict) else {}
            categories[category] = {
                language: _clean_list(raw_languages.get(language)) if isinstance(raw_languages, dict) and language in raw_languages else list(default_values)
                for language, default_values in default_languages.items()
            }
        pairs = []
        for value in self.bracket_pairs:
            pair = str(value or "").strip()
            if len(pair) == 2 and pair not in pairs:
                pairs.append(pair)
        return ChapterTitleRules(enabled=bool(self.enabled), bracket_pairs=pairs or ["()", "（）", "[]", "【】"], categories=categories)


@dataclass(slots=True)
class SiteParserProfile:
    """Common profile contract; concrete supported sites live in builtin_sites/*.py."""

    name: str
    domains: list[str]
    enabled: bool = True
    book_id_regex: str = ""
    book_url_template: str = ""
    toc_url_template: str = ""
    book_wait_css: list[str] = field(default_factory=lambda: list(_DEFAULT_BOOK_WAIT))
    toc_wait_css: list[str] = field(default_factory=lambda: list(_DEFAULT_TOC_WAIT))
    toc_link_css: list[str] = field(default_factory=lambda: list(_DEFAULT_TOC_LINKS))
    toc_expand_css: list[str] = field(default_factory=list)
    chapter_title_css: list[str] = field(default_factory=lambda: ["h1"])
    chapter_content_css: list[str] = field(default_factory=lambda: [".content"])
    chapter_next_css: list[str] = field(default_factory=list)
    chapter_remove_css: list[str] = field(default_factory=lambda: ["script", "style", "noscript"])
    min_text_len: int = 200
    max_pages: int = 2

    def normalized(self) -> "SiteParserProfile":
        # Только нормализация данных. Никаких domain-specific исправлений здесь больше нет.
        domains: list[str] = []
        for value in self.domains:
            domain = normalize_profile_domain(value)
            if domain and domain not in domains:
                domains.append(domain)
        return SiteParserProfile(
            name=str(self.name or (domains[0] if domains else "Новый профиль")).strip(),
            domains=domains,
            enabled=bool(self.enabled),
            book_id_regex=str(self.book_id_regex or "").strip(),
            book_url_template=str(self.book_url_template or "").strip(),
            toc_url_template=str(self.toc_url_template or "").strip(),
            book_wait_css=_clean_list(self.book_wait_css),
            toc_wait_css=_clean_list(self.toc_wait_css),
            toc_link_css=_clean_list(self.toc_link_css),
            toc_expand_css=_clean_list(self.toc_expand_css),
            chapter_title_css=_clean_list(self.chapter_title_css),
            chapter_content_css=_clean_list(self.chapter_content_css),
            chapter_next_css=_clean_list(self.chapter_next_css),
            chapter_remove_css=_clean_list(self.chapter_remove_css),
            min_text_len=max(0, int(self.min_text_len or 0)),
            max_pages=max(1, int(self.max_pages or 1)),
        )

    def validate(self) -> None:
        profile = self.normalized()
        if not profile.domains:
            raise ValueError("У профиля должен быть хотя бы один домен")
        if profile.book_id_regex:
            re.compile(profile.book_id_regex)
        for label, template in (("URL книги", profile.book_url_template), ("URL оглавления", profile.toc_url_template)):
            if template and "{id}" not in template:
                raise ValueError(f"{label} должен содержать {{id}}")
        if not profile.chapter_content_css:
            raise ValueError("Укажи хотя бы один CSS селектор текста главы")
        if not profile.toc_link_css:
            raise ValueError("Укажи хотя бы один CSS селектор ссылок оглавления")

    @property
    def primary_domain(self) -> str:
        profile = self.normalized()
        return profile.domains[0] if profile.domains else ""

    def matches_domain(self, domain: str) -> bool:
        clean = normalize_profile_domain(domain)
        return bool(clean and clean in self.normalized().domains)

    def extract_book_id(self, source_url: str) -> str:
        pattern = str(self.book_id_regex or "").strip()
        if not pattern:
            return ""
        match = re.search(pattern, str(source_url or ""), flags=re.IGNORECASE)
        if not match:
            return ""
        if "id" in match.groupdict():
            return str(match.group("id") or "").strip()
        if match.groups():
            return str(match.group(1) or "").strip()
        return str(match.group(0) or "").strip()

    def format_book_url(self, book_id: str | int) -> str:
        template = str(self.book_url_template or "").strip()
        return template.format(id=book_id) if template else ""

    def format_toc_url(self, book_id: str | int) -> str:
        template = str(self.toc_url_template or self.book_url_template or "").strip()
        return template.format(id=book_id) if template else ""

    def catalog_config(self) -> dict:
        profile = self.normalized()
        return {
            "book_wait_css": list(profile.book_wait_css),
            "toc_wait_css": list(profile.toc_wait_css),
            "toc_selectors": list(profile.toc_link_css),
            "has_loadmore": bool(profile.toc_expand_css),
        }

    def chapter_selector_dict(self) -> dict:
        profile = self.normalized()
        return {
            "title_css": list(profile.chapter_title_css),
            "content_css": list(profile.chapter_content_css),
            "next_css": list(profile.chapter_next_css),
            "remove_css": list(profile.chapter_remove_css),
            "min_text_len": int(profile.min_text_len),
            "max_pages": int(profile.max_pages),
        }


def _builtin_registry():
    # Lazy import avoids a circular dependency: site modules receive SiteParserProfile as a factory argument.
    from full_cycle_app.sources.parsers.builtin_sites import registry
    return registry


def builtin_site_domains() -> frozenset[str]:
    return _builtin_registry().builtin_domains()


def load_builtin_site_profiles() -> list[SiteParserProfile]:
    return _builtin_registry().load_builtin_profiles(SiteParserProfile)


def get_builtin_site_profile(domain: str) -> SiteParserProfile | None:
    return _builtin_registry().get_builtin_profile(normalize_profile_domain(domain), SiteParserProfile)


def builtin_profile_module_name(domain: str) -> str:
    return _builtin_registry().module_name_for_domain(normalize_profile_domain(domain))


class SiteParserProfileStore:
    """Loads code-owned built-ins plus optional user-defined custom domains.

    Built-in domains are intentionally authoritative. A stale site_profiles.json can
    no longer override TWKan/TWBook/etc.; changing builtin_sites/site_<domain>.py is
    enough to change runtime behavior on the next application start.
    """

    def __init__(self, data_dir: str | Path | None = None, legacy_config_path: str | Path | None = None):
        root = Path(data_dir) if data_dir is not None else Path.cwd() / "data" / "source_parser"
        self.path = root / "site_profiles.json"
        self.legacy_config_path = Path(legacy_config_path or CONFIG_PATH)

    def load_profiles(self) -> list[SiteParserProfile]:
        return load_builtin_site_profiles() + self._load_custom_profiles()

    def load_title_rules(self) -> ChapterTitleRules:
        raw = self._load_saved_payload()
        value = raw.get("chapter_title_rules") if isinstance(raw, dict) else None
        if not isinstance(value, dict):
            return ChapterTitleRules().normalized()
        categories = value.get("categories") if isinstance(value.get("categories"), dict) else {}
        pairs = value.get("bracket_pairs") if isinstance(value.get("bracket_pairs"), list) else ChapterTitleRules().bracket_pairs
        return ChapterTitleRules(
            enabled=bool(value.get("enabled", True)),
            bracket_pairs=[str(item or "") for item in pairs],
            categories={str(key): dict(item) for key, item in categories.items() if isinstance(item, dict)},
        ).normalized()

    def save_profiles(self, profiles: list[SiteParserProfile]) -> None:
        self.save_settings(profiles, self.load_title_rules())

    def save_title_rules(self, rules: ChapterTitleRules) -> None:
        self.save_settings(self.load_profiles(), rules)

    def save_settings(self, profiles: list[SiteParserProfile], rules: ChapterTitleRules) -> None:
        # Persist custom profiles only. Built-in domains are reserved for code-owned profiles.
        builtins = builtin_site_domains()
        custom_profiles: list[SiteParserProfile] = []
        claimed: dict[str, str] = {}
        for source_profile in profiles:
            profile = source_profile.normalized()
            profile_domains = set(profile.domains)
            builtin_hits = profile_domains & builtins
            if builtin_hits:
                if profile_domains <= builtins:
                    # This is one of the read-only built-ins returned by load_profiles().
                    continue
                reserved = ", ".join(sorted(builtin_hits))
                raise ValueError(f"Встроенные домены задаются в коде и не могут входить в пользовательский профиль: {reserved}")
            profile.validate()
            for domain in profile.domains:
                if domain in claimed:
                    raise ValueError(f"Домен {domain} уже используется профилем «{claimed[domain]}»")
                claimed[domain] = profile.name
            custom_profiles.append(profile)

        normalized_rules = rules.normalized()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = {
            "version": 3,
            "profile_source": "code_builtins_plus_custom_json",
            "profiles": [asdict(profile) for profile in custom_profiles],
            "chapter_title_rules": asdict(normalized_rules),
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def _load_saved_payload(self) -> dict | list:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, (dict, list)) else {}

    def _load_custom_profiles(self) -> list[SiteParserProfile]:
        raw = self._load_saved_payload()
        rows = raw.get("profiles") if isinstance(raw, dict) else raw
        if isinstance(rows, list):
            return self._custom_profiles_from_rows(rows)
        return self._load_legacy_defaults()

    def _custom_profiles_from_rows(self, rows: list) -> list[SiteParserProfile]:
        builtins = builtin_site_domains()
        custom: list[SiteParserProfile] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            profile = self._profile_from_dict(row).normalized()
            # Old files may contain copies of every built-in profile. Ignore them:
            # code is now the only source of truth for supported domains.
            if set(profile.domains) & builtins:
                continue
            custom.append(profile)
        return custom

    def find_for_domain(self, domain: str) -> SiteParserProfile | None:
        clean = normalize_profile_domain(domain)
        builtin = get_builtin_site_profile(clean)
        if builtin is not None:
            return builtin if builtin.enabled else None
        for profile in self._load_custom_profiles():
            if profile.enabled and clean in profile.domains:
                return profile
        return None

    def find_for_url(self, source_url: str) -> SiteParserProfile | None:
        return self.find_for_domain(urlparse(str(source_url or "")).netloc)

    def is_builtin_domain(self, domain: str) -> bool:
        return normalize_profile_domain(domain) in builtin_site_domains()

    def is_builtin_profile(self, profile: SiteParserProfile) -> bool:
        domains = set(profile.normalized().domains)
        return bool(domains and domains <= builtin_site_domains())

    def builtin_module_name(self, domain: str) -> str:
        return builtin_profile_module_name(domain)

    def _load_legacy_defaults(self) -> list[SiteParserProfile]:
        # Legacy JSON is now a migration path for unknown/custom domains only.
        try:
            raw = json.loads(self.legacy_config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            raw = {}
        selectors = raw.get("selectors") if isinstance(raw, dict) and isinstance(raw.get("selectors"), dict) else raw
        profiles: list[SiteParserProfile] = []
        builtins = builtin_site_domains()
        for domain, cfg in (selectors.items() if isinstance(selectors, dict) else []):
            if not isinstance(cfg, dict):
                continue
            clean_domain = normalize_profile_domain(domain)
            if not clean_domain or clean_domain in builtins:
                continue
            base = _legacy_profile_defaults(clean_domain)
            base.chapter_title_css = _clean_list(cfg.get("title_css")) or base.chapter_title_css
            base.chapter_content_css = _clean_list(cfg.get("content_css")) or base.chapter_content_css
            base.chapter_next_css = _clean_list(cfg.get("next_css"))
            base.chapter_remove_css = _clean_list(cfg.get("remove_css")) or base.chapter_remove_css
            raw_min_text_len = cfg.get("min_text_len", base.min_text_len)
            base.min_text_len = max(0, int(base.min_text_len if raw_min_text_len is None else raw_min_text_len))
            base.max_pages = max(1, int(cfg.get("max_pages") or base.max_pages))
            profiles.append(base.normalized())
        return profiles

    @staticmethod
    def _profile_from_dict(row: dict) -> SiteParserProfile:
        domain_values = row.get("domains") if isinstance(row.get("domains"), list) else [row.get("domain")]
        return SiteParserProfile(
            name=str(row.get("name") or ""),
            domains=[str(value or "") for value in domain_values],
            enabled=bool(row.get("enabled", True)),
            book_id_regex=str(row.get("book_id_regex") or ""),
            book_url_template=str(row.get("book_url_template") or ""),
            toc_url_template=str(row.get("toc_url_template") or ""),
            book_wait_css=_clean_list(row.get("book_wait_css")) or list(_DEFAULT_BOOK_WAIT),
            toc_wait_css=_clean_list(row.get("toc_wait_css")) or list(_DEFAULT_TOC_WAIT),
            toc_link_css=_clean_list(row.get("toc_link_css")) or list(_DEFAULT_TOC_LINKS),
            toc_expand_css=_clean_list(row.get("toc_expand_css")),
            chapter_title_css=_clean_list(row.get("chapter_title_css")) or ["h1"],
            chapter_content_css=_clean_list(row.get("chapter_content_css")) or [".content"],
            chapter_next_css=_clean_list(row.get("chapter_next_css")),
            chapter_remove_css=_clean_list(row.get("chapter_remove_css")) or ["script", "style", "noscript"],
            min_text_len=max(0, int(200 if row.get("min_text_len") is None else row.get("min_text_len"))),
            max_pages=max(1, int(row.get("max_pages") or 2)),
        )


def normalize_profile_domain(value: str) -> str:
    text = str(value or "").strip().lower()
    if "://" in text:
        text = urlparse(text).netloc.lower()
    return text.split(":", 1)[0].removeprefix("www.").strip("./ ")


def get_site_parser_profile(source_url_or_domain: str) -> SiteParserProfile | None:
    text = str(source_url_or_domain or "").strip()
    domain = normalize_profile_domain(urlparse(text).netloc if "://" in text else text)
    return SiteParserProfileStore().find_for_domain(domain)


def _legacy_profile_defaults(domain: str) -> SiteParserProfile:
    # Generic compatibility profile for legacy custom domains only.
    clean = normalize_profile_domain(domain)
    return SiteParserProfile(
        name=clean,
        domains=[clean],
        book_url_template="",
        toc_url_template="",
        toc_expand_css=list(_DEFAULT_TOC_EXPAND),
    )


def extract_profile_toc_entries(html_text: str, *, base_url: str, selectors: list[str], max_items: int = 5000) -> list[dict]:
    # Извлекает ссылки TOC с дедупликацией URL, но сохраняет реальные главы с одинаковыми заголовками.
    soup = BeautifulSoup(str(html_text or ""), "lxml")
    found: list[dict] = []
    seen_urls: set[str] = set()
    for css in _clean_list(selectors):
        for anchor in soup.select(css):
            href = str(anchor.get("href") or "").strip()
            title = " ".join(anchor.stripped_strings).strip()
            if not href or not title:
                continue
            full_url = urljoin(base_url, href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)
            found.append({"title": title, "url": full_url})
            if len(found) >= max(1, int(max_items or 5000)):
                return found
        if found:
            return found
    return found


def extract_timotxt_toc_entries(html_text: str, *, base_url: str, max_items: int = 5000) -> list[dict]:
    """Compatibility wrapper; Timotxt logic lives in its site module."""
    from full_cycle_app.sources.parsers.builtin_sites.site_timotxt_com import extract_toc_entries

    profile = get_site_parser_profile("timotxt.com")
    book_id = profile.extract_book_id(base_url) if profile is not None else ""
    return extract_toc_entries(
        html_text,
        base_url=base_url,
        book_id=book_id,
        selectors=list(profile.toc_link_css) if profile is not None else [],
        max_items=max_items,
    )


def extract_twbook_toc_entries(html_text: str, *, base_url: str, max_items: int = 5000) -> list[dict]:
    """Compatibility wrapper; Twbook logic lives in its site module."""
    from full_cycle_app.sources.parsers.builtin_sites.site_twbook_cc import extract_toc_entries

    profile = get_site_parser_profile("twbook.cc")
    book_id = profile.extract_book_id(base_url) if profile is not None else ""
    return extract_toc_entries(
        html_text,
        base_url=base_url,
        book_id=book_id,
        selectors=list(profile.toc_link_css) if profile is not None else [],
        max_items=max_items,
    )


def expand_profile_toc(page, profile: SiteParserProfile, *, stop_cb=None, click_fn=None, log_fn=None, timeout_sec: int = 20) -> None:
    # Кликает profile-defined «показать всё» до пяти раз, пока список глав растёт.
    selectors = _clean_list(profile.toc_expand_css)
    if not selectors:
        return
    stopped = stop_cb or (lambda: False)
    log = log_fn or (lambda _text: None)
    links_css = ", ".join(_clean_list(profile.toc_link_css))
    for attempt in range(1, 6):
        if stopped():
            raise RuntimeError("aborted")
        button = None
        used_selector = ""
        for css in selectors:
            locator = page.locator(css).first
            if locator.count() > 0 and locator.is_visible():
                button = locator
                used_selector = css
                break
        if button is None:
            return
        before = int(page.locator(links_css).count()) if links_css else 0
        log(f"[CHINA_SCAN] profile TOC expand {attempt}/5 | selector={used_selector} | before={before}")
        if callable(click_fn):
            click_fn(page, button, f"profile toc expand {profile.primary_domain}")
        else:
            button.click(timeout=max(5, int(timeout_sec or 20)) * 1000)
        deadline = time.monotonic() + min(8, max(5, int(timeout_sec or 20)))
        grew = False
        while time.monotonic() < deadline:
            if stopped():
                raise RuntimeError("aborted")
            page.wait_for_timeout(250)
            current = int(page.locator(links_css).count()) if links_css else 0
            if current > before:
                log(f"[CHINA_SCAN] profile TOC expanded | {before} -> {current}")
                grew = True
                break
            try:
                visible = button.count() > 0 and button.is_visible()
            except Exception:
                visible = False
            if not visible:
                return
        if not grew:
            log("[CHINA_SCAN] profile TOC expand produced no new links; stop")
            return


def _clean_list(values) -> list[str]:
    # Нормализует список/pipe-separated строку селекторов без дублей.
    if isinstance(values, str):
        values = values.split("|")
    result: list[str] = []
    for value in values or []:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result
