from full_cycle_app.sources.parsers.http_transport import HTTP_DIRECT, SourceFetchResult, fetch_chunk_without_navigation


class _Transport:
    def fetch(self, url: str, *, timeout_sec: int = 20) -> SourceFetchResult:
        # Возвращает статическую chapter page для HTTP-first unit test.
        body = '<div id="content">' + ((f"Текст {url} ") * 20) + "</div>"
        return SourceFetchResult(html=body, final_url=url, mode=HTTP_DIRECT)


def test_chunk_can_complete_without_starting_browser() -> None:
    # Проверяет дешёвый полный chunk path, который не требует external Chrome session.
    pages, removed = fetch_chunk_without_navigation(
        [
            {"chapter_title": "Глава 1", "chapter_url": "https://example.test/1"},
            {"chapter_title": "Глава 2", "chapter_url": "https://example.test/2"},
        ],
        selectors={"content_css": "#content", "remove_css": []},
        mode=HTTP_DIRECT,
        http_transport=_Transport(),
        external_session=None,
    )
    assert len(pages) == 2
    assert removed == 0


def test_controller_uses_http_first_chunk_worker() -> None:
    # Защищает отдельную TOC/text transport policy: text parse теперь идёт через HTTP-first chunk worker.
    source = open("src/full_cycle_app/sources/parsers/controller.py", encoding="utf-8").read()
    assert "ChunkedChinaBookTextParseWorker" in source
    assert 'fetch_mode="http_first"' in source
    assert "chunk_finished.connect(self._on_parse_chunk_finished)" in source
