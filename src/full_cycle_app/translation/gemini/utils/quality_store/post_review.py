from __future__ import annotations

from contextlib import closing
import json
import time


class PostReviewOperations:
    def get_post_review_cache(
        self,
        *,
        project_source_id: int,
        chapter_index: int,
        layer: str,
        fingerprint: str,
        model_id: str = "",
    ) -> dict | None:
        """Return a cached chapter review only when its complete input fingerprint still matches."""
        source_id = int(project_source_id or 0)
        chapter = int(chapter_index or 0)
        if source_id <= 0 or chapter <= 0 or not layer or not fingerprint:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT result_json, created_at, model_id
                FROM post_review_cache
                WHERE project_source_id = ? AND chapter_index = ? AND layer = ?
                  AND fingerprint = ? AND model_id = ?
                """,
                (source_id, chapter, str(layer), str(fingerprint), str(model_id or "")),
            ).fetchone()
        if row is None:
            return None
        try:
            result = json.loads(row["result_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(result, dict):
            return None
        result.setdefault("_cache", {})
        if isinstance(result["_cache"], dict):
            result["_cache"].update({"hit": True, "created_at": float(row["created_at"] or 0.0)})
        return result

    def put_post_review_cache(
        self,
        *,
        project_source_id: int,
        chapter_index: int,
        layer: str,
        fingerprint: str,
        result: dict,
        model_id: str = "",
    ) -> None:
        """Atomically replace the current cache entry for one chapter/layer, pruning stale fingerprints."""
        source_id = int(project_source_id or 0)
        chapter = int(chapter_index or 0)
        if source_id <= 0 or chapter <= 0:
            raise ValueError("Некорректная глава post-review cache")
        if not str(layer or "").strip() or not str(fingerprint or "").strip():
            raise ValueError("Post-review cache требует layer и fingerprint")
        payload = json.dumps(result if isinstance(result, dict) else {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "DELETE FROM post_review_cache WHERE project_source_id = ? AND chapter_index = ? AND layer = ?",
                    (source_id, chapter, str(layer)),
                )
                conn.execute(
                    """
                    INSERT INTO post_review_cache
                    (project_source_id, chapter_index, layer, fingerprint, model_id, result_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (source_id, chapter, str(layer), str(fingerprint), str(model_id or ""), payload, time.time()),
                )

    def list_post_review_cache(self, *, layer: str | None = None) -> list[dict]:
        """List lightweight cache metadata/result snapshots for the project quality database."""
        with closing(self._connect()) as conn:
            if layer:
                rows = conn.execute(
                    """
                    SELECT project_source_id, chapter_index, layer, fingerprint, model_id, result_json, created_at
                    FROM post_review_cache WHERE layer = ?
                    ORDER BY project_source_id, chapter_index
                    """,
                    (str(layer),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT project_source_id, chapter_index, layer, fingerprint, model_id, result_json, created_at
                    FROM post_review_cache
                    ORDER BY layer, project_source_id, chapter_index
                    """
                ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            raw = item.pop("result_json", "{}")
            try:
                item["result"] = json.loads(raw or "{}")
            except (json.JSONDecodeError, TypeError):
                item["result"] = {}
            out.append(item)
        return out

    def clear_post_review_cache(self, *, project_source_id: int | None = None, layer: str | None = None) -> int:
        """Delete selected post-review cache entries without touching translation QA/provenance state."""
        clauses: list[str] = []
        params: list[object] = []
        if int(project_source_id or 0) > 0:
            clauses.append("project_source_id = ?")
            params.append(int(project_source_id or 0))
        if layer:
            clauses.append("layer = ?")
            params.append(str(layer))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute("DELETE FROM post_review_cache" + where, tuple(params))
                return int(cursor.rowcount or 0)
