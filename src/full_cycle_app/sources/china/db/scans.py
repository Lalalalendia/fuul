from __future__ import annotations




class ScansOperations:
    def start_scan_session(self, *, domain: str, range_from_id: int, range_to_id: int) -> int:
        cur = self.execute(
            """
            INSERT INTO scan_sessions(
                domain,
                range_from_id,
                range_to_id
            )
            VALUES (?, ?, ?)
            """,
            (
                (domain or "").strip().lower(),
                int(range_from_id or 0),
                int(range_to_id or 0),
            ),
            commit=True,
        )
        return int(cur.lastrowid or 0)


    def finish_scan_session(
        self,
        *,
        session_id: int,
        found_count: int,
        error_count: int,
        note: str = "",
    ) -> None:
        self.execute(
            """
            UPDATE scan_sessions
            SET
                finished_at = CURRENT_TIMESTAMP,
                found_count = ?,
                error_count = ?,
                note = ?
            WHERE id = ?
            """,
            (
                int(found_count or 0),
                int(error_count or 0),
                (note or "").strip(),
                int(session_id or 0),
            ),
            commit=True,
        )

