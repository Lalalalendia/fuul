from __future__ import annotations




class SourcesOperations:
    def add_or_update_source(
        self,
        *,
        book_id: int,
        domain: str,
        book_url: str,
        external_book_id: str,
        chapter_count: int = 0,
        is_primary: bool = False,
        last_scan_status: str = "ok",
        last_error: str = "",
    ) -> int:
        domain = (domain or "").strip().lower()
        book_url = (book_url or "").strip()
        external_book_id = (external_book_id or "").strip()

        existing = self.fetchone(
            """
            SELECT id
            FROM book_sources
            WHERE book_id = ?
              AND book_url = ?
            LIMIT 1
            """,
            (int(book_id or 0), book_url),
        )

        if existing:
            source_id = int(existing["id"])
            self.execute(
                """
                UPDATE book_sources
                SET
                    domain = ?,
                    external_book_id = ?,
                    chapter_count = ?,
                    is_primary = ?,
                    last_seen_at = CURRENT_TIMESTAMP,
                    last_scan_status = ?,
                    last_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    domain,
                    external_book_id,
                    int(chapter_count or 0),
                    1 if is_primary else 0,
                    (last_scan_status or "").strip(),
                    (last_error or "").strip(),
                    source_id,
                ),
                commit=True,
            )
            return source_id

        cur = self.execute(
            """
            INSERT INTO book_sources(
                book_id,
                domain,
                book_url,
                external_book_id,
                chapter_count,
                is_primary,
                last_seen_at,
                last_scan_status,
                last_error
            )
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?)
            """,
            (
                int(book_id or 0),
                domain,
                book_url,
                external_book_id,
                int(chapter_count or 0),
                1 if is_primary else 0,
                (last_scan_status or "").strip(),
                (last_error or "").strip(),
            ),
            commit=True,
        )
        return int(cur.lastrowid or 0)


    def clear_book_sources(self, book_id: int) -> None:
        self.execute(
            "DELETE FROM book_sources WHERE book_id = ?",
            (int(book_id or 0),),
            commit=True,
        )


    def replace_book_sources(
        self,
        *,
        book_id: int,
        sources: list[dict],
        chapter_count: int = 0,
    ) -> None:
        book_id = int(book_id or 0)
        chapter_count = int(chapter_count or 0)

        def _tx():
            self.execute(
                "DELETE FROM book_sources WHERE book_id = ?",
                (book_id,),
            )

            seen_urls: set[str] = set()
            cleaned: list[dict] = []

            for src in sources or []:
                url = str(src.get("book_url") or "").strip()
                if not url:
                    continue
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                cleaned.append(src)

            for idx, src in enumerate(cleaned):
                self.add_or_update_source(
                    book_id=book_id,
                    domain=str(src.get("domain") or "").strip().lower(),
                    book_url=str(src.get("book_url") or "").strip(),
                    external_book_id=str(src.get("external_book_id") or "").strip() or str(idx + 1),
                    chapter_count=int(src.get("chapter_count") or chapter_count),
                    is_primary=bool(src.get("is_primary", idx == 0)),
                    last_scan_status=str(src.get("last_scan_status") or "manual"),
                    last_error=str(src.get("last_error") or ""),
                )

        self.run_in_transaction(_tx)


    def upsert_book_with_source(
        self,
        *,
        cn_title: str,
        title_normalized: str,
        domain: str,
        book_url: str,
        external_book_id: str,
        chapter_count: int,
        last_scan_status: str = "ok",
        last_error: str = "",
        rulate_status: str | None = None,
    ) -> tuple[int, bool]:
        domain = (domain or "").strip().lower()
        book_url = (book_url or "").strip()
        external_book_id = (external_book_id or "").strip()
        cn_title = (cn_title or "").strip()
        title_normalized = (title_normalized or "").strip()
        last_scan_status = (last_scan_status or "ok").strip().lower()
        last_error = (last_error or "").strip()
        rulate_status = None if rulate_status is None else str(rulate_status).strip().lower()

        def _tx() -> tuple[int, bool]:
            created = False

            book = self.find_duplicate_book(
                domain=domain,
                external_book_id=external_book_id,
                title_normalized=title_normalized,
                similarity_threshold=0.90,
            )

            incoming_title = cn_title
            incoming_is_real_title = bool(incoming_title) and not incoming_title.startswith("[BLOCKED]")

            if book:
                book_id = int(book["id"])
                old_cn_title = str(book.get("cn_title") or "").strip()
                old_title_normalized = str(book.get("title_normalized") or "").strip()
                old_rulate_status = str(book.get("rulate_status") or "unknown").strip().lower()

                should_replace_title = False
                if incoming_is_real_title:
                    if not old_cn_title:
                        should_replace_title = True
                    elif old_cn_title.startswith("[BLOCKED]"):
                        should_replace_title = True
                    elif title_normalized and not old_title_normalized:
                        should_replace_title = True

                new_cn_title = incoming_title if should_replace_title else old_cn_title
                new_title_normalized = (
                    title_normalized
                    if (incoming_is_real_title and title_normalized)
                    else old_title_normalized
                )

                final_rulate_status = old_rulate_status
                if rulate_status is not None:
                    final_rulate_status = rulate_status

                self.execute(
                    """
                    UPDATE books
                    SET
                        cn_title = ?,
                        title_normalized = ?,
                        chapter_count = CASE
                            WHEN ? > COALESCE(chapter_count, 0) THEN ?
                            ELSE COALESCE(chapter_count, 0)
                        END,
                        rulate_status = ?,
                        updated_at = CURRENT_TIMESTAMP,
                        last_checked_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        new_cn_title,
                        new_title_normalized,
                        int(chapter_count or 0),
                        int(chapter_count or 0),
                        final_rulate_status,
                        book_id,
                    ),
                )
            else:
                book_id = self.create_book(
                    cn_title=incoming_title,
                    title_normalized=title_normalized,
                    chapter_count=chapter_count,
                    rulate_status=(rulate_status or "unknown"),
                )
                created = True
                print(
                    f"[CHINA_DB] new book created | "
                    f"book_id={book_id} | title_normalized={title_normalized!r} | "
                    f"domain={domain} | external_book_id={external_book_id}",
                    flush=True,
                )

            self.add_or_update_source(
                book_id=book_id,
                domain=domain,
                book_url=book_url,
                external_book_id=external_book_id,
                chapter_count=chapter_count,
                is_primary=True,
                last_scan_status=last_scan_status,
                last_error=last_error,
            )
            return book_id, created

        return self.run_in_transaction(_tx)
