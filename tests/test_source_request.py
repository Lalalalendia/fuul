from pathlib import Path

import pytest

from full_cycle_app.sources.parsers.request import SourceParseRequest, _build_url_template


def test_old_ui_url_templates_are_preserved():
    # Проверяет базовые шаблоны source URL и канонический 101kks book URL.
    assert _build_url_template("101kks.com") == "https://101kks.com/book/{id}.html"
    assert _build_url_template("www.69shuba.com") == "https://www.69shuba.com/book/{id}.htm"
    assert _build_url_template("example.com") == "https://example.com/book/{id}.html"


def test_101kks_accepts_both_book_url_forms(tmp_path: Path):
    # Проверяет, что /book/<id>.html и /book/<id>/index.html ведут к одной странице книги.
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    direct = SourceParseRequest(
        source_url="https://101kks.com/book/8011.html",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()
    index = SourceParseRequest(
        source_url="https://101kks.com/book/8011/index.html",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert direct.external_book_id == "8011"
    assert index.external_book_id == "8011"
    assert direct.canonical_book_url == "https://101kks.com/book/8011.html"
    assert index.canonical_book_url == "https://101kks.com/book/8011.html"
    assert direct.scan_payload()["url_template"] == "https://101kks.com/book/{id}.html"
    assert index.scan_payload()["url_template"] == "https://101kks.com/book/{id}.html"


def test_scan_payload_targets_only_selected_source_book(tmp_path: Path):
    # Проверяет, что wrapper запускает catalog scan строго на одном ID и сохраняет parse range на будущее.
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url="https://101kks.com/book/24775.html",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
        start_chapter_index=4,
        end_chapter_index=7,
    ).validate()
    payload = request.scan_payload()

    assert request.domain == "101kks.com"
    assert request.external_book_id == "24775"
    assert request.start_chapter_index == 4
    assert request.end_chapter_index == 7
    assert payload["id_from"] == 24775
    assert payload["id_to"] == 24775
    assert payload["url_template"] == "https://101kks.com/book/{id}.html"
    assert payload["fetch_mode"] == "http_first"


def test_request_rejects_missing_chrome(tmp_path: Path):
    # Проверяет fail-fast до запуска QThread при отсутствующем chrome.exe.
    request = SourceParseRequest(
        source_url="https://www.69shuba.com/book/123.htm",
        chrome_exe=str(tmp_path / "missing.exe"),
        profile_dir=str(tmp_path / "profile"),
    )
    with pytest.raises(ValueError, match="Не найден chrome.exe"):
        request.validate()


def test_timotxt_request_preserves_leading_zero_book_id(tmp_path: Path):
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url="https://www.timotxt.com/0404595507",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert request.external_book_id == "0404595507"
    assert request.canonical_book_url == "https://www.timotxt.com/0404595507/"
    assert request.scan_payload()["url_template"] == "https://www.timotxt.com/{id}/"
