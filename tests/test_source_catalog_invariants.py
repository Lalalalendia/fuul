from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest


class _Signal:
    def __init__(self) -> None:
        self._callbacks = []

    def connect(self, callback) -> None:
        self._callbacks.append(callback)

    def emit(self, *args, **kwargs) -> None:
        for callback in list(self._callbacks):
            callback(*args, **kwargs)


class _QObject:
    def __init__(self, *_args, **_kwargs) -> None:
        pass


def _pyqt_signal(*_args, **_kwargs):
    return _Signal()


def _pyqt_slot(*_args, **_kwargs):
    def decorate(fn):
        return fn
    return decorate


try:
    import PyQt6.QtCore  # noqa: F401
except ModuleNotFoundError:
    pyqt6 = types.ModuleType("PyQt6")
    qtcore = types.ModuleType("PyQt6.QtCore")
    qtcore.QObject = _QObject
    qtcore.pyqtSignal = _pyqt_signal
    qtcore.pyqtSlot = _pyqt_slot
    pyqt6.QtCore = qtcore
    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtCore"] = qtcore

from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.sources.china.service import ParsedBook
from full_cycle_app.sources.china.worker import ChinaBooksScanWorker
from full_cycle_app.sources.parsers.batch_catalog_worker import (
    HTTP_DIRECT,
    SourceCatalogBatchWorker,
    SourceCatalogError,
)
from full_cycle_app.sources.parsers.builtin_sites.registry import legacy_unsupported_domains
from full_cycle_app.sources.parsers.chunked_parse_worker import parse_result_is_successful
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile


def _parsed(*, chapter_count: int = 999) -> ParsedBook:
    return ParsedBook(
        exists=True,
        cn_title="测试书",
        chapter_count=chapter_count,
        domain="example.com",
        book_url="https://example.com/book/abc",
        external_book_id="abc",
        status_text="ok",
        tags=[],
    )


def test_empty_toc_can_never_be_persisted_as_ok(tmp_path: Path) -> None:
    db = ChineseProjectsDatabase(tmp_path / "source.sqlite3")
    worker = SourceCatalogBatchWorker(tmp_path / "source.sqlite3")
    try:
        with pytest.raises(SourceCatalogError) as exc_info:
            worker._persist_verified_toc(
                db=db,
                parsed=_parsed(),
                toc_entries=[],
                toc_url="https://example.com/book/abc",
                source_domain="example.com",
                source_book_url="https://example.com/book/abc",
                source_external_id="abc",
            )
        assert exc_info.value.code == "empty_toc"
    finally:
        db.close()


def test_verified_toc_count_matches_rows_and_repairs_metadata_count(tmp_path: Path) -> None:
    db = ChineseProjectsDatabase(tmp_path / "source.sqlite3")
    worker = SourceCatalogBatchWorker(tmp_path / "source.sqlite3")
    entries = [
        {"title": "同名章节", "url": "https://example.com/ch/1"},
        {"title": "同名章节", "url": "https://example.com/ch/2"},
    ]
    try:
        book_id, _created, count = worker._persist_verified_toc(
            db=db,
            parsed=_parsed(chapter_count=999),
            toc_entries=entries,
            toc_url="https://example.com/book/abc",
            source_domain="example.com",
            source_book_url="https://example.com/book/abc",
            source_external_id="abc",
        )
        stored = db.get_book_toc_entries(book_id)
        book = db.get_book_by_id(book_id)
        source = db.get_book_sources(book_id)[0]

        assert count == 2
        assert len(stored) == 2
        assert int(book["chapter_count"]) == 2
        assert int(source["chapter_count"]) == 2
        assert source["last_scan_status"] == "ok"
    finally:
        db.close()


def test_builtin_profile_without_url_does_not_invent_index_path(tmp_path: Path) -> None:
    worker = ChinaBooksScanWorker(tmp_path / "source.sqlite3")
    # 5scw is a known built-in profile but currently has no authoritative book/TOC template.
    with pytest.raises(RuntimeError, match="source_config_error:5scw.com"):
        worker._build_toc_url(domain="5scw.com", ext_id=123)


def test_single_book_request_supports_slug_and_alphanumeric_ids(tmp_path: Path) -> None:
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    cases = [
        ("https://www.quanben5.com/n/xinghedadi/", "xinghedadi"),
        ("https://www.pinellianovel.com/books/3xmgyA.html", "3xmgyA"),
        ("https://www.westnovel.com/dd/yty/", "yty"),
        ("https://ttks.tw/novel/chapters/huanxiangxiangdesuosuirichang/index.html", "huanxiangxiangdesuosuirichang"),
    ]

    for source_url, expected_id in cases:
        request = SourceParseRequest(
            source_url=source_url,
            chrome_exe=str(chrome),
            profile_dir=str(tmp_path / "profile"),
        ).validate()
        payload = request.scan_payload()
        assert request.external_book_id == expected_id
        assert payload["external_book_id"] == expected_id
        assert payload["single_book"] is True
        assert "id_from" not in payload
        assert "id_to" not in payload


def test_problematic_builtin_profiles_use_real_book_page_templates() -> None:
    expected = {
        "biquge.tw": "https://biquge.tw/book/{id}.html",
        "ixdzs.tw": "https://ixdzs.tw/read/{id}/",
        "m.po18cg.com": "https://m.po18cg.com/novel/{id}.html",
        "seyuwen.com": "https://seyuwen.com/book/{id}/",
        "m.u9mm.com": "https://m.u9mm.com/novel/{id}.html",
        "xxbiqu.com": "https://xxbiqu.com/book/{id}/",
        "wtr-lab.com": "https://wtr-lab.com/en/novel/{id}",
    }
    for domain, template in expected.items():
        profile = get_site_parser_profile(domain)
        assert profile is not None
        assert profile.book_url_template == template
        # No separate catalog endpoint: profile runtime must reuse the book page.
        assert profile.format_toc_url("abc") == template.format(id="abc")


def test_parse_success_rejects_blocked_errors_and_zero_completed_chunks() -> None:
    base = {"chunked": True, "chunk_count": 2, "completed_chunks": 2, "error_count": 0, "blocked": False, "stopped": False}
    assert parse_result_is_successful(base) is True
    assert parse_result_is_successful({**base, "blocked": True}) is False
    assert parse_result_is_successful({**base, "error_count": 1}) is False
    assert parse_result_is_successful({**base, "completed_chunks": 0}) is False
    assert parse_result_is_successful({**base, "completed_chunks": 1}) is False


def test_cloudflare_failure_does_not_stop_next_batch_job(tmp_path: Path, monkeypatch) -> None:
    import full_cycle_app.sources.parsers.batch_catalog_worker as batch_module

    class _Runtime:
        domain = "test.example"

        @staticmethod
        def catalog_transport_order():
            return (HTTP_DIRECT,)

    monkeypatch.setattr(batch_module, "get_site_runtime", lambda _domain: _Runtime())

    worker = SourceCatalogBatchWorker(tmp_path / "source.sqlite3")
    seen: list[int] = []
    failed: list[dict] = []
    finished_projects: list[dict] = []
    batch_results: list[dict] = []

    def process(**kwargs):
        project_id = int(kwargs["job"]["project_id"])
        seen.append(project_id)
        if project_id == 1:
            raise SourceCatalogError(
                "blocked",
                "Cloudflare timeout",
                blocked=True,
                reason="cloudflare",
            )
        return {"project_id": project_id, "toc_count": 1}

    monkeypatch.setattr(worker, "_process_job_without_navigation", process)
    def capture(signal, target):
        if hasattr(signal, "connect"):
            signal.connect(target.append)
        else:
            monkeypatch.setattr(signal, "emit", lambda payload: target.append(payload))

    capture(worker.project_failed, failed)
    capture(worker.project_finished, finished_projects)
    capture(worker.finished, batch_results)

    jobs = [
        {"project_id": 1, "domain": "one.example", "url_template": "https://one.example/{id}", "external_book_id": "a"},
        {"project_id": 2, "domain": "two.example", "url_template": "https://two.example/{id}", "external_book_id": "b"},
    ]
    worker.run_batch({"jobs": jobs})

    assert seen == [1, 2]
    assert failed[0]["blocked"] is True
    assert failed[0]["failure_reason"] == "cloudflare"
    assert finished_projects == [{"project_id": 2, "toc_count": 1}]
    assert batch_results[-1]["found_count"] == 1
    assert batch_results[-1]["error_count"] == 1
    assert batch_results[-1]["done_count"] == 2
    assert batch_results[-1]["ok"] is False


def test_xqishuta_mobile_and_root_domains_are_active() -> None:
    mobile = get_site_parser_profile("http://m.xqishuta.net/Shtml144769.html")
    root = get_site_parser_profile("xqishuta.net")
    assert mobile is not None
    assert root is not None
    assert mobile.enabled is True
    assert root.enabled is True
    assert mobile.extract_book_id("http://m.xqishuta.net/Shtml144769.html") == "144769"


def test_stale_and_legacy_sources_are_not_active() -> None:
    stale = {
        "novlove.com",
        "lightnovelworld.org",
        "27k.net",
        "drxsw.com",
        "shuhaixsw.com",
        "uuks5.com",
        "novelbin.com",
        "kelexs.com",
        "84kanshu.com",
        "shengxuxu.net",
        "qishupu.com",
        "vvnovel.com",
        "sxgread.com",
    }
    assert all(get_site_parser_profile(domain) is None for domain in stale)
    assert "101kanshu.com" not in legacy_unsupported_domains()
    assert "erciyan.com" in legacy_unsupported_domains()


def test_transport_classifier_preserves_browser_fetch_403_reason():
    from full_cycle_app.sources.parsers.batch_catalog_worker import _classify_transport_error

    reason, blocked = _classify_transport_error(
        RuntimeError("blocked: http_403 | ffxs8 section=44")
    )
    assert reason == "403"
    assert blocked is True
