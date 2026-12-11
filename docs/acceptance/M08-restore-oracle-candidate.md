# M08B — SQLite restore test oracle candidate

Status: PROPOSED; no baseline exemption or acceptance yet.

The frozen test tests/test_backup_optimized.py::test_streamed_hashes_zip_and_restore_preserve_wal_commits retains a live sqlite3 connection after its transaction context and then calls apply_pending_restore. Windows CI [48774094468](https://github.com/Lalalalendia/fuul/actions/runs/48774094468) observed WinError 5 at os.replace; the same run's existing independent probe confirms closed-connection restore PASS, marker preserved on held connection, retry after close PASS. It also reproduces original multi-database non-atomicity; that is a distinct product risk, not a fixture issue.

Candidate changes the two transaction contexts in a disposable copy to closing(sqlite3.connect(path)) as conn, conn. It retains all original assertions, WAL writes, hash checks and commit/rollback behavior. CI executes the exact original and candidate on isolated profiles, validates the frozen archive and source, retains both raw test outputs and reports the original failure separately. An unexpected original result also fails the diagnostic. No production code, original tests, registry stages, baseline runner or archive changes.

A passing diagnostic establishes the test-lifetime explanation, not full Rust restoration or GUI acceptance. A later owner-approved decision is required to accept corrected evidence in lieu of the specific original FAIL. Do not waive any unrelated failures. Before enabling native writes, require exclusive profile ownership, restore-before-open, rollback/recovery evidence and safe shutdown. No user DB access or live operations.
