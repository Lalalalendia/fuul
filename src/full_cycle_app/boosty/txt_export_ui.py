"""Asynchronous offline TXT export for Boosty manager and preparation dialog."""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal

from .txt_export import export_boosty_parts_txt, export_saved_boosty_parts_txt


class BoostyTxtExportWorker(QThread):
    exported = pyqtSignal(object)
    failed = pyqtSignal(str)
    progressed = pyqtSignal(int, int)

    def __init__(self, *, destination, book_title, rulate_book_id=0,
                 creator_slug="", project_id=0, account_id=0,
                 store=None, post_ids=None, planned_posts=None, level_names=None, parent=None):
        super().__init__(parent)
        self.destination = destination
        self.book_title = str(book_title)
        self.rulate_book_id = int(rulate_book_id or 0)
        self.creator_slug = str(creator_slug or "")
        self.project_id = int(project_id or 0)
        self.account_id = int(account_id or 0)
        self.store = store
        self.post_ids = list(post_ids) if post_ids is not None else None
        self.planned_posts = list(planned_posts) if planned_posts is not None else None
        self.level_names = dict(level_names or {})

    def run(self):
        try:
            settings = dict(
                destination=self.destination,
                project_id=self.project_id,
                account_id=self.account_id,
                book_title=self.book_title,
                rulate_book_id=self.rulate_book_id,
                creator_slug=self.creator_slug,
                progress=lambda done, total: self.progressed.emit(done, total),
            )
            if self.post_ids is not None and self.store is not None:
                result = export_saved_boosty_parts_txt(
                    self.store, post_ids=self.post_ids, **settings,
                )
            elif self.planned_posts is not None:
                result = export_boosty_parts_txt(
                    self.planned_posts, level_names=self.level_names, **settings,
                )
            else:
                raise ValueError("Не выбраны части для экспорта")
            self.exported.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
