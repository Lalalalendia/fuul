from __future__ import annotations

from full_cycle_app.publishing.chapter_upload import ReimportChapterUploadFlow


class _ProbeFlow(ReimportChapterUploadFlow):
    def __init__(self):
        # Записывает только порядок high-level donor шагов без Playwright runtime.
        super().__init__(log=lambda _message: None, check_stop=lambda: None, goto=lambda *_args, **_kwargs: None)
        self.events: list[str] = []
        self.wait_results = [False, True]

    def update_meta_and_prepare_chapter(self, page, **kwargs) -> None:
        # Фиксирует donor metadata/source bridge как первый этап перевыкладки.
        self.events.append("prepare")

    def open_edit(self, page) -> None:
        # Фиксирует вход в translation editor со страницы существующей главы.
        self.events.append("open_edit")

    def insert_text_and_save(self, page, html_text: str, attempt: int) -> None:
        # Фиксирует donor CKEditor sendTranslate попытку.
        self.events.append(f"insert:{attempt}")

    def wait_text_saved(self, page) -> bool:
        # Возвращает false на первой donor-проверке и true после единственного retry.
        self.events.append("verify")
        return self.wait_results.pop(0)


def test_reupload_retries_only_translation_insert_like_old_reimport() -> None:
    # Защищает proven reimport sequence: metadata bridge один раз, затем максимум две вставки перевода.
    flow = _ProbeFlow()
    flow.reupload(
        object(),
        chapter_url="https://tl.rulate.ru/book/1/2",
        new_title="Глава 2",
        html_text="<p>Текст</p>",
        chapter_status="3",
        is_paid=True,
        is_delayed=False,
    )
    assert flow.events == [
        "prepare",
        "open_edit",
        "insert:1",
        "verify",
        "open_edit",
        "insert:2",
        "verify",
    ]


def test_reimport_flow_keeps_donor_selectors_and_source_bridge() -> None:
    # Защищает ключевые selectors старого chapter_upload_worker от случайной замены новым uploader flow.
    from pathlib import Path

    text = Path("src/full_cycle_app/publishing/chapter_upload.py").read_text(encoding="utf-8")
    assert "#Chapter_title" in text
    assert "#Chapter_status" in text
    assert "input[id^='subscription_']" in text
    assert "input[id^='post_open_']" in text
    assert "#TextSource_text" in text
    assert "el.value = 'a'" in text
    assert "button:has-text('Далее')" in text
    assert "#set_translate" in text
    assert ".cke_wysiwyg_frame" in text
    assert "#sendTranslate" in text
