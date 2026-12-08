from __future__ import annotations
from full_cycle_app.storage.primitives import (
    annotations,
    copy,
    json,
    sqlite3,
    bisect_left,
    bisect_right,
    datetime,
    timedelta,
    html_escape,
    contextmanager,
    Path,
    Empty,
    Full,
    LifoQueue,
    Lock,
    Any,
    AccountRow,
    AutomationRunRow,
    FullSyncRunRow,
    ProjectRow,
    ProjectSourceRow,
    RulateChapterRow,
    SourceChapterRow,
    profiled_sqlite_connect,
)
from full_cycle_app.translation.text_replace import TextReplaceOptions, replace_visible_html_text
from full_cycle_app.sources.chapter_titles import remove_duplicate_leading_translated_title_html
class TranslationsRepositoryMixin:
    def save_chapter_translations(self, *, project_source_id: int, translations: list[dict[str, Any]]) -> int:
        # Сохраняет batch переводов, но никогда не перезаписывает главу с подтверждённой ручной редактурой.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        rows_by_index: dict[int, tuple] = {}
        for item in translations:
            chapter_index = int(item.get("chapter_index") or 0)
            if chapter_index <= 0:
                raise ValueError("Некорректный chapter_index перевода")
            translated_html = str(item.get("translated_html") or "")
            translated_text = str(item.get("translated_text") or "")
            cleaned_html, cleaned_text, duplicate_removed = remove_duplicate_leading_translated_title_html(translated_html)
            if duplicate_removed:
                translated_html, translated_text = cleaned_html, cleaned_text
            quality = item.get("translation_quality") if isinstance(item.get("translation_quality"), dict) else {}
            rows_by_index[chapter_index] = (
                translated_html, translated_text, len(translated_text),
                str(item.get("translation_status") or "translated"),
                str(item.get("translation_error") or ""),
                str(item.get("translation_source_hash") or ""),
                str(item.get("translation_quality_status") or ""),
                json.dumps(quality, ensure_ascii=False, separators=(",", ":")),
                int(item.get("translation_revision_id") or 0),
                source_id, chapter_index,
            )
        if not rows_by_index:
            return 0
        chapter_indexes = sorted(rows_by_index)
        placeholders = ",".join("?" for _ in chapter_indexes)
        with self._lock:
            existing = self._conn.execute(
                f"""
                SELECT chapter_index, translation_edited_at
                FROM source_chapters
                WHERE project_source_id = ? AND chapter_index IN ({placeholders})
                """,
                (source_id, *chapter_indexes),
            ).fetchall()
            if len(existing) != len(chapter_indexes):
                raise ValueError("Одна или несколько source-глав для перевода не найдены")
            protected = {
                int(row["chapter_index"] or 0)
                for row in existing
                if str(row["translation_edited_at"] or "").strip()
            }
            rows = [rows_by_index[index] for index in chapter_indexes if index not in protected]
            if not rows:
                return 0
            self._conn.executemany(
                """
                UPDATE source_chapters
                SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_status = ?, translation_error = ?, translation_source_hash = ?,
                    translation_quality_status = ?, translation_quality_json = ?, translation_revision_id = ?,
                    translation_qc_json = '{}', translated_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translation_edited_at = ''
                """,
                rows,
            )
            self._conn.commit()
        return len(rows)
    def save_chapter_translation_edit(
        self,
        *,
        project_source_id: int,
        chapter_index: int,
        translated_html: str,
        translated_text: str,
    ) -> None:
        # Сохраняет ручной русский target поверх существующего перевода либо создаёт его для пустой source-главы.
        # translation_edited_at служит durable-защитой: последующий автоперевод не имеет права затереть ручной текст.
        source_id = int(project_source_id or 0)
        index = int(chapter_index or 0)
        html = str(translated_html or "")
        text = str(translated_text or "")
        cleaned_html, cleaned_text, duplicate_removed = remove_duplicate_leading_translated_title_html(html)
        if duplicate_removed:
            html, text = cleaned_html, cleaned_text
        if source_id <= 0 or index <= 0:
            raise ValueError("Некорректная переведённая глава")
        if not text.strip():
            raise ValueError("Отредактированный перевод пуст")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_status = 'edited', translation_error = '', translation_qc_json = '{}',
                    translation_quality_status = '', translation_quality_json = '{}', translation_revision_id = 0,
                    translated_at = CASE WHEN translated_at <> '' THEN translated_at ELSE CURRENT_TIMESTAMP END,
                    translation_edited_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?
                """,
                (html, text, len(text), source_id, index),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Глава источника не найдена")
            self._conn.commit()
    def save_chapter_translation_cleanup(
        self,
        *,
        project_source_id: int,
        chapter_index: int,
        translated_html: str,
        translated_text: str,
    ) -> None:
        # Сохраняет только детерминированную очистку HTML, не превращая главу в ручную редакцию.
        source_id = int(project_source_id or 0)
        index = int(chapter_index or 0)
        html = str(translated_html or "")
        text = str(translated_text or "")
        if source_id <= 0 or index <= 0:
            raise ValueError("Некорректная переведённая глава")
        if not text.strip():
            raise ValueError("Очищенный перевод пуст")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_qc_json = '{}', updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translated_text <> ''
                """,
                (html, text, len(text), source_id, index),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Переведённая глава не найдена")
            self._conn.commit()
    def clear_chapter_translation(self, *, project_source_id: int, chapter_index: int) -> None:
        # Удаляет только локальный перевод/QC главы, сохраняя source row, исходник и Rulate-связь.
        source_id = int(project_source_id or 0)
        index = int(chapter_index or 0)
        if source_id <= 0 or index <= 0:
            raise ValueError("Некорректная переведённая глава")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET translated_html = '', translated_text = '', translated_text_len = 0,
                    translation_status = '', translation_error = '', translation_source_hash = '',
                    translated_at = '', translation_edited_at = '',
                    translation_qc_json = '{}', translation_quality_status = '',
                    translation_quality_json = '{}', translation_revision_id = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translated_text_len > 0
                """,
                (source_id, index),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Переведённая глава не найдена")
            self._conn.commit()
    def list_translated_chapter_texts(self, project_source_id: int) -> list[dict[str, Any]]:
        # Возвращает lightweight plain-text snapshot книги для поиска без чтения source/HTML payload.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT chapter_index, chapter_title, translated_text,
                       substr(translated_html, 1, 2048) AS translated_html_head
                FROM source_chapters
                WHERE project_source_id = ? AND translated_text_len > 0
                ORDER BY chapter_index ASC
                """,
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]
    def list_translation_chapters_for_exchange(self, project_source_id: int) -> list[dict[str, Any]]:
        # Экспортирует только translation payload книги, не вытаскивая source_text.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT chapter_index, chapter_title, chapter_url,
                       translated_html, translated_text, translation_status, translation_edited_at, translation_source_hash
                FROM source_chapters
                WHERE project_source_id = ? AND translated_text_len > 0
                ORDER BY chapter_index ASC
                """,
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]
    def import_translation_chapter_snapshots(
        self,
        *,
        project_source_id: int,
        translations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        # Атомарный reimport внешне отредактированных переводов; QC/provenance старой версии инвалидируются.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        normalized: list[dict[str, Any]] = []
        seen: set[int] = set()
        for item in translations or []:
            index = int(item.get("chapter_index") or 0)
            if index <= 0 or index in seen:
                raise ValueError("Некорректный или повторяющийся chapter_index в translation-импорте")
            seen.add(index)
            text = str(item.get("translated_text") or "")
            html = str(item.get("translated_html") or "")
            if not text.strip():
                raise ValueError(f"Перевод главы #{index} пуст")
            normalized.append({
                "chapter_index": index,
                "chapter_title": str(item.get("chapter_title") or ""),
                "chapter_url": str(item.get("chapter_url") or ""),
                "translated_text": text,
                "translated_html": html,
                "translation_status": str(item.get("translation_status") or "edited"),
                "translation_source_hash": str(item.get("translation_source_hash") or ""),
                "translation_edited_at": str(item.get("translation_edited_at") or ""),
            })
        if not normalized:
            return {"imported": 0, "created_source_rows": 0}
        indexes = [item["chapter_index"] for item in normalized]
        placeholders = ",".join("?" for _ in indexes)
        with self._lock:
            if self._conn.execute("SELECT 1 FROM project_sources WHERE id = ?", (source_id,)).fetchone() is None:
                raise ValueError("Источник проекта не найден")
            existing_rows = self._conn.execute(
                f"SELECT chapter_index FROM source_chapters WHERE project_source_id = ? AND chapter_index IN ({placeholders})",
                (source_id, *indexes),
            ).fetchall()
            existing_indexes = {int(row["chapter_index"] or 0) for row in existing_rows}
            missing = [item for item in normalized if item["chapter_index"] not in existing_indexes]
            if missing:
                self._conn.executemany(
                    """
                    INSERT INTO source_chapters(
                        project_source_id, chapter_index, chapter_title, chapter_url,
                        source_text, text_len, parse_status, parse_error
                    ) VALUES (?, ?, ?, ?, '', 0, 'toc', '')
                    """,
                    [(source_id, item["chapter_index"], item["chapter_title"], item["chapter_url"]) for item in missing],
                )
            self._conn.executemany(
                """
                UPDATE source_chapters
                SET chapter_title = CASE WHEN ? <> '' THEN ? ELSE chapter_title END,
                    chapter_url = CASE WHEN ? <> '' THEN ? ELSE chapter_url END,
                    translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_status = ?, translation_error = '', translation_source_hash = ?,
                    translation_qc_json = '{}', translation_quality_status = '', translation_quality_json = '{}',
                    translation_revision_id = 0, translated_at = CURRENT_TIMESTAMP,
                    translation_edited_at = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?
                """,
                [
                    (
                        item["chapter_title"], item["chapter_title"],
                        item["chapter_url"], item["chapter_url"],
                        item["translated_html"], item["translated_text"], len(item["translated_text"]),
                        item["translation_status"], item["translation_source_hash"],
                        item["translation_edited_at"], source_id, item["chapter_index"],
                    )
                    for item in normalized
                ],
            )
            max_index = max(indexes)
            self._conn.execute(
                """
                UPDATE project_sources
                SET toc_count = CASE WHEN toc_count < ? THEN ? ELSE toc_count END, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (max_index, max_index, source_id),
            )
            self._conn.commit()
        return {"imported": len(normalized), "created_source_rows": len(missing)}
    def next_source_chapter_index(self, project_source_id: int) -> int:
        """Cheap indexed MAX query for adding file-supplied chapters to a source."""
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Не указан источник проекта")
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(chapter_index), 0) + 1 AS next_index "
                "FROM source_chapters WHERE project_source_id = ?",
                (source_id,),
            ).fetchone()
        return max(1, int(row["next_index"] or 1))

    def import_prepared_chapter_translations(
        self,
        *,
        project_source_id: int,
        translations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Atomic, opt-in import of completed translations without translating source.

        Existing local texts are kept unless the operator explicitly chooses
        ``replace`` with a digest of the version inspected in the conflict UI.
        Published/publishing rows are always protected. Source parser text,
        source chapter identities and Rulate links are never modified.
        """
        import hashlib

        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError('Источник проекта не выбран')
        records: list[dict[str, Any]] = []
        seen: set[int] = set()
        for item in translations or []:
            chapter_index = int(item.get('chapter_index') or 0)
            if chapter_index <= 0 or chapter_index in seen:
                raise ValueError('Некорректный или повторяющийся номер главы')
            seen.add(chapter_index)
            translated_text = str(item.get('translated_text') or '').strip()
            translated_html = str(item.get('translated_html') or '').strip()
            if not translated_text or not translated_html:
                raise ValueError(f'Текст или HTML перевода главы #{chapter_index} пуст')
            policy = str(item.get('on_conflict') or 'skip').strip().lower()
            if policy not in {'skip', 'replace'}:
                raise ValueError('Неизвестный вариант разрешения конфликта')
            records.append({
                'chapter_index': chapter_index,
                'chapter_title': str(item.get('chapter_title') or '').strip() or f'Глава {chapter_index}',
                'translated_text': translated_text,
                'translated_html': translated_html,
                'on_conflict': policy,
                'expected_translation_hash': str(item.get('expected_translation_hash') or ''),
            })
        result: dict[str, Any] = {
            'imported': 0, 'created_source_rows': 0, 'skipped_conflicts': 0,
            'skipped_published': 0, 'unchanged': 0, 'chapter_indexes': [],
        }
        if not records:
            return result
        with self._lock:
            try:
                self._conn.execute('BEGIN')
                source = self._conn.execute(
                    'SELECT domain, external_book_id FROM project_sources WHERE id = ?',
                    (source_id,),
                ).fetchone()
                if source is None:
                    raise ValueError('Источник проекта не найден')
                imported_source = (
                    str(source['domain'] or '') == 'file'
                    and str(source['external_book_id'] or '').startswith('prepared-translations-project-')
                )
                for item in records:
                    index = item['chapter_index']
                    existing = self._conn.execute(
                        """
                        SELECT translated_text, translated_text_len, translated_html,
                               publish_status, translation_status
                        FROM source_chapters
                        WHERE project_source_id = ? AND chapter_index = ?
                        """,
                        (source_id, index),
                    ).fetchone()
                    if existing is not None and str(existing['publish_status'] or '') in {'published', 'publishing'}:
                        result['skipped_published'] += 1
                        continue
                    if existing is not None:
                        old_text = str(existing['translated_text'] or '')
                        has_translation = bool(old_text.strip() or str(existing['translated_html'] or '').strip())
                        if has_translation and old_text == item['translated_text']:
                            result['unchanged'] += 1
                            continue
                        if has_translation:
                            if item['on_conflict'] != 'replace':
                                result['skipped_conflicts'] += 1
                                continue
                            current_hash = hashlib.sha256(old_text.encode('utf-8')).hexdigest()
                            if item['expected_translation_hash'] != current_hash:
                                raise ValueError(
                                    f'Перевод главы #{index} изменился после предпросмотра. '
                                    'Импорт отменён, обновите данные и повторите выбор.'
                                )
                    if existing is None:
                        self._conn.execute(
                            """
                            INSERT INTO source_chapters (
                                project_source_id, chapter_index, chapter_title, chapter_url,
                                source_text, text_len, parse_status, parse_error
                            ) VALUES (?, ?, ?, '', '', 0, 'toc', '')
                            """,
                            (source_id, index, item['chapter_title']),
                        )
                        result['created_source_rows'] += 1
                    self._conn.execute(
                        """
                        UPDATE source_chapters
                        SET translated_text = ?, translated_html = ?, translated_text_len = ?,
                            chapter_title = CASE WHEN TRIM(chapter_title) = '' THEN ? ELSE chapter_title END,
                            translation_status = 'edited', translation_error = '',
                            translation_source_hash = '', translation_qc_json = '{}',
                            translation_quality_status = '', translation_quality_json = '{}',
                            translation_revision_id = 0,
                            translated_at = CURRENT_TIMESTAMP,
                            translation_edited_at = CURRENT_TIMESTAMP,
                            publish_status = '', publish_error = '',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE project_source_id = ? AND chapter_index = ?
                        """,
                        (
                            item['translated_text'], item['translated_html'],
                            len(item['translated_text']), item['chapter_title'], source_id, index,
                        ),
                    )
                    result['imported'] += 1
                    result['chapter_indexes'].append(index)
                if imported_source:
                    self._conn.execute(
                        """
                        UPDATE project_sources
                        SET toc_count = (
                            SELECT COUNT(*) FROM source_chapters WHERE project_source_id = ?
                        ), updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (source_id, source_id),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return result

    def bulk_replace_chapter_translations(
        self,
        *,
        project_source_id: int,
        search: str,
        replacement: str,
        chapter_indexes: list[int] | None = None,
        case_sensitive: bool = False,
        whole_word: bool = False,
        regex: bool = False,
    ) -> dict[str, Any]:
        # Массово заменяет только видимый переводной текст и одним transaction сохраняет изменённые главы.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        options = TextReplaceOptions(
            search=str(search or ""),
            replacement=str(replacement or ""),
            case_sensitive=bool(case_sensitive),
            whole_word=bool(whole_word),
            regex=bool(regex),
        )
        indexes = sorted({int(value) for value in (chapter_indexes or []) if int(value or 0) > 0})
        conditions = ["project_source_id = ?", "translated_text_len > 0"]
        params: list[Any] = [source_id]
        if indexes:
            placeholders = ",".join("?" for _ in indexes)
            conditions.append(f"chapter_index IN ({placeholders})")
            params.extend(indexes)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT chapter_index, translated_html, translated_text
                FROM source_chapters
                WHERE {' AND '.join(conditions)}
                ORDER BY chapter_index ASC
                """,
                tuple(params),
            ).fetchall()
            updates: list[tuple[Any, ...]] = []
            changed_indexes: list[int] = []
            total_replacements = 0
            for row in rows:
                chapter_index = int(row["chapter_index"] or 0)
                current_html = str(row["translated_html"] or "")
                if not current_html.strip():
                    current_html = "<p>" + html_escape(str(row["translated_text"] or "")) + "</p>"
                new_html, new_text, replacements = replace_visible_html_text(current_html, options)
                if replacements <= 0:
                    continue
                updates.append((new_html, new_text, len(new_text), source_id, chapter_index))
                changed_indexes.append(chapter_index)
                total_replacements += replacements
            if updates:
                self._conn.executemany(
                    """
                    UPDATE source_chapters
                    SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                        translation_status = 'edited', translation_error = '',
                        translation_qc_json = '{}', translation_quality_status = '',
                        translation_quality_json = '{}', translation_revision_id = 0,
                        translation_edited_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                    WHERE project_source_id = ? AND chapter_index = ?
                    """,
                    updates,
                )
                self._conn.commit()
        return {
            "chapters": len(changed_indexes),
            "replacements": total_replacements,
            "chapter_indexes": changed_indexes,
        }
    def mark_translation_failed(self, *, project_source_id: int, chapter_indexes: list[int], error: str) -> int:
        # Помечает выбранные существующие source-главы ошибкой translation stage одной транзакцией.
        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if not indexes:
            return 0
        placeholders = ",".join("?" for _ in indexes)
        params = [str(error or ""), int(project_source_id or 0), *indexes]
        with self._lock:
            cur = self._conn.execute(
                f"""
                UPDATE source_chapters
                SET translation_status = 'failed', translation_error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index IN ({placeholders})
                  AND translation_edited_at = '' AND translated_text = ''
                """,
                tuple(params),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)
    def list_retryable_failed_translation_indexes(
        self,
        project_source_id: int,
        chapter_indexes: list[int] | tuple[int, ...] | set[int] | None = None,
    ) -> list[int]:
        # Возвращает только собранные главы с terminal translation failure и без уже сохранённого перевода/ручной редакции.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        indexes = sorted({int(value) for value in (chapter_indexes or []) if int(value or 0) > 0})
        conditions = [
            "project_source_id = ?",
            "parse_status = 'saved'",
            "translation_status = 'failed'",
            "translation_edited_at = ''",
            "translated_text_len = 0",
        ]
        params: list[Any] = [source_id]
        if indexes:
            placeholders = ",".join("?" for _ in indexes)
            conditions.append(f"chapter_index IN ({placeholders})")
            params.extend(indexes)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"SELECT chapter_index FROM source_chapters WHERE {' AND '.join(conditions)} ORDER BY chapter_index ASC",
                tuple(params),
            ).fetchall()
        return [int(row["chapter_index"]) for row in rows]
