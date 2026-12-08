from pathlib import Path
import json

from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import (
    SiteParserProfile,
    SiteParserProfileStore,
    builtin_profile_module_name,
    builtin_site_domains,
    extract_profile_toc_entries,
    get_site_parser_profile,
)


def test_legacy_parser_config_is_migration_only_for_custom_domains(tmp_path: Path) -> None:
    legacy = tmp_path / "config_lxml_parser.json"
    legacy.write_text(
        '{"legacy.example":{"title_css":["h1"],"content_css":[".page-content"],"next_css":[".next"],"remove_css":["script"],"min_text_len":200,"max_pages":2}}',
        encoding="utf-8",
    )
    store = SiteParserProfileStore(data_dir=tmp_path / "data", legacy_config_path=legacy)

    profile = store.find_for_domain("legacy.example")

    assert profile is not None
    assert profile.chapter_content_css == [".page-content"]
    assert profile.chapter_next_css == [".next"]


def test_builtin_profile_is_owned_by_its_python_module() -> None:
    profile = get_site_parser_profile("https://twkan.com/book/90008.html")

    assert profile is not None
    assert profile.toc_url_template == "https://twkan.com/ajax_novels/chapterlist/{id}.html"
    assert profile.chapter_content_css == ["#txtcontent0", "#txtcontent", ".txtnav"]
    assert builtin_profile_module_name("twkan.com") == "site_twkan_com"
    assert "twkan.com" in builtin_site_domains()


def test_stale_saved_builtin_profile_cannot_override_code_profile(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    payload = {
        "version": 2,
        "profiles": [
            {
                "name": "stale twkan",
                "domains": ["twkan.com"],
                "toc_url_template": "https://wrong.example/{id}",
                "toc_link_css": [".wrong"],
                "chapter_content_css": [".wrong"],
            }
        ],
    }
    (data_dir / "site_profiles.json").write_text(json.dumps(payload), encoding="utf-8")
    store = SiteParserProfileStore(data_dir=data_dir)

    profile = store.find_for_domain("twkan.com")

    assert profile is not None
    assert profile.name == "TWKan"
    assert profile.toc_url_template == "https://twkan.com/ajax_novels/chapterlist/{id}.html"
    assert profile.chapter_content_css == ["#txtcontent0", "#txtcontent", ".txtnav"]


def test_custom_profile_drives_book_id_and_canonical_url(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data" / "source_parser"
    store = SiteParserProfileStore(data_dir=data_dir)
    store.save_profiles([
        SiteParserProfile(
            name="Novel Example",
            domains=["novel.example"],
            book_id_regex=r"/novel/(?P<id>\d+)",
            book_url_template="https://novel.example/novel/{id}/",
            toc_url_template="https://novel.example/novel/{id}/catalog/",
            toc_link_css=[".chapter-list a"],
            chapter_content_css=["#chapter-text"],
        )
    ])
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    monkeypatch.chdir(tmp_path)

    request = SourceParseRequest(
        source_url="https://novel.example/novel/81234/",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert request.external_book_id == "81234"
    assert request.canonical_book_url == "https://novel.example/novel/81234/"
    assert request.scan_payload()["url_template"] == "https://novel.example/novel/{id}/"


def test_profile_toc_extractor_keeps_same_title_when_urls_differ() -> None:
    html = """
    <div class="chapters">
      <a href="/c/1">Одинаковое название</a>
      <a href="/c/2">Одинаковое название</a>
      <a href="/c/2">Зеркало той же ссылки</a>
    </div>
    """

    rows = extract_profile_toc_entries(
        html,
        base_url="https://novel.example/book/1/",
        selectors=[".chapters a"],
    )

    assert rows == [
        {"title": "Одинаковое название", "url": "https://novel.example/c/1"},
        {"title": "Одинаковое название", "url": "https://novel.example/c/2"},
    ]


def test_profile_save_rejects_domain_collision(tmp_path: Path) -> None:
    store = SiteParserProfileStore(data_dir=tmp_path)
    profiles = [
        SiteParserProfile(name="A", domains=["example.com"], toc_link_css=["a"], chapter_content_css=["#a"]),
        SiteParserProfile(name="B", domains=["www.example.com"], toc_link_css=["a"], chapter_content_css=["#b"]),
    ]

    try:
        store.save_profiles(profiles)
    except ValueError as exc:
        assert "example.com" in str(exc)
    else:
        raise AssertionError("Duplicate normalized domain must be rejected")


def test_saved_profile_preserves_explicit_zero_min_text_len(tmp_path: Path) -> None:
    store = SiteParserProfileStore(data_dir=tmp_path / "data")
    store.save_profiles([
        SiteParserProfile(
            name="Zero",
            domains=["zero.example"],
            chapter_content_css=["#content"],
            min_text_len=0,
        )
    ])
    loaded = store.find_for_domain("zero.example")
    assert loaded is not None
    assert loaded.min_text_len == 0


def test_legacy_profile_preserves_explicit_zero_min_text_len(tmp_path: Path) -> None:
    legacy = tmp_path / "config_lxml_parser.json"
    legacy.write_text(
        '{"zero.example":{"content_css":["#content"],"min_text_len":0,"max_pages":1}}',
        encoding="utf-8",
    )
    store = SiteParserProfileStore(data_dir=tmp_path / "data", legacy_config_path=legacy)
    profile = store.find_for_domain("zero.example")
    assert profile is not None
    assert profile.min_text_len == 0
