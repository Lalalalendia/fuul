from pathlib import Path


BATCH_PATH = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "sources" / "parsers" / "batch_catalog_worker.py"
CONTROLLER_PATH = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "sources" / "parsers" / "controller.py"


def test_catalog_transport_cascades_without_eager_chrome() -> None:
    # Защищает HTTP_DIRECT -> BROWSER_FETCH -> BROWSER_NAV и ленивый запуск Chrome для TOC batch.
    source = BATCH_PATH.read_text(encoding="utf-8")
    assert "_process_job_without_navigation" in source
    assert "mode=HTTP_DIRECT" in source
    assert "mode=BROWSER_FETCH" in source
    assert "_process_job_browser_nav" in source
    assert "def ensure_external_session" in source
    assert "Chrome ready after HTTP fallback" in source
    assert "if not chrome_exe:\n                    for job in group_jobs" not in source


def test_single_catalog_uses_same_http_first_transport() -> None:
    # Проверяет, что одиночный catalog flow больше не возвращается к browser-only scan worker.
    source = CONTROLLER_PATH.read_text(encoding="utf-8")
    assert "SourceCatalogBatchWorker" in source
    assert "SourceCatalogScanWorker" not in source
    assert "run_prepared" in source
    assert '"fetch_mode": "http_first"' in source
