from __future__ import annotations

from pathlib import Path
import sys
import types

import pytest


class _Signal:
    def emit(self, *_args, **_kwargs) -> None:
        return None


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

from full_cycle_app.sources.parsers.batch_catalog_worker import SourceCatalogBatchWorker
from full_cycle_app.sources.parsers.http_transport import HTTP_DIRECT, SourceFetchResult


class _FakeDb:
    def __init__(self, *, existing_title: str = "") -> None:
        self.existing_title = existing_title
        self.upserts: list[dict] = []
        self.toc_replacements: list[tuple[int, str, list[dict]]] = []

    def get_book_by_id(self, book_id: int):
        if book_id > 0 and self.existing_title:
            return {"id": book_id, "cn_title": self.existing_title}
        return None

    def find_book_by_source(self, domain: str, external_book_id: str):
        if self.existing_title and external_book_id == "0404595507" and domain in {"timotxt.com", "www.timotxt.com"}:
            return {"id": 107, "cn_title": self.existing_title}
        return None

    def upsert_book_with_source(self, **kwargs):
        self.upserts.append(dict(kwargs))
        return 77, True

    def replace_book_toc_entries(self, *, book_id: int, source_url: str, entries: list[dict]):
        self.toc_replacements.append((book_id, source_url, [dict(x) for x in entries]))

    def replace_book_tags(self, **_kwargs):
        return None


class _FakeTransport:
    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = dict(responses)
        self.urls: list[str] = []

    def fetch(self, url: str, *, timeout_sec: int = 20) -> SourceFetchResult:
        self.urls.append(url)
        html = self.responses[url]
        return SourceFetchResult(html=html, final_url=url, mode=HTTP_DIRECT, status_code=200)


TOC_HTML = """
<html>
  <head><title>零号测试书</title></head>
  <body>
    <h1>零号测试书</h1>
    <ul class="all">
      <li><a href="/0404595507/1.html">第1章 开始</a></li>
      <li><a href="/0404595507/2.html">第2章 继续</a></li>
    </ul>
  </body>
</html>
"""

CF_HTML = """
<html><head><title>Just a moment...</title></head>
<body><div>/cdn-cgi/challenge-platform</div></body></html>
"""


def _job(**extra) -> dict:
    job = {
        "project_id": 705,
        "source_url": "https://www.timotxt.com/0404595507/",
        "domain": "timotxt.com",
        "url_template": "https://www.timotxt.com/{id}/",
        "external_book_id": "0404595507",
        "timeout_sec": 20,
        "chrome_exe": "chrome.exe",
        "profile_dir": "profile",
    }
    job.update(extra)
    return job


def test_timotxt_toc_first_preserves_leading_zero_and_does_not_require_root(tmp_path: Path) -> None:
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    db = _FakeDb()
    transport = _FakeTransport({
        "https://www.timotxt.com/0404595507/dir": TOC_HTML,
        # If the /dir page has usable metadata, the flaky root page is not even needed.
        "https://www.timotxt.com/0404595507/": CF_HTML,
    })

    result = worker._process_job_without_navigation(
        db=db,
        job=_job(),
        mode=HTTP_DIRECT,
        http_transport=transport,
        ext=None,
    )

    assert transport.urls == ["https://www.timotxt.com/0404595507/dir"]
    assert result["external_book_id"] == "0404595507"
    assert result["book_url"] == "https://www.timotxt.com/0404595507/"
    assert result["toc_count"] == 2
    assert db.upserts[0]["external_book_id"] == "0404595507"
    assert db.toc_replacements[0][1] == "https://www.timotxt.com/0404595507/dir"


def test_timotxt_existing_source_refresh_reuses_saved_metadata_and_skips_flaky_root(tmp_path: Path) -> None:
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    db = _FakeDb(existing_title="Сохраненное название")
    toc_without_title = """
    <html><body><ul class="all">
      <li><a href="/0404595507/1.html">第1章</a></li>
      <li><a href="/0404595507/2.html">第2章</a></li>
    </ul></body></html>
    """
    transport = _FakeTransport({
        "https://www.timotxt.com/0404595507/dir": toc_without_title,
        # A normal manual TOC refresh of an already saved source must not touch root.
        "https://www.timotxt.com/0404595507/": CF_HTML,
    })

    result = worker._process_job_without_navigation(
        db=db,
        job=_job(),
        mode=HTTP_DIRECT,
        http_transport=transport,
        ext=None,
    )

    assert transport.urls == ["https://www.timotxt.com/0404595507/dir"]
    assert result["probe_only"] is False
    assert result["toc_count"] == 2
    assert result["external_book_id"] == "0404595507"
    assert db.upserts[0]["cn_title"] == "Сохраненное название"


def test_timotxt_probe_reuses_saved_metadata_and_skips_flaky_root(tmp_path: Path) -> None:
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    db = _FakeDb(existing_title="Сохраненное название")
    toc_without_title = """
    <html><body><ul class="all">
      <li><a href="/0404595507/1.html">第1章</a></li>
    </ul></body></html>
    """
    transport = _FakeTransport({
        "https://www.timotxt.com/0404595507/dir": toc_without_title,
        "https://www.timotxt.com/0404595507/": CF_HTML,
    })

    result = worker._process_job_without_navigation(
        db=db,
        job=_job(probe_only=True, source_book_id=55),
        mode=HTTP_DIRECT,
        http_transport=transport,
        ext=None,
    )

    assert transport.urls == ["https://www.timotxt.com/0404595507/dir"]
    assert result["probe_only"] is True
    assert result["external_book_id"] == "0404595507"
    assert result["toc_source_url"] == "https://www.timotxt.com/0404595507/dir"
    assert len(result["toc_entries"]) == 1


def test_non_navigation_transport_rejects_cloudflare_body(tmp_path: Path) -> None:
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    db = _FakeDb()
    transport = _FakeTransport({
        "https://www.timotxt.com/0404595507/dir": CF_HTML,
        "https://www.timotxt.com/0404595507/": CF_HTML,
    })

    with pytest.raises(RuntimeError, match="Cloudflare/verify"):
        worker._process_job_without_navigation(
            db=db,
            job=_job(),
            mode=HTTP_DIRECT,
            http_transport=transport,
            ext=None,
        )



def test_timotxt_toc_extraction_survives_wrapper_change_and_chinese_titles() -> None:
    from full_cycle_app.sources.parsers.site_profiles import extract_timotxt_toc_entries

    html = """
    <html><body>
      <h1>漫威之最後的天使 章節列表</h1>
      <div class="latest">
        <a href="/0106158592/221.html">第二百二十一章 大结局</a>
      </div>
      <div class="chapter-grid">
        <a href="/0106158592/1.html">第一章:梦醒,物非人也非</a>
        <a href="/0106158592/2.html">第二章:自由的路</a>
        <a href="/0106158592/221.html">第二百二十一章 大结局</a>
        <a href="/other/3.html">第三章 别的书</a>
      </div>
    </body></html>
    """

    entries = extract_timotxt_toc_entries(
        html,
        base_url="https://www.timotxt.com/0106158592/dir",
    )

    assert [item["num"] for item in entries] == [1, 2, 221]
    assert entries[0]["url"] == "https://www.timotxt.com/0106158592/1.html"
    assert entries[-1]["title"] == "第二百二十一章 大结局"


def test_timotxt_profile_has_non_ul_all_readiness_fallback() -> None:
    from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile

    profile = get_site_parser_profile("timotxt.com")
    assert profile is not None
    assert "a[href$='.html']" in profile.toc_wait_css
    assert "a[href$='.html']" in profile.toc_link_css

def test_active_batch_callers_keep_external_id_as_string() -> None:
    root = Path(__file__).resolve().parents[1]
    controller = (root / "src/full_cycle_app/sources/parsers/controller.py").read_text(encoding="utf-8")
    discovery = (root / "src/full_cycle_app/ui/main_window/source_discovery.py").read_text(encoding="utf-8")
    monitoring = (root / "src/full_cycle_app/ui/main_window/source_monitoring.py").read_text(encoding="utf-8")

    assert '"external_book_id": self._request.external_book_id' in controller
    assert 'int(self._request.external_book_id)' not in controller
    assert '"external_book_id": request.external_book_id' in discovery
    assert 'int(request.external_book_id)' not in discovery
    assert '"external_book_id": request.external_book_id' in monitoring
    assert 'int(request.external_book_id)' not in monitoring


def test_timotxt_batch_transport_plan_never_constructs_chrome(tmp_path: Path, monkeypatch) -> None:
    import full_cycle_app.sources.parsers.batch_catalog_worker as module

    class _RunDb:
        def __init__(self, _path) -> None:
            pass

        def close(self) -> None:
            return None

    class _ForbiddenChrome:
        def __init__(self, *args, **kwargs) -> None:
            raise AssertionError("Timotxt HTTP-only plan must not construct Chrome")

    monkeypatch.setattr(module, "ChineseProjectsDatabase", _RunDb)
    monkeypatch.setattr(module, "SafeManagerExternalChromeSession", _ForbiddenChrome)

    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3", jobs=[_job()])
    calls: list[str] = []

    def direct_only(*, db, job, mode, http_transport, ext):
        calls.append(mode)
        assert mode == HTTP_DIRECT
        assert ext is None
        return {
            "project_id": int(job["project_id"]),
            "project_source_id": 0,
            "book_id": 77,
            "toc_count": 2,
            "source_url": job["source_url"],
            "book_url": job["source_url"],
            "domain": job["domain"],
            "external_book_id": job["external_book_id"],
            "transport_mode": mode,
            "probe_only": False,
        }

    monkeypatch.setattr(worker, "_process_job_without_navigation", direct_only)
    monkeypatch.setattr(
        worker,
        "_process_job_browser_nav",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("BROWSER_NAV must not run")),
    )

    worker.run_batch({"jobs": [_job()]})

    assert calls == [HTTP_DIRECT]


def test_timotxt_http_catalog_accepts_normal_toc_with_benign_cloudflare_asset(tmp_path: Path) -> None:
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    db = _FakeDb()
    html = """
    <html>
      <head>
        <title>零号测试书</title>
        <script src="/cdn-cgi/scripts/7d0fa10a/cloudflare-static/rocket-loader.min.js"></script>
      </head>
      <body>
        <h1>零号测试书</h1>
        <ul class="all">
          <li><a href="/0404595507/1.html">第1章 开始</a></li>
          <li><a href="/0404595507/2.html">第2章 继续</a></li>
        </ul>
      </body>
    </html>
    """
    transport = _FakeTransport({
        "https://www.timotxt.com/0404595507/dir": html,
    })

    result = worker._process_job_without_navigation(
        db=db,
        job=_job(),
        mode=HTTP_DIRECT,
        http_transport=transport,
        ext=None,
    )

    assert transport.urls == ["https://www.timotxt.com/0404595507/dir"]
    assert result["toc_count"] == 2


def test_timotxt_root_with_real_book_content_beats_benign_verification_strings() -> None:
    from full_cycle_app.sources.parsers.site_runtime import get_site_runtime

    html = """
    <html><head><title>我在漫威掄魔杖</title>
      <script src="/cdn-cgi/scripts/cloudflare-static/rocket-loader.min.js"></script>
    </head><body>
      <h1>我在漫威掄魔杖</h1>
      <a href="/1302454676/dir">查看目錄</a>
      <a href="/1302454676/567.html">第五百六十七章 約翰</a>
      <a href="/1302454676/566.html">第五百六十六章 長椅</a>
    </body></html>
    """
    site = get_site_runtime("timotxt.com")
    assert site.looks_like_verification(
        html, page_url="https://www.timotxt.com/1302454676/"
    ) is False


def test_timotxt_dir_supplies_book_metadata_without_root_request(tmp_path: Path) -> None:
    worker = SourceCatalogBatchWorker(tmp_path / "db.sqlite3")
    db = _FakeDb()
    html = """
    <html><head><title>我在漫威掄魔杖章節列表 - 提莫書屋</title></head><body>
      <h1>我在漫威掄魔杖 章節列表</h1>
      <div>作者 / 南山豆稀 分類：其他 章節： 2</div>
      <div class="all">
        <a href="/0404595507/1.html">第一章 開始</a>
        <a href="/0404595507/2.html">第二章 繼續</a>
      </div>
    </body></html>
    """
    transport = _FakeTransport({
        "https://www.timotxt.com/0404595507/dir": html,
    })

    result = worker._process_job_without_navigation(
        db=db, job=_job(), mode=HTTP_DIRECT, http_transport=transport, ext=None
    )

    assert transport.urls == ["https://www.timotxt.com/0404595507/dir"]
    assert result["toc_count"] == 2
    assert result["book_url"] == "https://www.timotxt.com/0404595507/"
    assert db.upserts[0]["cn_title"] == "我在漫威掄魔杖"


def test_timotxt_profile_keeps_canonical_root_trailing_slash() -> None:
    from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile

    profile = get_site_parser_profile("timotxt.com")
    assert profile is not None
    assert profile.format_book_url("1302454676") == "https://www.timotxt.com/1302454676/"
    assert profile.format_toc_url("1302454676") == "https://www.timotxt.com/1302454676/dir"
