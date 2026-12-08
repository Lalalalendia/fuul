from __future__ import annotations

from typing import Any
import re


class TagsOperations:
    def _detect_tag_lang(self, raw_value: str) -> str:
        s = str(raw_value or "").strip()
        if not s:
            return ""
        if re.search(r"[\u4e00-\u9fff]", s):
            return "zh"
        if re.search(r"[а-яА-ЯёЁ]", s):
            return "ru"
        if re.search(r"[a-zA-Z]", s):
            return "en"
        return "other"


    def _build_main_tag_key(self, *, cn_value: str = "", en_value: str = "", ru_value: str = "") -> str:
        key = str(ru_value or en_value or cn_value or "").strip().lower()
        key = re.sub(r"\s+", " ", key)
        return key.strip()


    def create_main_tag(self, *, cn_value: str = "", en_value: str = "", ru_value: str = "") -> int:
        normalized_key = self._build_main_tag_key(
            cn_value=cn_value,
            en_value=en_value,
            ru_value=ru_value,
        )

        row = None
        if normalized_key:
            row = self.fetchone(
                """
                SELECT id
                FROM main_tags
                WHERE normalized_key = ?
                LIMIT 1
                """,
                (normalized_key,),
            )
        if row:
            return int(row["id"])

        cur = self.execute(
            """
            INSERT INTO main_tags(
                cn_value,
                en_value,
                ru_value,
                normalized_key
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                str(cn_value or "").strip(),
                str(en_value or "").strip(),
                str(ru_value or "").strip(),
                normalized_key,
            ),
            commit=True,
        )
        return int(cur.lastrowid or 0)


    def update_main_tag_values(
        self,
        *,
        main_tag_id: int,
        cn_value: str,
        en_value: str,
        ru_value: str,
    ) -> None:
        normalized_key = self._build_main_tag_key(
            cn_value=cn_value,
            en_value=en_value,
            ru_value=ru_value,
        )
        self.execute(
            """
            UPDATE main_tags
            SET
                cn_value = ?,
                en_value = ?,
                ru_value = ?,
                normalized_key = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                str(cn_value or "").strip(),
                str(en_value or "").strip(),
                str(ru_value or "").strip(),
                normalized_key,
                int(main_tag_id or 0),
            ),
            commit=True,
        )


    def _get_or_create_alias_id(self, raw_value: str, normalized_value: str) -> int:
        raw_value = str(raw_value or "").strip()
        normalized_value = str(normalized_value or "").strip()
        if not normalized_value:
            return 0

        row = self.fetchone(
            """
            SELECT id, main_tag_id, lang, raw_value
            FROM tag_aliases
            WHERE normalized_value = ?
            LIMIT 1
            """,
            (normalized_value,),
        )
        if row:
            alias_id = int(row["id"] or 0)
            main_tag_id = int(row["main_tag_id"] or 0)

            # Если alias уже есть, но он отвязан — создаём main_tag и привязываем
            if alias_id > 0 and main_tag_id <= 0:
                lang = str(row["lang"] or self._detect_tag_lang(raw_value) or "").strip().lower()
                source_text = raw_value or str(row["raw_value"] or "").strip()

                if lang == "zh":
                    new_main_id = self.create_main_tag(cn_value=source_text, en_value="", ru_value="")
                elif lang == "ru":
                    new_main_id = self.create_main_tag(cn_value="", en_value="", ru_value=source_text)
                elif lang == "en":
                    new_main_id = self.create_main_tag(cn_value="", en_value=source_text, ru_value="")
                else:
                    new_main_id = self.create_main_tag(cn_value=source_text, en_value="", ru_value="")

                if new_main_id > 0:
                    self.attach_alias_to_main_tag(alias_id, new_main_id)

            return alias_id

        lang = self._detect_tag_lang(raw_value)

        # Для нового alias сразу создаём основной тег
        if lang == "zh":
            main_tag_id = self.create_main_tag(cn_value=raw_value, en_value="", ru_value="")
        elif lang == "ru":
            main_tag_id = self.create_main_tag(cn_value="", en_value="", ru_value=raw_value)
        elif lang == "en":
            main_tag_id = self.create_main_tag(cn_value="", en_value=raw_value, ru_value="")
        else:
            main_tag_id = self.create_main_tag(cn_value=raw_value, en_value="", ru_value="")

        cur = self.execute(
            """
            INSERT INTO tag_aliases(
                raw_value,
                normalized_value,
                lang,
                main_tag_id
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                raw_value,
                normalized_value,
                lang,
                int(main_tag_id or 0) if int(main_tag_id or 0) > 0 else None,
            ),
            commit=True,
        )
        return int(cur.lastrowid or 0)


    def attach_alias_to_main_tag(self, alias_id: int, main_tag_id: int | None) -> None:
        self.execute(
            """
            UPDATE tag_aliases
            SET
                main_tag_id = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                None if main_tag_id in (None, 0) else int(main_tag_id),
                int(alias_id or 0),
            ),
            commit=True,
        )


    def repair_unbound_aliases(self) -> dict:
        def _tx() -> dict:
            rows = self.fetchall(
                """
                SELECT
                    id,
                    raw_value,
                    normalized_value,
                    lang,
                    main_tag_id
                FROM tag_aliases
                WHERE COALESCE(main_tag_id, 0) <= 0
                ORDER BY id ASC
                """
            )

            repaired = 0
            skipped = 0
            created_main_ids: list[int] = []

            for row in rows:
                alias_id = int(row["id"] or 0)
                raw_value = str(row["raw_value"] or "").strip()
                lang = str(row["lang"] or "").strip().lower()

                if alias_id <= 0 or not raw_value:
                    skipped += 1
                    continue

                if lang == "zh":
                    main_tag_id = self.create_main_tag(cn_value=raw_value, en_value="", ru_value="")
                elif lang == "ru":
                    main_tag_id = self.create_main_tag(cn_value="", en_value="", ru_value=raw_value)
                elif lang == "en":
                    main_tag_id = self.create_main_tag(cn_value="", en_value=raw_value, ru_value="")
                else:
                    main_tag_id = self.create_main_tag(cn_value=raw_value, en_value="", ru_value="")

                if int(main_tag_id or 0) <= 0:
                    skipped += 1
                    continue

                self.attach_alias_to_main_tag(alias_id, main_tag_id)
                repaired += 1
                created_main_ids.append(int(main_tag_id))

            return {
                "repaired": repaired,
                "skipped": skipped,
                "main_ids": created_main_ids,
            }

        result = self.run_in_transaction(_tx)
        print(
            f"[CHINA_DB] repair_unbound_aliases | repaired={result.get('repaired')} | skipped={result.get('skipped')}",
            flush=True,
        )
        return result


    def count_unbound_aliases(self) -> int:
        row = self.fetchone(
            """
            SELECT COUNT(*) AS cnt
            FROM tag_aliases
            WHERE COALESCE(main_tag_id, 0) <= 0
            """
        )
        return int((row["cnt"] if row else 0) or 0)


    def replace_book_tags(self, *, book_id: int, tags: list[str], normalize_fn) -> None:
        """
        Совместимость со старым кодом:
        теперь replace работает как безопасный merge и НЕ удаляет старые теги.

        Логика:
        - если у книги уже есть тот же alias -> не добавляем
        - если у нового alias есть main_tag_id и у книги уже есть любой alias
        с тем же main_tag_id -> не добавляем
        - иначе добавляем новую связь book -> alias
        """
        self.merge_book_tags(
            book_id=book_id,
            tags=tags,
            normalize_fn=normalize_fn,
        )


    def get_main_tags_missing_translations(self) -> list[dict]:
        """
        Возвращает main_tags, где нет ru или en
        """
        rows = self.fetchall(
            """
            SELECT id, cn_value, ru_value, en_value
            FROM main_tags
            WHERE
                TRIM(COALESCE(ru_value, '')) = ''
                OR TRIM(COALESCE(en_value, '')) = ''
            ORDER BY id
            """
        )
        return rows or []


    def export_main_tags_to_txt(self, path: str) -> int:
        rows = self.get_main_tags_missing_translations()

        lines = ["main_tag_id | CN | RU | EN"]

        for r in rows:
            mid = int(r["id"] or 0)
            cn = str(r["cn_value"] or "").strip()
            ru = str(r["ru_value"] or "").strip()
            en = str(r["en_value"] or "").strip()

            line = f"{mid} | {cn} | {ru} | {en}"
            lines.append(line)

        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        print(f"[TAGS] export done rows={len(rows)} path={path}", flush=True)
        return len(rows)


    def commit(self):
        try:
            self.conn.commit()
        except Exception as e:
            print(f"[CHINA_DB] commit error: {e}", flush=True)


    def import_main_tags_from_txt(self, path: str, overwrite: bool = False) -> dict:
        """
        overwrite=False → не перезаписывать существующие значения
        """

        result = {
            "total": 0,
            "updated_ru": 0,
            "updated_en": 0,
            "skipped": 0,
            "not_found": 0,
            "errors": 0,
        }

        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        for line in lines:
            line = line.strip()
            if not line or line.startswith("main_tag_id"):
                continue

            result["total"] += 1

            try:
                parts = [x.strip() for x in line.split("|")]
                if len(parts) < 4:
                    result["errors"] += 1
                    continue

                mid = int(parts[0])
                cn = parts[1]
                ru = parts[2]
                en = parts[3]

                row = self.fetchone(
                    "SELECT id, ru_value, en_value FROM main_tags WHERE id=?",
                    (mid,),
                )

                if not row:
                    result["not_found"] += 1
                    continue

                current_ru = str(row["ru_value"] or "").strip()
                current_en = str(row["en_value"] or "").strip()

                new_ru = current_ru
                new_en = current_en

                # RU
                if ru:
                    if overwrite or not current_ru:
                        new_ru = ru
                        result["updated_ru"] += 1

                # EN
                if en:
                    if overwrite or not current_en:
                        new_en = en
                        result["updated_en"] += 1

                self.execute(
                    """
                    UPDATE main_tags
                    SET ru_value = ?, en_value = ?
                    WHERE id = ?
                    """,
                    (new_ru, new_en, mid),
                )

            except Exception:
                result["errors"] += 1

        self.commit()

        print(f"[TAGS] import result: {result}", flush=True)
        return result


    def merge_book_tags(self, *, book_id: int, tags: list[str], normalize_fn) -> dict:
        book_id = int(book_id or 0)
        if book_id <= 0:
            return {
                "added_alias_ids": [],
                "skipped_same_alias": 0,
                "skipped_same_main": 0,
                "processed": 0,
            }

        def _tx() -> dict:
            # Что уже привязано к книге
            existing_rows = self.fetchall(
                """
                SELECT
                    ta.id AS alias_id,
                    ta.normalized_value,
                    ta.main_tag_id
                FROM book_tag_links btl
                JOIN tag_aliases ta
                ON ta.id = btl.tag_alias_id
                WHERE btl.book_id = ?
                """,
                (book_id,),
            )

            existing_alias_ids: set[int] = set()
            existing_norms: set[str] = set()
            existing_main_ids: set[int] = set()

            for row in existing_rows:
                alias_id = int(row["alias_id"] or 0)
                main_tag_id = int(row["main_tag_id"] or 0)
                normalized_value = str(row["normalized_value"] or "").strip()

                if alias_id > 0:
                    existing_alias_ids.add(alias_id)
                if normalized_value:
                    existing_norms.add(normalized_value)
                if main_tag_id > 0:
                    existing_main_ids.add(main_tag_id)

            seen_input_norms: set[str] = set()
            rows_to_insert: list[tuple[int, int]] = []

            added_alias_ids: list[int] = []
            skipped_same_alias = 0
            skipped_same_main = 0
            processed = 0

            for raw in tags or []:
                raw_value = str(raw or "").strip()
                if not raw_value:
                    continue

                normalized_value = str(normalize_fn(raw_value) or "").strip()
                if not normalized_value:
                    continue

                # Не обрабатываем дубль внутри одного входного списка
                if normalized_value in seen_input_norms:
                    continue
                seen_input_norms.add(normalized_value)

                processed += 1

                # Быстрый пропуск: у книги уже есть alias с таким normalized_value
                if normalized_value in existing_norms:
                    skipped_same_alias += 1
                    continue

                alias_id = self._get_or_create_alias_id(raw_value, normalized_value)
                if alias_id <= 0:
                    continue

                # На случай, если alias уже есть у книги, но normalized_value почему-то не попал в existing_norms
                if alias_id in existing_alias_ids:
                    skipped_same_alias += 1
                    continue

                alias_row = self.fetchone(
                    """
                    SELECT main_tag_id
                    FROM tag_aliases
                    WHERE id = ?
                    LIMIT 1
                    """,
                    (alias_id,),
                )
                main_tag_id = int((alias_row["main_tag_id"] if alias_row else 0) or 0)

                # Если у книги уже есть такой смысловой тег — новый alias не привязываем
                if main_tag_id > 0 and main_tag_id in existing_main_ids:
                    skipped_same_main += 1
                    continue

                rows_to_insert.append((book_id, alias_id))
                added_alias_ids.append(alias_id)

                existing_alias_ids.add(alias_id)
                existing_norms.add(normalized_value)
                if main_tag_id > 0:
                    existing_main_ids.add(main_tag_id)

            if rows_to_insert:
                self.executemany(
                    """
                    INSERT OR IGNORE INTO book_tag_links(book_id, tag_alias_id)
                    VALUES (?, ?)
                    """,
                    rows_to_insert,
                )

            return {
                "added_alias_ids": added_alias_ids,
                "skipped_same_alias": skipped_same_alias,
                "skipped_same_main": skipped_same_main,
                "processed": processed,
            }

        return self.run_in_transaction(_tx)


    def get_book_tags(self, book_id: int) -> list[dict]:
        rows = self.fetchall(
            """
            SELECT
                ta.id AS alias_id,
                ta.raw_value,
                ta.normalized_value,
                ta.lang,
                ta.main_tag_id,
                COALESCE(mt.cn_value, '') AS main_cn_value,
                COALESCE(mt.en_value, '') AS main_en_value,
                COALESCE(mt.ru_value, '') AS main_ru_value
            FROM book_tag_links btl
            JOIN tag_aliases ta
            ON ta.id = btl.tag_alias_id
            LEFT JOIN main_tags mt
            ON mt.id = ta.main_tag_id
            WHERE btl.book_id = ?
            ORDER BY
                COALESCE(NULLIF(mt.ru_value, ''), NULLIF(mt.en_value, ''), NULLIF(mt.cn_value, ''), ta.raw_value) COLLATE NOCASE ASC,
                ta.id ASC
            """,
            (int(book_id or 0),),
        )
        return [dict(r) for r in rows]


    def get_book_tags_display(self, book_id: int) -> str:
        rows = self.get_book_tags(book_id)
        out: list[str] = []
        seen: set[str] = set()

        for row in rows:
            name = str(
                row.get("main_ru_value")
                or row.get("main_en_value")
                or row.get("main_cn_value")
                or row.get("raw_value")
                or ""
            ).strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(name)

        return " | ".join(out)


    def get_all_tags_overview(self, *, search: str = "") -> list[dict]:
        where_sql = ""
        params: list[Any] = []

        s = str(search or "").strip()
        if s:
            like = f"%{s}%"
            where_sql = """
            WHERE
                ta.raw_value LIKE ?
                OR ta.normalized_value LIKE ?
                OR mt.cn_value LIKE ?
                OR mt.en_value LIKE ?
                OR mt.ru_value LIKE ?
            """
            params.extend([like, like, like, like, like])

        rows = self.fetchall(
            f"""
            SELECT
                ta.id AS id,
                ta.raw_value,
                ta.normalized_value,
                ta.lang,
                ta.main_tag_id,
                COALESCE(mt.cn_value, '') AS main_cn_value,
                COALESCE(mt.en_value, '') AS main_en_value,
                COALESCE(mt.ru_value, '') AS main_ru_value,
                (
                    SELECT COUNT(*)
                    FROM book_tag_links btl
                    WHERE btl.tag_alias_id = ta.id
                ) AS books_count
            FROM tag_aliases ta
            LEFT JOIN main_tags mt
            ON mt.id = ta.main_tag_id
            {where_sql}
            ORDER BY
                COALESCE(NULLIF(mt.ru_value, ''), NULLIF(mt.en_value, ''), NULLIF(mt.cn_value, ''), ta.raw_value) COLLATE NOCASE ASC,
                ta.id ASC
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]


    def get_books_by_tag(self, alias_id: int) -> list[dict]:
        rows = self.fetchall(
            """
            SELECT
                b.id,
                b.cn_title,
                b.ru_title,
                b.en_title,
                b.chapter_count,
                b.rulate_url,
                b.rulate_status,
                COALESCE(GROUP_CONCAT(DISTINCT NULLIF(bs.domain, '')), '') AS domains,
                COALESCE(
                    (
                        SELECT s1.book_url
                        FROM book_sources s1
                        WHERE s1.book_id = b.id
                        ORDER BY s1.is_primary DESC, s1.id ASC
                        LIMIT 1
                    ),
                    ''
                ) AS source_url
            FROM book_tag_links btl
            JOIN books b
            ON b.id = btl.book_id
            LEFT JOIN book_sources bs
            ON bs.book_id = b.id
            WHERE btl.tag_alias_id = ?
            GROUP BY
                b.id,
                b.cn_title,
                b.ru_title,
                b.en_title,
                b.chapter_count,
                b.rulate_url,
                b.rulate_status
            ORDER BY
                CASE
                    WHEN TRIM(COALESCE(b.ru_title, '')) <> '' THEN b.ru_title
                    ELSE b.cn_title
                END COLLATE NOCASE ASC,
                b.id DESC
            """,
            (int(alias_id or 0),),
        )

        out = [dict(r) for r in rows]
        for row in out:
            row["tags_display"] = self.get_book_tags_display(int(row.get("id") or 0))
        return out


    def get_similar_tags(
        self,
        alias_id: int,
        *,
        limit: int = 30,
        min_shared_books: int = 1,
    ) -> list[dict]:
        alias_id = int(alias_id or 0)
        limit = max(1, int(limit or 30))
        min_shared_books = max(1, int(min_shared_books or 1))

        base_row = self.fetchone(
            """
            SELECT
                ta.id,
                ta.raw_value,
                ta.normalized_value,
                ta.lang,
                ta.main_tag_id,
                COALESCE(mt.cn_value, '') AS main_cn_value,
                COALESCE(mt.en_value, '') AS main_en_value,
                COALESCE(mt.ru_value, '') AS main_ru_value
            FROM tag_aliases ta
            LEFT JOIN main_tags mt
            ON mt.id = ta.main_tag_id
            WHERE ta.id = ?
            LIMIT 1
            """,
            (alias_id,),
        )
        if not base_row:
            return []

        rows = self.fetchall(
            """
            WITH base_books AS (
                SELECT DISTINCT btl.book_id
                FROM book_tag_links btl
                WHERE btl.tag_alias_id = ?
            ),
            base_total AS (
                SELECT COUNT(*) AS cnt
                FROM base_books
            ),
            candidate_totals AS (
                SELECT
                    btl.tag_alias_id AS candidate_alias_id,
                    COUNT(DISTINCT btl.book_id) AS candidate_books_count
                FROM book_tag_links btl
                GROUP BY btl.tag_alias_id
            ),
            shared_counts AS (
                SELECT
                    btl.tag_alias_id AS candidate_alias_id,
                    COUNT(DISTINCT btl.book_id) AS shared_books_count
                FROM book_tag_links btl
                JOIN base_books bb
                ON bb.book_id = btl.book_id
                WHERE btl.tag_alias_id <> ?
                GROUP BY btl.tag_alias_id
            )
            SELECT
                ta.id,
                ta.raw_value,
                ta.normalized_value,
                ta.lang,
                ta.main_tag_id,
                COALESCE(mt.cn_value, '') AS main_cn_value,
                COALESCE(mt.en_value, '') AS main_en_value,
                COALESCE(mt.ru_value, '') AS main_ru_value,
                sc.shared_books_count,
                ct.candidate_books_count,
                (SELECT cnt FROM base_total) AS base_books_count,
                CASE
                    WHEN (SELECT cnt FROM base_total) > 0
                    THEN CAST(sc.shared_books_count AS REAL) / CAST((SELECT cnt FROM base_total) AS REAL)
                    ELSE 0.0
                END AS overlap_ratio,
                CASE
                    WHEN ((SELECT cnt FROM base_total) + ct.candidate_books_count - sc.shared_books_count) > 0
                    THEN CAST(sc.shared_books_count AS REAL)
                        / CAST(((SELECT cnt FROM base_total) + ct.candidate_books_count - sc.shared_books_count) AS REAL)
                    ELSE 0.0
                END AS jaccard_score
            FROM shared_counts sc
            JOIN candidate_totals ct
            ON ct.candidate_alias_id = sc.candidate_alias_id
            JOIN tag_aliases ta
            ON ta.id = sc.candidate_alias_id
            LEFT JOIN main_tags mt
            ON mt.id = ta.main_tag_id
            WHERE sc.shared_books_count >= ?
            ORDER BY
                jaccard_score DESC,
                shared_books_count DESC,
                COALESCE(NULLIF(mt.ru_value, ''), NULLIF(mt.en_value, ''), NULLIF(mt.cn_value, ''), ta.raw_value) COLLATE NOCASE ASC
            LIMIT ?
            """,
            (alias_id, alias_id, min_shared_books, limit),
        )

        return [dict(r) for r in rows]


    def get_similar_books_by_tags(self, book_id: int, limit: int = 20) -> list[dict]:
        rows = self.fetchall(
            """
            WITH base_aliases AS (
                SELECT
                    ta.id AS alias_id,
                    COALESCE(ta.main_tag_id, 0) AS main_tag_id
                FROM book_tag_links btl
                JOIN tag_aliases ta
                ON ta.id = btl.tag_alias_id
                WHERE btl.book_id = ?
            ),
            shared AS (
                SELECT
                    btl2.book_id AS other_book_id,
                    COUNT(
                        DISTINCT CASE
                            WHEN COALESCE(ta2.main_tag_id, 0) > 0 THEN 'm:' || ta2.main_tag_id
                            ELSE 'a:' || ta2.id
                        END
                    ) AS shared_count
                FROM book_tag_links btl2
                JOIN tag_aliases ta2
                ON ta2.id = btl2.tag_alias_id
                WHERE btl2.book_id <> ?
                AND (
                    ta2.id IN (SELECT alias_id FROM base_aliases)
                    OR (
                        COALESCE(ta2.main_tag_id, 0) > 0
                        AND ta2.main_tag_id IN (
                            SELECT main_tag_id
                            FROM base_aliases
                            WHERE main_tag_id > 0
                        )
                    )
                )
                GROUP BY btl2.book_id
            )
            SELECT
                b.id,
                b.cn_title,
                b.ru_title,
                b.en_title,
                b.chapter_count,
                b.rulate_url,
                b.rulate_status,
                s.shared_count
            FROM shared s
            JOIN books b
            ON b.id = s.other_book_id
            ORDER BY
                s.shared_count DESC,
                b.chapter_count DESC,
                b.id DESC
            LIMIT ?
            """,
            (int(book_id or 0), int(book_id or 0), int(limit or 20)),
        )

        out = [dict(r) for r in rows]
        for row in out:
            row["shared_tags_display"] = self.get_book_tags_display(int(row.get("id") or 0))
        return out     

