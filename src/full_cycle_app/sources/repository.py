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
from full_cycle_app.sources.urls import normalize_source_url, source_url_identity
from full_cycle_app.sources.cleanup import clean_source_text_for_source, source_host
from full_cycle_app.sources.normalization import (
    apply_hangul_mapping,
    has_hangul,
    is_cjk_char,
    is_hangul_syllable,
    normalize_glossary_key,
)

class SourcesRepositoryMixin:
    def list_due_source_checks(self, *, now_utc: str, limit: int = 3) -> list[ProjectSourceRow]:
        # Возвращает только web-источники активных проектов, срок фоновой TOC-проверки которых уже наступил.
        now_text = str(now_utc or "").strip()
        if not now_text:
            raise ValueError("now_utc is required")
        row_limit = max(1, min(50, int(limit or 3)))
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT ps.*, p.title_ru AS project_title, p.lifecycle_status
                FROM project_sources ps
                JOIN projects p ON p.id = ps.project_id
                LEFT JOIN project_source_catalog_links scl ON scl.project_source_id = ps.id
                WHERE p.lifecycle_status = 'active'
                  AND scl.project_source_id IS NULL
                  AND ps.auto_check = 1
                  AND ps.source_book_id > 0
                  AND TRIM(ps.source_url) <> ''
                  AND (TRIM(ps.next_check_at) = '' OR ps.next_check_at <= ?)
                ORDER BY
                    CASE WHEN TRIM(ps.next_check_at) = '' THEN 0 ELSE 1 END ASC,
                    ps.next_check_at ASC,
                    ps.last_checked_at ASC,
                    ps.id ASC
                LIMIT ?
                """,
                (now_text, row_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_source_auto_check(self, project_source_id: int, enabled: bool) -> None:
        # Индивидуально включает/выключает monitor; при включении источник становится due на ближайшем scheduler tick.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        with self._lock:
            if enabled and self._conn.execute(
                "SELECT 1 FROM project_source_catalog_links WHERE project_source_id=?", (source_id,),
            ).fetchone() is not None:
                raise ValueError("Мониторинг оглавления внешнего каталога отключён: обновляйте его в China Manager")
            cur = self._conn.execute(
                """
                UPDATE project_sources
                SET auto_check = ?,
                    next_check_at = CASE WHEN ? = 1 THEN '' ELSE next_check_at END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if enabled else 0, 1 if enabled else 0, source_id),
            )
            if int(cur.rowcount or 0) <= 0:
                raise ValueError("Источник проекта не найден")
            self._conn.commit()

    def mark_source_check_success(
        self,
        *,
        project_source_id: int,
        source_book_id: int,
        toc_count: int,
        toc_hash: str,
        new_chapters: int,
        checked_at: str,
        next_check_at: str,
    ) -> None:
        # Обновляет monitor metadata, не трогая stage/status проекта и не вмешиваясь в перевод/публикацию.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE project_sources
                SET source_book_id = CASE WHEN ? > 0 THEN ? ELSE source_book_id END,
                    toc_count = ?,
                    last_checked_at = ?,
                    last_success_at = ?,
                    next_check_at = ?,
                    last_toc_hash = ?,
                    consecutive_errors = 0,
                    last_check_error = '',
                    last_new_chapters = CASE
                        WHEN ? > 0 THEN COALESCE(last_new_chapters, 0) + ?
                        ELSE COALESCE(last_new_chapters, 0)
                    END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    int(source_book_id or 0), int(source_book_id or 0), max(0, int(toc_count or 0)),
                    str(checked_at or ""), str(checked_at or ""), str(next_check_at or ""),
                    str(toc_hash or ""), max(0, int(new_chapters or 0)), max(0, int(new_chapters or 0)), source_id,
                ),
            )
            if int(cur.rowcount or 0) <= 0:
                raise ValueError("Источник проекта не найден")
            self._conn.commit()

    def mark_source_check_failure(
        self,
        *,
        project_source_id: int,
        error: str,
        checked_at: str,
        next_check_at: str,
        consecutive_errors: int,
    ) -> None:
        # Ошибка мониторинга хранится отдельно от projects.last_error: background probe не должен ломать workflow state.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return
        with self._lock:
            self._conn.execute(
                """
                UPDATE project_sources
                SET last_checked_at = ?,
                    next_check_at = ?,
                    consecutive_errors = ?,
                    last_check_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    str(checked_at or ""), str(next_check_at or ""), max(1, int(consecutive_errors or 1)),
                    str(error or "")[:2000], source_id,
                ),
            )
            self._conn.commit()

    def list_sources(self, project_id: int) -> list[ProjectSourceRow]:
        # Возвращает источники без визуального дубля одного URL из stored/discovery представлений.
        pid = int(project_id or 0)
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT ps.*, scl.catalog_kind, scl.catalog_path AS catalog_db_path,
                       scl.catalog_book_id, scl.catalog_created_at, scl.catalog_cn_title,
                       scl.toc_anchor_count, scl.toc_anchor_hash
                FROM project_sources ps
                LEFT JOIN project_source_catalog_links scl ON scl.project_source_id=ps.id
                WHERE ps.project_id = ?
                ORDER BY ps.toc_count DESC, ps.is_primary DESC, ps.id ASC
                """, (pid,),
            ).fetchall()
            discovered = conn.execute(
                """
                SELECT source_url, source_domain, scanned_at
                FROM rulate_source_discovery
                WHERE project_id = ? AND scan_status = 'found' AND TRIM(source_url) <> ''
                ORDER BY scanned_at DESC, id DESC LIMIT 1
                """, (pid,),
            ).fetchone()

        result: list[dict[str, Any]] = []
        known: set[str] = set()
        for raw in rows:
            item = dict(raw)
            identity = source_url_identity(str(item.get("source_url") or "")) or str(item.get("source_url") or "").strip()
            if identity in known:
                continue
            known.add(identity)
            result.append(item)

        if discovered is not None:
            url = normalize_source_url(str(discovered["source_url"] or ""))
            identity = source_url_identity(url) or url
            if url and identity not in known:
                result.append({
                    "id": 0, "project_id": pid, "source_book_id": 0,
                    "source_url": url, "domain": str(discovered["source_domain"] or ""),
                    "external_book_id": "", "toc_count": 0, "chrome_exe": "",
                    "profile_dir": "", "is_primary": 1, "discovered_only": 1,
                    "updated_at": str(discovered["scanned_at"] or ""),
                })
        return result

    def add_or_update_source(
        self,
        *,
        project_id: int,
        source_book_id: int,
        source_url: str,
        domain: str,
        external_book_id: str,
        toc_count: int,
        chrome_exe: str = "",
        profile_dir: str = "",
    ) -> int:
        # Привязывает source по URL identity, не создавая второй ряд из-за slash/www/http-варианта.
        pid = int(project_id or 0)
        source_id = int(source_book_id or 0)
        url = normalize_source_url(source_url)
        identity = source_url_identity(url)
        clean_domain = str(domain or "").strip().lower()
        external_id = str(external_book_id or "").strip()
        clean_chrome = str(chrome_exe or "").strip()
        clean_profile = str(profile_dir or "").strip()
        if pid <= 0 or source_id <= 0 or not url or not identity or not clean_domain or not external_id:
            raise ValueError("Некорректная привязка source к проекту")
        with self._lock:
            candidates = self._conn.execute(
                "SELECT id, source_url FROM project_sources WHERE project_id = ? ORDER BY toc_count DESC, is_primary DESC, id ASC",
                (pid,),
            ).fetchall()
            existing = next((row for row in candidates if str(row["source_url"] or "").strip() == url), None)
            if existing is None:
                existing = next(
                    (row for row in candidates if source_url_identity(str(row["source_url"] or "")) == identity),
                    None,
                )
            if existing is not None and self._conn.execute(
                "SELECT 1 FROM project_source_catalog_links WHERE project_source_id=?",
                (int(existing["id"]),),
            ).fetchone() is not None:
                raise ValueError("Источник связан с внешним China Manager; нельзя перезаписывать его привязку")
            self._conn.execute(
                "UPDATE project_sources SET is_primary = 0 WHERE project_id = ?",
                (pid,),
            )
            if existing:
                source_row_id = int(existing["id"])
                self._conn.execute(
                    """
                    UPDATE project_sources
                    SET source_book_id = ?, source_url = ?, domain = ?, external_book_id = ?, toc_count = ?,
                        chrome_exe = ?, profile_dir = ?, is_primary = 1, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        source_id, url, clean_domain, external_id, max(0, int(toc_count or 0)),
                        clean_chrome, clean_profile, source_row_id,
                    ),
                )
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO project_sources(
                        project_id, source_book_id, source_url, domain, external_book_id, toc_count,
                        chrome_exe, profile_dir, is_primary
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        pid, source_id, url, clean_domain, external_id, max(0, int(toc_count or 0)),
                        clean_chrome, clean_profile,
                    ),
                )
                source_row_id = int(cur.lastrowid)
            self._conn.execute(
                """
                UPDATE projects
                SET stage = 'source', status = 'toc_ready', last_error = '', updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (pid,),
            )
            self._conn.commit()
            return source_row_id

    def save_source_chapters(self, *, project_source_id: int, chapters: list[dict[str, Any]]) -> int:
        # Сохраняет отдельно каждую собранную source-главу, как рабочий chapter cache проекта.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        source = self.get_project_source(source_id)
        if source is None:
            raise ValueError("Источник проекта не найден")
        source_identity = str(source.get("domain") or source.get("source_url") or "")
        rows: list[tuple] = []
        for chapter in chapters:
            chapter_index = int(chapter.get("chapter_index") or 0)
            if chapter_index <= 0:
                raise ValueError("Некорректный chapter_index")
            source_text = clean_source_text_for_source(
                source_identity,
                str(chapter.get("source_text") or ""),
            )
            rows.append(
                (
                    source_id,
                    chapter_index,
                    str(chapter.get("chapter_title") or ""),
                    str(chapter.get("chapter_url") or ""),
                    source_text,
                    len(source_text),
                    str(chapter.get("parse_status") or "saved"),
                    str(chapter.get("parse_error") or ""),
                )
            )
        if not rows:
            return 0
        with self._lock:
            if self._conn.execute("SELECT 1 FROM project_sources WHERE id = ?", (source_id,)).fetchone() is None:
                raise ValueError("Источник проекта не найден")
            self._conn.executemany(
                """
                INSERT INTO source_chapters(
                    project_source_id, chapter_index, chapter_title, chapter_url, source_text,
                    text_len, parse_status, parse_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_source_id, chapter_index) DO UPDATE SET
                    chapter_title = excluded.chapter_title,
                    chapter_url = excluded.chapter_url,
                    source_text = excluded.source_text,
                    text_len = excluded.text_len,
                    normalized_source_text = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN ''
                        ELSE source_chapters.normalized_source_text
                    END,
                    normalized_text_len = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN 0
                        ELSE source_chapters.normalized_text_len
                    END,
                    normalization_status = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN ''
                        ELSE source_chapters.normalization_status
                    END,
                    normalization_meta_json = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN '{}'
                        ELSE source_chapters.normalization_meta_json
                    END,
                    normalized_at = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN ''
                        ELSE source_chapters.normalized_at
                    END,
                    parse_status = excluded.parse_status,
                    parse_error = excluded.parse_error,
                    translation_status = CASE
                        WHEN source_chapters.source_text <> excluded.source_text
                         AND source_chapters.translated_text <> ''
                         AND TRIM(source_chapters.edited_at) = '' THEN 'stale'
                        ELSE source_chapters.translation_status
                    END,
                    updated_at = CURRENT_TIMESTAMP
                """,
                rows,
            )
            monitor_row = self._conn.execute(
                "SELECT toc_count, last_new_chapters FROM project_sources WHERE id = ?",
                (source_id,),
            ).fetchone()
            if monitor_row is not None:
                toc_count = max(0, int(monitor_row["toc_count"] or 0))
                pending_new = max(0, int(monitor_row["last_new_chapters"] or 0))
                if toc_count > 0 and pending_new > 0:
                    first_pending = max(1, toc_count - pending_new + 1)
                    collected = int(
                        self._conn.execute(
                            """
                            SELECT COUNT(*)
                            FROM source_chapters
                            WHERE project_source_id = ?
                              AND chapter_index BETWEEN ? AND ?
                              AND TRIM(source_text) <> ''
                            """,
                            (source_id, first_pending, toc_count),
                        ).fetchone()[0]
                        or 0
                    )
                    if collected >= pending_new:
                        self._conn.execute(
                            "UPDATE project_sources SET last_new_chapters = 0 WHERE id = ?",
                            (source_id,),
                        )
            self._conn.commit()
        return len(rows)

    def list_glossary_normalization_corpus(self) -> list[dict[str, Any]]:
        # Cross-project glossary corpus for deterministic source-codepoint recovery.
        # This deliberately returns only local durable glossary rows; no network/model call is involved.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT project_id, original, rus, note
                FROM project_glossary
                WHERE TRIM(original) <> ''
                ORDER BY project_id ASC, original COLLATE NOCASE ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def list_timotxt_normalization_mapping_evidence(self) -> dict[str, str]:
        # Durable seed from mappings that were actually applied to derived Timotxt source rows.
        claims: dict[str, set[str]] = {}
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT sc.normalization_meta_json
                FROM source_chapters sc
                JOIN project_sources ps ON ps.id = sc.project_source_id
                WHERE (LOWER(REPLACE(ps.domain, 'www.', '')) = 'timotxt.com'
                       OR LOWER(ps.source_url) LIKE '%timotxt.com/%')
                  AND TRIM(sc.normalization_meta_json) NOT IN ('', '{}')
                """
            ).fetchall()
        for row in rows:
            try:
                meta = json.loads(str(row['normalization_meta_json'] or '{}'))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            mapping_used = meta.get('mapping_used') if isinstance(meta, dict) else None
            if not isinstance(mapping_used, dict):
                continue
            for source_char, target_char in mapping_used.items():
                if not is_hangul_syllable(str(source_char)) or not is_cjk_char(str(target_char)):
                    continue
                claims.setdefault(str(source_char), set()).add(str(target_char))
        return {source_char: next(iter(targets)) for source_char, targets in claims.items() if len(targets) == 1}

    def normalize_timotxt_source_chapters(
        self,
        *,
        project_source_id: int,
        mapping: dict[str, str],
        mapping_fingerprint: str = '',
        chapter_indexes: list[int] | tuple[int, ...] | set[int] | None = None,
    ) -> dict[str, Any]:
        """Persist a derived Timotxt working-source layer while keeping parser source_text untouched.

        Manual edited_source_text remains the highest authority.  The derived text is used only
        when at least one proven Hangul->CJK substitution was possible.  Unresolved codepoints
        remain byte-for-byte in place and are reported in normalization_meta_json.
        """
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        source = self.get_project_source(source_id)
        if source is None:
            raise ValueError("Источник проекта не найден")
        host = source_host(str(source.get('domain') or source.get('source_url') or ''))
        if host != 'timotxt.com' and not host.endswith('.timotxt.com'):
            return {
                'source_id': source_id, 'eligible': False, 'chapters': 0, 'changed': 0,
                'raw_hangul': 0, 'replacements': 0, 'unresolved_hangul': 0,
                'stale_translations': 0, 'mapping_size': len(mapping or {}),
                'mapping_fingerprint': str(mapping_fingerprint or ''),
            }

        indexes = sorted({int(value) for value in (chapter_indexes or []) if int(value or 0) > 0})
        where = "project_source_id = ? AND parse_status = 'saved'"
        params: list[Any] = [source_id]
        if indexes:
            placeholders = ','.join('?' for _ in indexes)
            where += f" AND chapter_index IN ({placeholders})"
            params.extend(indexes)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT id, chapter_index, source_text,
                       normalized_source_text, normalized_text_len, normalization_status,
                       normalization_meta_json, normalized_at,
                       edited_source_text, edited_at, translated_text, translation_status
                FROM source_chapters
                WHERE {where}
                ORDER BY chapter_index ASC
                """,
                tuple(params),
            ).fetchall()

        updates: list[tuple] = []
        changed_indexes: list[int] = []
        raw_hangul_total = 0
        replacement_total = 0
        unresolved_total = 0
        stale_count = 0
        status_counts: dict[str, int] = {}
        for raw_row in rows:
            row = dict(raw_row)
            source_text = str(row.get('source_text') or '')
            result = apply_hangul_mapping(source_text, mapping)
            raw_hangul = int(result.get('raw_hangul') or 0)
            replacements = int(result.get('replacements') or 0)
            unresolved = int(result.get('unresolved_hangul') or 0)
            raw_hangul_total += raw_hangul
            replacement_total += replacements
            unresolved_total += unresolved

            if raw_hangul <= 0:
                status = 'clean'
                normalized_text = ''
            elif replacements <= 0:
                status = 'unresolved'
                normalized_text = ''
            else:
                status = 'normalized' if unresolved <= 0 else 'partial'
                normalized_text = str(result.get('text') or '')
            status_counts[status] = status_counts.get(status, 0) + 1

            old_normalized = str(row.get('normalized_source_text') or '')
            old_working = (
                str(row.get('edited_source_text') or '')
                if str(row.get('edited_at') or '').strip()
                else (old_normalized if old_normalized else source_text)
            )
            new_working = (
                str(row.get('edited_source_text') or '')
                if str(row.get('edited_at') or '').strip()
                else (normalized_text if normalized_text else source_text)
            )
            text_changed = old_working != new_working
            meta = {
                'schema': 1,
                'source': 'timotxt_glossary_parallel_evidence',
                'mapping_fingerprint': str(mapping_fingerprint or ''),
                'mapping_size': len(mapping or {}),
                'raw_hangul': raw_hangul,
                'replacements': replacements,
                'unresolved_hangul': unresolved,
                'replaced_by_char': dict(result.get('replaced_by_char') or {}),
                'mapping_used': {
                    source_char: str((mapping or {}).get(source_char) or '')
                    for source_char in dict(result.get('replaced_by_char') or {})
                    if str((mapping or {}).get(source_char) or '')
                },
            }
            old_meta = str(row.get('normalization_meta_json') or '{}')
            try:
                old_meta_obj = json.loads(old_meta) if old_meta else {}
            except (TypeError, ValueError, json.JSONDecodeError):
                old_meta_obj = {}
            metadata_changed = (
                str(old_meta_obj.get('mapping_fingerprint') or '') != str(mapping_fingerprint or '')
                or int(old_meta_obj.get('replacements') or 0) != replacements
                or int(old_meta_obj.get('unresolved_hangul') or 0) != unresolved
                or str(row.get('normalization_status') or '') != status
                or old_normalized != normalized_text
            )
            if not metadata_changed:
                continue
            chapter_index = int(row.get('chapter_index') or 0)
            if text_changed:
                changed_indexes.append(chapter_index)
            becomes_stale = bool(
                text_changed
                and not str(row.get('edited_at') or '').strip()
                and str(row.get('translated_text') or '').strip()
            )
            if becomes_stale:
                stale_count += 1
            updates.append((
                normalized_text,
                len(normalized_text),
                status,
                json.dumps(meta, ensure_ascii=False, sort_keys=True),
                1 if becomes_stale else 0,
                int(row.get('id') or 0),
            ))

        if updates:
            with self._lock:
                self._conn.executemany(
                    """
                    UPDATE source_chapters
                    SET normalized_source_text = ?, normalized_text_len = ?,
                        normalization_status = ?, normalization_meta_json = ?, normalized_at = CURRENT_TIMESTAMP,
                        translation_status = CASE
                            WHEN ? = 1 THEN 'stale'
                            ELSE translation_status
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    updates,
                )
                if changed_indexes:
                    placeholders = ','.join('?' for _ in changed_indexes)
                    project_id = int(source.get('project_id') or 0)
                    self._conn.execute(
                        f"DELETE FROM project_glossary_chapters WHERE project_id = ? AND project_source_id = ? AND source_chapter_index IN ({placeholders})",
                        (project_id, source_id, *changed_indexes),
                    )
                self._conn.commit()

        return {
            'source_id': source_id,
            'eligible': True,
            'chapters': len(rows),
            'changed': len(changed_indexes),
            'metadata_updated': len(updates),
            'raw_hangul': raw_hangul_total,
            'replacements': replacement_total,
            'unresolved_hangul': unresolved_total,
            'stale_translations': stale_count,
            'status_counts': status_counts,
            'mapping_size': len(mapping or {}),
            'mapping_fingerprint': str(mapping_fingerprint or ''),
        }

    def migrate_project_glossary_hangul_keys(
        self,
        *,
        project_id: int,
        mapping: dict[str, str],
    ) -> dict[str, Any]:
        # Safely rename only fully decoded project glossary keys.  Collisions with a
        # different Russian target fail closed; same-target duplicates are merged.
        pid = int(project_id or 0)
        if pid <= 0:
            return {'renamed': 0, 'merged': 0, 'conflicts': 0, 'unresolved': 0}
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, original, rus, note FROM project_glossary WHERE project_id = ? ORDER BY id ASC",
                (pid,),
            ).fetchall()
            by_original = {str(row['original'] or ''): dict(row) for row in rows}
            renamed = merged = conflicts = unresolved = 0
            try:
                self._conn.execute('BEGIN IMMEDIATE')
                for raw_row in rows:
                    row = dict(raw_row)
                    original = str(row.get('original') or '').strip()
                    if not has_hangul(original):
                        continue
                    normalized = normalize_glossary_key(original, mapping, require_fully_clean=True)
                    if not normalized.get('changed'):
                        unresolved += 1
                        continue
                    clean_key = str(normalized.get('normalized') or '').strip()
                    existing = by_original.get(clean_key)
                    if existing is not None and int(existing.get('id') or 0) != int(row.get('id') or 0):
                        same_target = str(existing.get('rus') or '').strip().casefold() == str(row.get('rus') or '').strip().casefold()
                        if not same_target:
                            conflicts += 1
                            continue
                        # Prefer the already-clean row, but preserve a useful note if it is empty.
                        if not str(existing.get('note') or '').strip() and str(row.get('note') or '').strip():
                            self._conn.execute(
                                "UPDATE project_glossary SET note = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                (str(row.get('note') or ''), int(existing.get('id') or 0)),
                            )
                        self._conn.execute("DELETE FROM project_glossary WHERE id = ?", (int(row.get('id') or 0),))
                        merged += 1
                        continue
                    self._conn.execute(
                        "UPDATE project_glossary SET original = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (clean_key, int(row.get('id') or 0)),
                    )
                    by_original.pop(original, None)
                    by_original[clean_key] = {**row, 'original': clean_key}
                    renamed += 1
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return {'renamed': renamed, 'merged': merged, 'conflicts': conflicts, 'unresolved': unresolved}

    def cleanup_101kks_source_boilerplate(self) -> int:
        # One-time data cleanup for source rows collected before 101kks metadata/tag filtering.
        migration_key = "20260822_101kks_source_boilerplate_v1"
        with self._lock:
            applied = self._conn.execute(
                "SELECT 1 FROM app_data_migrations WHERE migration_key = ?",
                (migration_key,),
            ).fetchone()
            if applied is not None:
                return 0

            rows = self._conn.execute(
                """
                SELECT sc.id, sc.source_text, sc.edited_source_text, sc.edited_at
                FROM source_chapters sc
                JOIN project_sources ps ON ps.id = sc.project_source_id
                WHERE LOWER(REPLACE(ps.domain, 'www.', '')) = '101kks.com'
                   OR LOWER(ps.source_url) LIKE 'http://101kks.com/%'
                   OR LOWER(ps.source_url) LIKE 'https://101kks.com/%'
                   OR LOWER(ps.source_url) LIKE 'http://www.101kks.com/%'
                   OR LOWER(ps.source_url) LIKE 'https://www.101kks.com/%'
                """
            ).fetchall()

            updates: list[tuple[str, int, str, int, int]] = []
            for row in rows:
                source_text = str(row["source_text"] or "")
                edited_text = str(row["edited_source_text"] or "")
                clean_source = clean_source_text_for_source("101kks.com", source_text)
                clean_edited = (
                    clean_source_text_for_source("101kks.com", edited_text)
                    if str(row["edited_at"] or "").strip() and edited_text
                    else edited_text
                )
                if clean_source == source_text and clean_edited == edited_text:
                    continue
                updates.append(
                    (clean_source, len(clean_source), clean_edited, len(clean_edited), int(row["id"]))
                )

            if updates:
                self._conn.executemany(
                    """
                    UPDATE source_chapters
                    SET source_text = ?, text_len = ?,
                        edited_source_text = ?, edited_text_len = ?,
                        translation_status = CASE
                            WHEN translated_text <> '' THEN 'stale'
                            ELSE translation_status
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    updates,
                )

            self._conn.execute(
                """
                INSERT INTO app_data_migrations(migration_key, applied_at)
                VALUES (?, CURRENT_TIMESTAMP)
                ON CONFLICT(migration_key) DO NOTHING
                """,
                (migration_key,),
            )
            self._conn.commit()
            return len(updates)

    def reorder_source_chapters(self, *, project_source_id: int, ordered_chapter_ids: list[int]) -> dict[str, Any]:
        # Атомарно меняет позиционные chapter_index выбранных source-строк, сохраняя identity и связанные metadata.
        source_id = int(project_source_id or 0)
        requested_ids = [int(value) for value in (ordered_chapter_ids or []) if int(value or 0) > 0]
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        if len(requested_ids) < 2:
            return {"changed": 0, "chapter_index_by_id": {}, "changed_chapter_indexes": []}
        if len(requested_ids) != len(set(requested_ids)):
            raise ValueError("Порядок глав содержит повторяющиеся source row id")

        with self._lock:
            source = self._conn.execute(
                "SELECT project_id FROM project_sources WHERE id = ?",
                (source_id,),
            ).fetchone()
            if source is None:
                raise ValueError("Источник проекта не найден")
            rows = self._conn.execute(
                "SELECT id, chapter_index FROM source_chapters WHERE project_source_id = ? ORDER BY chapter_index ASC",
                (source_id,),
            ).fetchall()
            if not rows:
                raise ValueError("В источнике нет глав для перестановки")

            current = [(int(row["id"]), int(row["chapter_index"])) for row in rows]
            current_ids = [row_id for row_id, _index in current]
            requested_set = set(requested_ids)
            if not requested_set.issubset(set(current_ids)):
                raise ValueError("Перетаскиваемые главы не принадлежат текущему источнику")

            visible_slots = [position for position, row_id in enumerate(current_ids) if row_id in requested_set]
            if len(visible_slots) != len(requested_ids):
                raise ValueError("Неполный набор source rows для перестановки")
            desired_ids = list(current_ids)
            for position, row_id in zip(visible_slots, requested_ids):
                desired_ids[position] = row_id
            if desired_ids == current_ids:
                return {
                    "changed": 0,
                    "chapter_index_by_id": {row_id: chapter_index for row_id, chapter_index in current},
                    "changed_chapter_indexes": [],
                }

            index_slots = [chapter_index for _row_id, chapter_index in current]
            old_index_by_id = {row_id: chapter_index for row_id, chapter_index in current}
            new_index_by_id = {row_id: index_slots[position] for position, row_id in enumerate(desired_ids)}
            remap = {
                old_index_by_id[row_id]: new_index
                for row_id, new_index in new_index_by_id.items()
                if old_index_by_id[row_id] != new_index
            }
            changed_ids = [row_id for row_id in desired_ids if old_index_by_id[row_id] != new_index_by_id[row_id]]
            temp_base = 1_000_000_000

            try:
                self._conn.execute("BEGIN IMMEDIATE")
                # Сначала уводим все меняющиеся ключи в отрицательное пространство, чтобы не нарушить UNIQUE.
                for row_id in changed_ids:
                    self._conn.execute(
                        "UPDATE source_chapters SET chapter_index = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND project_source_id = ?",
                        (-(temp_base + row_id), row_id, source_id),
                    )
                for old_index in remap:
                    temp_index = -(temp_base + int(old_index))
                    self._conn.execute(
                        "UPDATE source_rulate_links SET source_chapter_index = ? WHERE project_source_id = ? AND source_chapter_index = ?",
                        (temp_index, source_id, int(old_index)),
                    )
                    self._conn.execute(
                        "UPDATE project_glossary_chapters SET source_chapter_index = ? WHERE project_source_id = ? AND source_chapter_index = ?",
                        (temp_index, source_id, int(old_index)),
                    )

                for row_id in changed_ids:
                    self._conn.execute(
                        """
                        UPDATE source_chapters
                        SET chapter_index = ?,
                            translation_qc_json = '{}',
                            translation_quality_status = '',
                            translation_quality_json = '{}',
                            translation_revision_id = 0,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND project_source_id = ?
                        """,
                        (new_index_by_id[row_id], row_id, source_id),
                    )
                for old_index, new_index in remap.items():
                    temp_index = -(temp_base + int(old_index))
                    self._conn.execute(
                        "UPDATE source_rulate_links SET source_chapter_index = ? WHERE project_source_id = ? AND source_chapter_index = ?",
                        (int(new_index), source_id, temp_index),
                    )
                    self._conn.execute(
                        "UPDATE project_glossary_chapters SET source_chapter_index = ? WHERE project_source_id = ? AND source_chapter_index = ?",
                        (int(new_index), source_id, temp_index),
                    )

                # Automation checkpoint привязан к позиции, а после reorder её semantic identity изменилась.
                self._conn.execute(
                    "UPDATE automation_project_state SET last_auto_chapter_index = 0, last_auto_rulate_id = 0, updated_at = CURRENT_TIMESTAMP WHERE project_id = ?",
                    (int(source["project_id"]),),
                )
                self._conn.execute(
                    "UPDATE project_sources SET last_toc_hash = '', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (source_id,),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        changed_indexes = sorted(set(remap).union(remap.values()))
        return {
            "changed": len(changed_ids),
            "chapter_index_by_id": new_index_by_id,
            "changed_chapter_indexes": changed_indexes,
        }

    def list_source_chapters(self, project_source_id: int) -> list[SourceChapterRow]:
        # Возвращает сохранённые тексты и parse-state глав одного источника в порядке TOC.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM source_chapters
                WHERE project_source_id = ?
                ORDER BY chapter_index ASC
                """,
                (int(project_source_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_chapter_texts_by_indexes(
        self,
        project_source_id: int,
        chapter_indexes: list[int] | tuple[int, ...] | set[int],
    ) -> list[dict[str, Any]]:
        # Читает для launch-estimate только выбранный source payload, не материализуя translation/QC/publish колонки.
        source_id = int(project_source_id or 0)
        indexes = sorted({int(value) for value in (chapter_indexes or []) if int(value or 0) > 0})
        if source_id <= 0 or not indexes:
            return []
        placeholders = ",".join("?" for _ in indexes)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT chapter_index, source_text, normalized_source_text, normalized_text_len, normalization_status, normalization_meta_json, normalized_at, edited_source_text, edited_at
                FROM source_chapters
                WHERE project_source_id = ?
                  AND chapter_index IN ({placeholders})
                ORDER BY chapter_index ASC
                """,
                (source_id, *indexes),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_chapter_text_samples(self, project_source_id: int, *, limit: int = 80) -> list[dict[str, Any]]:
        # Cost estimation needs only source/edited text from a small observed sample, not every
        # translation/QC/publish payload in the book.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        clean_limit = max(1, min(500, int(limit or 80)))
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT chapter_index, source_text, normalized_source_text, normalized_text_len, normalization_status, normalization_meta_json, normalized_at, edited_source_text, edited_at
                FROM source_chapters
                WHERE project_source_id = ?
                  AND ((parse_status = 'saved' AND TRIM(source_text) <> '') OR TRIM(edited_source_text) <> '')
                ORDER BY chapter_index ASC
                LIMIT ?
                """,
                (source_id, clean_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_project_source_chapter_metadata(self, project_id: int) -> list[dict[str, Any]]:
        # Book-wide metadata snapshot in one query for term-consistency/QC workers.
        pid = int(project_id or 0)
        if pid <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    sc.id, sc.project_source_id, ps.source_url, ps.domain,
                    sc.chapter_index, sc.chapter_title, sc.chapter_url, sc.text_len,
                    sc.normalized_text_len, sc.normalization_status, sc.normalized_at,
                    sc.parse_status, sc.parse_error, sc.edited_text_len, sc.edited_at,
                    CASE
                        WHEN sc.edited_at <> '' THEN sc.edited_text_len
                        WHEN sc.normalized_text_len > 0 THEN sc.normalized_text_len
                        ELSE sc.text_len
                    END AS working_text_len,
                    sc.translated_text_len, sc.translation_status, sc.translation_error,
                    sc.translation_quality_status, sc.translation_revision_id, sc.translated_at,
                    sc.publish_status, sc.publish_error, sc.rulate_chapter_id, sc.published_at, sc.updated_at
                FROM project_sources ps
                JOIN source_chapters sc ON sc.project_source_id = ps.id
                WHERE ps.project_id = ?
                ORDER BY ps.is_primary DESC, ps.id ASC, sc.chapter_index ASC
                """,
                (pid,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_chapter_metadata(self, project_source_id: int) -> list[dict[str, Any]]:
        # Возвращает только состояния/длины для TOC UI, не читая source_text и translated payload всей книги.
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, project_source_id, chapter_index, chapter_title, chapter_url, text_len,
                       normalized_text_len, normalization_status, normalized_at, parse_status, parse_error,
                       edited_text_len, edited_at,
                       CASE
                           WHEN edited_at <> '' THEN edited_text_len
                           WHEN normalized_text_len > 0 THEN normalized_text_len
                           ELSE text_len
                       END AS working_text_len,
                       translated_text_len, translation_status, translation_error,
                       translation_quality_status, translation_revision_id, translated_at, publish_status, publish_error,
                       rulate_chapter_id, published_at, updated_at
                FROM source_chapters
                WHERE project_source_id = ?
                ORDER BY chapter_index ASC
                """,
                (int(project_source_id or 0),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_chapter_metadata_for_indexes(
        self,
        project_source_id: int,
        chapter_indexes: list[int] | tuple[int, ...] | set[int],
    ) -> list[dict[str, Any]]:
        # Точечный TOC refresh: после checkpoint не перечитываем metadata всей книги.
        source_id = int(project_source_id or 0)
        indexes = sorted({int(value) for value in (chapter_indexes or []) if int(value or 0) > 0})
        if source_id <= 0 or not indexes:
            return []
        placeholders = ",".join("?" for _ in indexes)
        with self._read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT id, project_source_id, chapter_index, chapter_title, chapter_url, text_len,
                       normalized_text_len, normalization_status, normalized_at, parse_status, parse_error,
                       edited_text_len, edited_at,
                       CASE
                           WHEN edited_at <> '' THEN edited_text_len
                           WHEN normalized_text_len > 0 THEN normalized_text_len
                           ELSE text_len
                       END AS working_text_len,
                       translated_text_len, translation_status, translation_error,
                       translation_quality_status, translation_revision_id, translated_at, translation_edited_at, publish_status, publish_error,
                       rulate_chapter_id, published_at, updated_at
                FROM source_chapters
                WHERE project_source_id = ?
                  AND chapter_index IN ({placeholders})
                ORDER BY chapter_index ASC
                """,
                (source_id, *indexes),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_source_chapter_summaries(
        self,
        project_source_id: int,
        *,
        translated_only: bool = False,
        saved_only: bool = False,
    ) -> list[dict[str, Any]]:
        # Возвращает lightweight TOC/translation metadata без materialization больших source/translation payload колонок.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        conditions = ["project_source_id = ?"]
        params: list[Any] = [source_id]
        if translated_only:
            conditions.append("translated_text_len > 0")
        if saved_only:
            conditions.append("parse_status = 'saved'")
        sql = f"""
            SELECT
                id, chapter_index, chapter_title, chapter_url,
                text_len, normalized_text_len, normalization_status, normalized_at, edited_text_len, edited_at,
                CASE
                    WHEN edited_at <> '' THEN edited_text_len
                    WHEN normalized_text_len > 0 THEN normalized_text_len
                    ELSE text_len
                END AS working_text_len,
                parse_status, parse_error,
                translation_status, translation_error, translated_text_len,
                substr(translated_html, 1, 2048) AS translated_html_head,
                substr(translated_text, 1, 512) AS translated_text_head,
                translation_qc_json, translation_quality_status, translation_revision_id,
                publish_status, publish_error, rulate_chapter_id
            FROM source_chapters
            WHERE {' AND '.join(conditions)}
            ORDER BY chapter_index ASC
        """
        with self._read_connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def list_translated_chapters_for_qc(self, project_source_id: int) -> list[dict[str, Any]]:
        # Читает для полного book-QC только русский plain text и сохранённый QC, не вытаскивая source/HTML payload всей книги.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT chapter_index, chapter_title, translated_text,
                       substr(translated_html, 1, 2048) AS translated_html_head,
                       translation_qc_json
                FROM source_chapters
                WHERE project_source_id = ? AND translated_text_len > 0
                ORDER BY chapter_index ASC
                """,
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_source_chapter(self, project_source_id: int, chapter_index: int) -> SourceChapterRow | None:
        # Возвращает одну source-главу вместе с оригиналом parser-а и пользовательской отредактированной копией.
        with self._read_connection() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM source_chapters
                WHERE project_source_id = ? AND chapter_index = ?
                """,
                (int(project_source_id or 0), int(chapter_index or 0)),
            ).fetchone()
        return dict(row) if row else None

    def save_source_chapter_edit(self, *, project_source_id: int, chapter_index: int, edited_text: str) -> None:
        # Сохраняет отдельную ручную копию source-главы, не изменяя оригинальный source_text parser-а.
        source_id = int(project_source_id or 0)
        index = int(chapter_index or 0)
        text = str(edited_text or "")
        if source_id <= 0 or index <= 0:
            raise ValueError("Некорректная source-глава")
        if not text.strip():
            raise ValueError("Отредактированный текст пуст")
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE source_chapters
                SET edited_source_text = ?, edited_text_len = ?, edited_at = CURRENT_TIMESTAMP,
                    translation_status = CASE WHEN translated_text <> '' THEN 'stale' ELSE translation_status END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?
                """,
                (text, len(text), source_id, index),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError("Source-глава не найдена")
            self._conn.commit()

    def list_source_chapters_for_exchange(self, project_source_id: int) -> list[dict[str, Any]]:
        # Экспортирует только source payload выбранного источника, не материализуя переводы/HTML всей книги.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            return []
        with self._read_connection() as conn:
            rows = conn.execute(
                """
                SELECT chapter_index, chapter_title, chapter_url,
                       source_text, normalized_source_text, normalization_status, normalization_meta_json, normalized_at,
                       edited_source_text, edited_at, parse_status, parse_error
                FROM source_chapters
                WHERE project_source_id = ?
                  AND ((parse_status = 'saved' AND TRIM(source_text) <> '') OR TRIM(edited_source_text) <> '')
                ORDER BY chapter_index ASC
                """,
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def import_source_chapter_snapshots(
        self,
        *,
        project_source_id: int,
        chapters: list[dict[str, Any]],
    ) -> dict[str, Any]:
        # Атомарно восстанавливает parser-original и optional edited-copy из exchange archive.
        source_id = int(project_source_id or 0)
        if source_id <= 0:
            raise ValueError("Некорректный project_source_id")
        normalized: list[dict[str, Any]] = []
        seen: set[int] = set()
        for item in chapters or []:
            index = int(item.get("chapter_index") or 0)
            if index <= 0 or index in seen:
                raise ValueError("Некорректный или повторяющийся chapter_index в source-импорте")
            seen.add(index)
            original = str(item.get("source_text") or "")
            normalized_source = str(item.get("normalized_source_text") or "")
            edited = str(item.get("edited_source_text") or "")
            if not original.strip() and not normalized_source.strip() and not edited.strip():
                raise ValueError(f"Source-глава #{index} пуста")
            normalized.append({
                "chapter_index": index,
                "chapter_title": str(item.get("chapter_title") or ""),
                "chapter_url": str(item.get("chapter_url") or ""),
                "source_text": original,
                "normalized_source_text": normalized_source,
                "normalization_status": str(item.get("normalization_status") or ""),
                "normalization_meta_json": str(item.get("normalization_meta_json") or "{}"),
                "normalized_at": str(item.get("normalized_at") or ""),
                "edited_source_text": edited,
            })
        if not normalized:
            return {"imported": 0, "stale_translations": 0}

        indexes = [item["chapter_index"] for item in normalized]
        placeholders = ",".join("?" for _ in indexes)
        with self._lock:
            if self._conn.execute("SELECT 1 FROM project_sources WHERE id = ?", (source_id,)).fetchone() is None:
                raise ValueError("Источник проекта не найден")
            existing_rows = self._conn.execute(
                f"""
                SELECT chapter_index, source_text, normalized_source_text, edited_source_text, edited_at, translated_text
                FROM source_chapters
                WHERE project_source_id = ? AND chapter_index IN ({placeholders})
                """,
                (source_id, *indexes),
            ).fetchall()
            existing = {int(row["chapter_index"] or 0): dict(row) for row in existing_rows}
            stale_indexes: list[int] = []
            for item in normalized:
                previous = existing.get(item["chapter_index"])
                if previous is None:
                    continue
                old_working = (
                    str(previous.get("edited_source_text") or "")
                    if str(previous.get("edited_at") or "").strip()
                    else str(previous.get("normalized_source_text") or previous.get("source_text") or "")
                )
                new_working = item["edited_source_text"] or item["normalized_source_text"] or item["source_text"]
                if old_working != new_working and str(previous.get("translated_text") or "").strip():
                    stale_indexes.append(item["chapter_index"])

            self._conn.executemany(
                """
                INSERT INTO source_chapters(
                    project_source_id, chapter_index, chapter_title, chapter_url,
                    source_text, text_len, normalized_source_text, normalized_text_len, normalization_status, normalization_meta_json, normalized_at,
                    edited_source_text, edited_text_len, edited_at, parse_status, parse_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'saved', '')
                ON CONFLICT(project_source_id, chapter_index) DO UPDATE SET
                    chapter_title = CASE WHEN excluded.chapter_title <> '' THEN excluded.chapter_title ELSE source_chapters.chapter_title END,
                    chapter_url = CASE WHEN excluded.chapter_url <> '' THEN excluded.chapter_url ELSE source_chapters.chapter_url END,
                    source_text = excluded.source_text,
                    text_len = excluded.text_len,
                    normalized_source_text = excluded.normalized_source_text,
                    normalized_text_len = excluded.normalized_text_len,
                    normalization_status = excluded.normalization_status,
                    normalization_meta_json = excluded.normalization_meta_json,
                    normalized_at = excluded.normalized_at,
                    edited_source_text = excluded.edited_source_text,
                    edited_text_len = excluded.edited_text_len,
                    edited_at = excluded.edited_at,
                    parse_status = 'saved',
                    parse_error = '',
                    updated_at = CURRENT_TIMESTAMP
                """,
                [
                    (
                        source_id, item["chapter_index"], item["chapter_title"], item["chapter_url"],
                        item["source_text"], len(item["source_text"]),
                        item["normalized_source_text"], len(item["normalized_source_text"]),
                        item["normalization_status"], item["normalization_meta_json"], item["normalized_at"],
                        item["edited_source_text"], len(item["edited_source_text"]),
                        (datetime.now().strftime("%Y-%m-%d %H:%M:%S") if item["edited_source_text"] else ""),
                    )
                    for item in normalized
                ],
            )
            if stale_indexes:
                stale_placeholders = ",".join("?" for _ in stale_indexes)
                self._conn.execute(
                    f"""
                    UPDATE source_chapters
                    SET translation_status = 'stale', updated_at = CURRENT_TIMESTAMP
                    WHERE project_source_id = ?
                      AND chapter_index IN ({stale_placeholders})
                      AND translated_text <> ''
                    """,
                    (source_id, *stale_indexes),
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
        return {"imported": len(normalized), "stale_translations": len(stale_indexes)}

    def get_project_source(self, project_source_id: int) -> ProjectSourceRow | None:
        # Возвращает одну source-привязку по локальному ID project_sources.
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT ps.*, scl.catalog_kind, scl.catalog_path AS catalog_db_path, "
                "scl.catalog_book_id, scl.catalog_created_at, scl.catalog_cn_title, "
                "scl.toc_anchor_count, scl.toc_anchor_hash "
                "FROM project_sources ps LEFT JOIN project_source_catalog_links scl "
                "ON scl.project_source_id=ps.id WHERE ps.id = ?",
                (int(project_source_id or 0),),
            ).fetchone()
        return dict(row) if row else None

    def list_source_chapters_range(
        self,
        project_source_id: int,
        *,
        start_chapter_index: int = 1,
        end_chapter_index: int | None = None,
        require_saved: bool = False,
    ) -> list[dict[str, Any]]:
        # Возвращает непрерывный диапазон source-глав с обеими версиями исходного текста и translation-state.
        source_id = int(project_source_id or 0)
        start_idx = max(1, int(start_chapter_index or 1))
        params: list[Any] = [source_id, start_idx]
        conditions = ["project_source_id = ?", "chapter_index >= ?"]
        if end_chapter_index is not None:
            conditions.append("chapter_index <= ?")
            params.append(max(start_idx, int(end_chapter_index or start_idx)))
        if require_saved:
            conditions.append("parse_status = 'saved'")
        sql = f"SELECT * FROM source_chapters WHERE {' AND '.join(conditions)} ORDER BY chapter_index ASC"
        with self._read_connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def list_source_chapters_by_indexes(
        self,
        project_source_id: int,
        chapter_indexes: list[int],
        *,
        require_saved: bool = False,
    ) -> list[dict[str, Any]]:
        # Возвращает только явно выбранные source-главы в порядке chapter_index без превращения выбора в диапазон.
        source_id = int(project_source_id or 0)
        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if source_id <= 0 or not indexes:
            return []
        placeholders = ",".join("?" for _ in indexes)
        conditions = ["project_source_id = ?", f"chapter_index IN ({placeholders})"]
        if require_saved:
            conditions.append("parse_status = 'saved'")
        sql = f"SELECT * FROM source_chapters WHERE {' AND '.join(conditions)} ORDER BY chapter_index ASC"
        with self._read_connection() as conn:
            rows = conn.execute(sql, (source_id, *indexes)).fetchall()
        return [dict(row) for row in rows]

    def summarize_publishability(self, project_source_id: int, chapter_indexes: list[int]) -> dict[str, int]:
        # Считает publish readiness без материализации translated_text/html/QC payload выбранных глав.
        source_id = int(project_source_id or 0)
        indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        if source_id <= 0 or not indexes:
            return {"selected": 0, "ready": 0, "published": 0, "unready": 0}
        placeholders = ",".join("?" for _ in indexes)
        sql = f"""
            SELECT
                COUNT(*) AS found_count,
                SUM(CASE WHEN publish_status = 'published' THEN 1 ELSE 0 END) AS published_count,
                SUM(CASE
                    WHEN publish_status <> 'published'
                     AND translation_status IN ('translated', 'edited')
                     AND translated_text_len > 0
                    THEN 1 ELSE 0 END) AS ready_count
            FROM source_chapters
            WHERE project_source_id = ? AND chapter_index IN ({placeholders})
        """
        with self._read_connection() as conn:
            row = conn.execute(sql, (source_id, *indexes)).fetchone()
        ready = int((row["ready_count"] if row else 0) or 0)
        published = int((row["published_count"] if row else 0) or 0)
        selected = len(indexes)
        return {
            "selected": selected,
            "ready": ready,
            "published": published,
            "unready": max(0, selected - ready - published),
        }

