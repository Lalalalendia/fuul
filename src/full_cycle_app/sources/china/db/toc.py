from __future__ import annotations

from full_cycle_app.sources.chapter_order import canonicalize_numbered_chapter_sequence


class TocOperations:
    def replace_book_toc_entries(
        self,
        *,
        book_id: int,
        source_url: str,
        entries: list[dict],
    ) -> int:
        """Replace a book TOC and return the number of rows actually persisted.

        URL is the TOC identity.  Equal adjacent titles are allowed because real
        catalogues can legitimately contain repeated chapter titles.
        """
        book_id = int(book_id or 0)
        source_url = str(source_url or "").strip()

        def _tx() -> int:
            self.execute(
                "DELETE FROM book_toc_entries WHERE book_id = ?",
                (book_id,),
            )

            seen_urls: set[str] = set()
            cleaned_entries: list[dict] = []
            for item in entries or []:
                chapter_title = str(item.get("title") or "").strip()
                chapter_url = str(item.get("url") or "").strip()
                if not chapter_title or not chapter_url or chapter_url in seen_urls:
                    continue
                seen_urls.add(chapter_url)
                cleaned_entries.append({"title": chapter_title, "url": chapter_url})

            rows: list[tuple] = []
            ordered_entries, _order_analysis = canonicalize_numbered_chapter_sequence(cleaned_entries)
            for item in ordered_entries:
                chapter_title = str(item.get("title") or "").strip()
                chapter_url = str(item.get("url") or "").strip()
                rows.append(
                    (
                        book_id,
                        source_url,
                        len(rows) + 1,
                        chapter_title,
                        chapter_url,
                    )
                )

            if rows:
                self.executemany(
                    """
                    INSERT INTO book_toc_entries(
                        book_id,
                        source_url,
                        chapter_index,
                        chapter_title,
                        chapter_url
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            return len(rows)

        return int(self.run_in_transaction(_tx) or 0)

    def set_book_chapter_count(self, book_id: int, chapter_count: int) -> None:
        """Synchronize the aggregate book count with a verified persisted TOC."""
        self.execute(
            """
            UPDATE books
            SET chapter_count = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (max(0, int(chapter_count or 0)), int(book_id or 0)),
            commit=True,
        )

    def get_book_toc_entries(self, book_id: int) -> list[dict]:
        rows = self.fetchall(
            """
            SELECT
                id,
                book_id,
                source_url,
                chapter_index,
                chapter_title,
                chapter_url,
                created_at,
                updated_at
            FROM book_toc_entries
            WHERE book_id = ?
            ORDER BY chapter_index ASC, id ASC
            """,
            (int(book_id or 0),),
        )
        seen_urls: set[str] = set()
        result: list[dict] = []
        for r in rows:
            d = dict(r)
            url = str(d.get("chapter_url") or "").strip()
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            result.append(d)
        return result
