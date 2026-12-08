from __future__ import annotations
from collections import OrderedDict

from .primitives import (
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

class ConnectionRepositoryMixin:
    def __init__(self, db_path: str | Path):
        # Открывает SQLite-реестр проектов, где корневой сущностью является книга Rulate.
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Один writer connection сохраняет прежнюю транзакционную семантику,
        # а чтения получают отдельные thread-local connections. В WAL это позволяет
        # UI/worker readers не ждать Python-lock writer-а.
        self._lock = Lock()
        self._project_list_cache_lock = Lock()
        self._project_list_cache = OrderedDict()
        self._read_registry_lock = Lock()
        # Bounded reusable reader pool. The old thread-local registry kept one
        # SQLite connection alive for every short-lived worker thread until the
        # whole application closed. A small pool preserves concurrent WAL reads
        # without leaking file handles/caches as workers come and go.
        self._read_pool_max = 8
        self._read_pool: LifoQueue[sqlite3.Connection] = LifoQueue(maxsize=self._read_pool_max)
        self._read_connections: set[sqlite3.Connection] = set()
        self._analytics_lock = Lock()
        self._ad_analytics_revision = 0
        self._ad_analytics_cache: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        self._closed = False
        self._conn = profiled_sqlite_connect(str(self.db_path), check_same_thread=False, timeout=30.0, profile_label="projects")
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._init_schema()


    def _new_read_connection(self) -> sqlite3.Connection:
        conn = profiled_sqlite_connect(str(self.db_path), check_same_thread=False, timeout=30.0, profile_label="projects")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn


    @contextmanager
    def _read_connection(self):
        # Reuse a bounded number of readers across worker threads instead of
        # retaining one connection per thread forever. If all pooled readers are
        # busy, use a short-lived overflow connection and close it immediately.
        conn: sqlite3.Connection | None = None
        pooled = False
        try:
            try:
                conn = self._read_pool.get_nowait()
                pooled = True
            except Empty:
                with self._read_registry_lock:
                    if self._closed:
                        raise RuntimeError("ProjectStore уже закрыт")
                    if len(self._read_connections) < self._read_pool_max:
                        conn = self._new_read_connection()
                        self._read_connections.add(conn)
                        pooled = True
                if conn is None:
                    conn = self._new_read_connection()
            yield conn
        finally:
            if conn is None:
                return
            if pooled:
                with self._read_registry_lock:
                    closed = self._closed
                if closed:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                    with self._read_registry_lock:
                        self._read_connections.discard(conn)
                else:
                    try:
                        self._read_pool.put_nowait(conn)
                    except Full:
                        try:
                            conn.close()
                        except sqlite3.Error:
                            pass
                        with self._read_registry_lock:
                            self._read_connections.discard(conn)
            else:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass


    def _invalidate_ad_analytics_cache(self) -> None:
        with self._analytics_lock:
            self._ad_analytics_revision += 1
            self._ad_analytics_cache.clear()

    def close(self) -> None:
        # Close writer and the bounded reusable reader pool.
        with self._lock:
            self._closed = True
            self._conn.close()
        with self._read_registry_lock:
            readers = list(self._read_connections)
            self._read_connections.clear()
            while True:
                try:
                    self._read_pool.get_nowait()
                except Empty:
                    break
        for conn in readers:
            try:
                conn.close()
            except sqlite3.Error:
                pass
