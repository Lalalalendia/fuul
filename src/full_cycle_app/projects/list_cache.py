from __future__ import annotations

import copy


class ProjectListCacheMixin:
    """Bounded list cache invalidated by local writes and database/WAL changes."""

    _PROJECT_CACHE_ACCOUNTS = 8
    _PROJECT_CACHE_ROWS = 20000

    def _project_list_revision(self) -> tuple:
        # No writer lock or SQL in the selection event. total_changes covers
        # in-process writes; file signatures also detect other SQLite writers.
        files = []
        for path in (self.db_path, self.db_path.with_name(self.db_path.name + "-wal")):
            try:
                stat = path.stat()
                files.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
            except OSError:
                files.append(None)
        return (self._conn.total_changes, *files)

    def get_cached_project_rows(self, account_id: int | None, *, revision: tuple | None = None):
        if account_id is not None and int(account_id) < 0:
            return None
        token = self._project_list_revision() if revision is None else revision
        key = None if account_id is None else max(0, int(account_id))
        with self._project_list_cache_lock:
            cached = self._project_list_cache.get(key)
            if cached is None:
                return None
            if cached[0] != token:
                self._project_list_cache.pop(key, None)
                return None
            self._project_list_cache.move_to_end(key)
            rows = cached[1]
        # Consumers may edit rows or nested translator tooltips.
        return copy.deepcopy(rows)

    def _cache_project_rows(self, account_id: int | None, rows: list[dict], revision: tuple) -> None:
        if len(rows) > self._PROJECT_CACHE_ROWS or self._project_list_revision() != revision:
            return
        key = None if account_id is None else max(0, int(account_id))
        owned_rows = copy.deepcopy(rows)
        with self._project_list_cache_lock:
            self._project_list_cache[key] = (revision, owned_rows)
            self._project_list_cache.move_to_end(key)
            while len(self._project_list_cache) > self._PROJECT_CACHE_ACCOUNTS or sum(
                len(entry[1]) for entry in self._project_list_cache.values()
            ) > self._PROJECT_CACHE_ROWS:
                self._project_list_cache.popitem(last=False)
