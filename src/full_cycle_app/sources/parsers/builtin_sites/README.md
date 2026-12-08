# Built-in source-site profiles

This directory is the runtime source of truth for supported source sites.

- One supported domain = one `site_<domain>.py` module.
- Edit that module to change book/TOC/chapter URL templates or CSS selectors.
- Site-specific executable parser behavior lives in the **same module** as optional hooks.
- `registry.py` imports every built-in module explicitly so frozen/PyInstaller builds include them.
- `data/source_parser/site_profiles.json` may add custom/experimental domains, but it cannot override a built-in domain.
- The old `resources/source_parser/config_lxml_parser.json` is migration/fallback data for unknown legacy domains only.

## Optional runtime hooks

A site module may define only the hooks it needs. Generic sites need only `build_profile()`.

- `page_looks_missing(...)` — site-only deleted/blocked-book markers.
- `looks_like_verification(...)` or `VERIFICATION_MARKERS` — extra anti-bot detection.
- `browser_readiness(...)` — site-specific browser readiness and settle/poll timing.
- `enrich_book_metadata(...)` — title/count/tags/validity fixes for the book page.
- `extract_toc_entries(...)` — custom TOC filtering/order.
- `collect_toc_entries(...)` — multi-page static TOC collection.
- `expand_toc(...)` — browser-only TOC expansion.
- `chapter_browser_readiness(...)` — stricter readiness for a chapter after browser navigation.
- `chapter_html_usable(...)` — decides whether HTTP/BROWSER_FETCH HTML is usable or must fall back.
- `extract_chapter_page(...)` — full custom title/body extraction when CSS selectors are not enough.
- `is_chapter_url(url)` — identifies a chapter URL handled by a site hook.
- `clean_chapter_text(...)` — per-physical-page cleanup.
- `chapter_next_page_url(...)` — joins one logical chapter split into several pages.
- `validate_chapter_text(...)` — site-specific final validity/warning policy.

Every built-in module also owns the chapter transport/timing constants:

- `CHAPTER_TRANSPORT_ORDER` — ordered subset of `HTTP_DIRECT`, `BROWSER_FETCH`, `BROWSER_NAV`.
- `CHAPTER_HTTP_TIMEOUT_SEC`
- `CHAPTER_BROWSER_TIMEOUT_SEC`
- `CHAPTER_PAGE_DELAY_RANGE`

The generic chapter engine resolves these values through `SiteParserRuntime`; it does not contain domain branches.

Workflow flags supported by `SiteParserRuntime`:

- `TOC_FIRST`
- `TOC_CAN_SUPPLY_METADATA`
- `ALLOW_SAVED_PROBE_METADATA`
- `ALLOW_ROOT_METADATA_FAILURE_WITH_VALID_TOC`
- `DYNAMIC_TOC`

Examples:

- `site_twbook_cc.py`: Twbook `/dir` filtering/order.
- `site_timotxt_com.py`: TOC-first flow, robust `/dir` extraction, and `/dir` browser readiness.
- `site_ixdzs8_com.py`: full-catalogue browser expansion and `pN` ordering.
- `site_qidiy_com.py`: novel-title metadata, paginated TOC, and multi-page chapter stitching.
- `site_69shuba_com.py`: book-vs-catalog validation and custom browser readiness.
- `site_101kks_com.py`: access-error detection plus info-list/tags metadata.

Compatibility modules such as `parsers/qidiy.py`, `parsers/ixdzs8.py` and old helper functions only re-export/delegate to these site modules; they no longer own parser logic.
