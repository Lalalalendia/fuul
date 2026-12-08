from __future__ import annotations

from typing import Any
from difflib import SequenceMatcher


class BooksOperations:
    def get_books(self, *, search: str = "", status: str = "") -> list[dict]:
        where: list[str] = []
        params: list[Any] = []

        s = (search or "").strip()
        if s:
            like = f"%{s}%"
            where.append(
                """
                (
                    b.cn_title LIKE ?
                    OR b.ru_title LIKE ?
                    OR b.en_title LIKE ?
                    OR b.rulate_url LIKE ?
                    OR EXISTS (
                        SELECT 1
                        FROM book_sources s
                        WHERE s.book_id = b.id
                        AND (
                            s.domain LIKE ?
                            OR s.book_url LIKE ?
                            OR s.external_book_id LIKE ?
                        )
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM book_tag_links btl2
                        JOIN tag_aliases ta2
                        ON ta2.id = btl2.tag_alias_id
                        LEFT JOIN main_tags mt2
                        ON mt2.id = ta2.main_tag_id
                        WHERE btl2.book_id = b.id
                        AND (
                            ta2.raw_value LIKE ?
                            OR ta2.normalized_value LIKE ?
                            OR mt2.cn_value LIKE ?
                            OR mt2.en_value LIKE ?
                            OR mt2.ru_value LIKE ?
                        )
                    )
                )
                """
            )
            params.extend([like, like, like, like, like, like, like, like, like, like, like, like])

        st = (status or "").strip().lower()
        if st and st != "all":
            where.append("LOWER(COALESCE(b.rulate_status, 'unknown')) = ?")
            params.append(st)

        where_sql = ""
        if where:
            where_sql = "WHERE " + " AND ".join(where)

        rows = self.fetchall(
            f"""
            SELECT
                b.id,
                b.cn_title,
                b.ru_title,
                b.en_title,
                b.title_normalized,
                b.chapter_count,
                b.rulate_url,
                b.rulate_status,
                b.notes,
                b.created_at,
                b.updated_at,
                b.last_checked_at,
                COALESCE(
                    GROUP_CONCAT(DISTINCT NULLIF(bs.domain, '')),
                    ''
                ) AS domains,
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
            FROM books b
            LEFT JOIN book_sources bs
                ON bs.book_id = b.id
            {where_sql}
            GROUP BY
                b.id,
                b.cn_title,
                b.ru_title,
                b.en_title,
                b.title_normalized,
                b.chapter_count,
                b.rulate_url,
                b.rulate_status,
                b.notes,
                b.created_at,
                b.updated_at,
                b.last_checked_at
            ORDER BY
                CASE
                    WHEN TRIM(COALESCE(b.ru_title, '')) <> '' THEN b.ru_title
                    ELSE b.cn_title
                END COLLATE NOCASE ASC,
                b.id DESC
            """,
            tuple(params),
        )

        out = [dict(r) for r in rows]
        for row in out:
            row["tags_display"] = self.get_book_tags_display(int(row.get("id") or 0))
        return out


    def get_book_by_id(self, book_id: int) -> dict | None:
        row = self.fetchone(
            """
            SELECT *
            FROM books
            WHERE id = ?
            """,
            (int(book_id or 0),),
        )
        return dict(row) if row else None


    def get_book_sources(self, book_id: int) -> list[dict]:
        rows = self.fetchall(
            """
            SELECT *
            FROM book_sources
            WHERE book_id = ?
            ORDER BY is_primary DESC, domain ASC, id ASC
            """,
            (int(book_id or 0),),
        )
        return [dict(r) for r in rows]


    def find_book_by_source(self, domain: str, external_book_id: str) -> dict | None:
        domain_clean = (domain or "").strip().lower()
        ext_id_clean = (external_book_id or "").strip()

        candidates: list[str] = []
        if domain_clean:
            candidates.append(domain_clean)
            if domain_clean.startswith("www."):
                bare = domain_clean[4:]
                if bare and bare not in candidates:
                    candidates.append(bare)
            else:
                www = f"www.{domain_clean}"
                if www not in candidates:
                    candidates.append(www)

        if not candidates:
            return None

        placeholders = ", ".join("?" for _ in candidates)
        row = self.fetchone(
            f"""
            SELECT b.*
            FROM books b
            JOIN book_sources s
              ON s.book_id = b.id
            WHERE LOWER(COALESCE(s.domain, '')) IN ({placeholders})
              AND COALESCE(s.external_book_id, '') = ?
            LIMIT 1
            """,
            (*candidates, ext_id_clean),
        )
        return dict(row) if row else None



    def find_book_by_normalized_title(self, normalized_title: str) -> dict | None:
        normalized_title = (normalized_title or "").strip()
        if not normalized_title:
            return None

        row = self.fetchone(
            """
            SELECT *
            FROM books
            WHERE title_normalized = ?
            ORDER BY id ASC
            LIMIT 1
            """,
            (normalized_title,),
        )
        return dict(row) if row else None


    def find_book_by_similar_normalized_title(
        self,
        normalized_title: str,
        *,
        min_ratio: float = 0.90,
    ) -> dict | None:
        normalized_title = (normalized_title or "").strip()
        if not normalized_title:
            return None

        rows = self.fetchall(
            """
            SELECT *
            FROM books
            WHERE COALESCE(title_normalized, '') <> ''
            ORDER BY id ASC
            """
        )

        best_row: dict | None = None
        best_ratio = 0.0

        for row in rows:
            row_dict = dict(row)
            existing = str(row_dict.get("title_normalized") or "").strip()
            if not existing:
                continue

            # 1) быстрый contains-match
            if normalized_title in existing or existing in normalized_title:
                return row_dict

            # 2) similarity
            try:
                ratio = SequenceMatcher(None, normalized_title, existing).ratio()
            except Exception:
                ratio = 0.0

            if ratio >= float(min_ratio) and ratio > best_ratio:
                best_ratio = ratio
                best_row = row_dict

        if best_row is not None:
            print(
                f"[CHINA_DB] duplicate matched by similarity | "
                f"target={normalized_title!r} | existing={best_row.get('title_normalized')!r} | "
                f"ratio={best_ratio:.3f}",
                flush=True,
            )
        return best_row


    def find_duplicate_book(
        self,
        *,
        domain: str,
        external_book_id: str,
        title_normalized: str,
        similarity_threshold: float = 0.90,
    ) -> dict | None:
        domain = (domain or "").strip().lower()
        external_book_id = (external_book_id or "").strip()
        title_normalized = (title_normalized or "").strip()

        # 1. Самый точный матч: source
        if domain and external_book_id:
            row = self.find_book_by_source(domain, external_book_id)
            if row:
                print(
                    f"[CHINA_DB] duplicate matched by source | "
                    f"domain={domain} | external_book_id={external_book_id} | book_id={row.get('id')}",
                    flush=True,
                )
                return row

        # 2. Exact normalized title
        if title_normalized:
            row = self.find_book_by_normalized_title(title_normalized)
            if row:
                print(
                    f"[CHINA_DB] duplicate matched by exact title | "
                    f"title_normalized={title_normalized!r} | book_id={row.get('id')}",
                    flush=True,
                )
                return row

        # 3. Contains / similarity
        if title_normalized:
            row = self.find_book_by_similar_normalized_title(
                title_normalized,
                min_ratio=similarity_threshold,
            )
            if row:
                return row

        return None


    def create_book(
        self,
        *,
        cn_title: str,
        ru_title: str = "",
        en_title: str = "",
        title_normalized: str = "",
        chapter_count: int = 0,
        rulate_url: str = "",
        rulate_status: str = "unknown",
        notes: str = "",
    ) -> int:
        cur = self.execute(
            """
            INSERT INTO books(
                cn_title,
                ru_title,
                en_title,
                title_normalized,
                chapter_count,
                rulate_url,
                rulate_status,
                notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (cn_title or "").strip(),
                (ru_title or "").strip(),
                (en_title or "").strip(),
                (title_normalized or "").strip(),
                int(chapter_count or 0),
                (rulate_url or "").strip(),
                (rulate_status or "unknown").strip().lower(),
                (notes or "").strip(),
            ),
            commit=True,
        )
        return int(cur.lastrowid or 0)


    def create_empty_book(self) -> int:
        return self.create_book(
            cn_title="Новая книга",
            ru_title="",
            en_title="",
            title_normalized="",
            chapter_count=0,
            rulate_url="",
            rulate_status="unknown",
            notes="",
        )


    def update_book_main_fields(
        self,
        *,
        book_id: int,
        cn_title: str,
        ru_title: str,
        en_title: str,
        chapter_count: int,
        rulate_url: str,
        rulate_status: str,
        notes: str = "",
        title_normalized: str = "",
    ) -> None:
        self.execute(
            """
            UPDATE books
            SET
                cn_title = ?,
                ru_title = ?,
                en_title = ?,
                title_normalized = ?,
                chapter_count = ?,
                rulate_url = ?,
                rulate_status = ?,
                notes = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                (cn_title or "").strip(),
                (ru_title or "").strip(),
                (en_title or "").strip(),
                (title_normalized or "").strip(),
                int(chapter_count or 0),
                (rulate_url or "").strip(),
                (rulate_status or "unknown").strip().lower(),
                (notes or "").strip(),
                int(book_id or 0),
            ),
            commit=True,
        )


    def update_book_chapter_count_if_greater(self, book_id: int, chapter_count: int) -> None:
        self.execute(
            """
            UPDATE books
            SET
                chapter_count = CASE
                    WHEN ? > COALESCE(chapter_count, 0) THEN ?
                    ELSE COALESCE(chapter_count, 0)
                END,
                updated_at = CURRENT_TIMESTAMP,
                last_checked_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                int(chapter_count or 0),
                int(chapter_count or 0),
                int(book_id or 0),
            ),
            commit=True,
        )


    def delete_book(self, book_id: int) -> None:
        self.execute(
            "DELETE FROM books WHERE id = ?",
            (int(book_id or 0),),
            commit=True,
        )

