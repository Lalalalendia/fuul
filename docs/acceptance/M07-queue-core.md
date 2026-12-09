# M07 translation queue core candidate

Depends on #46. Preserve the Python in-memory SQLite working queue and
separate recovery snapshot architecture. Original tables and indexes copied
from ChapterQueueManager._create_schema, including task errors, chunk
results, debt, glossary and discovery results. Additive upgrades for older
task cost/type and debt source_chars columns. Claim uses priority descending
and sequence ascending within a coordinated immediate transaction. Complete,
fail and retry require current worker ownership; chunk result and completion
commit atomically. Error history and retry/failure are one transaction
(intentional stronger atomicity than separate original calls). Rescue tasks
and debt work without deleting checkpoint payload or history. Snapshot uses
SQLite backup, same meta_info, quick_check, staged restore and original
in_progress-to-pending rescue SQL; file replacement reuses bounded atomic
file helpers. No live DB or real provider calls.

This is the queue storage boundary, not the finished task manager. Task IDs,
payloads, and original 32-digit EPUB signature are explicit caller inputs.
The file identity calculation, initial chapter deduplication/batch expansion,
automatic checkpoint debounce/flush, glossary phase transitions, full debt
claim/finalization, GUI and worker loop remain to be connected. Missing
or invalid file identity fails closed. Legacy source_chars backfill supports
the expected string source_texts/current_translation payload. The comparison
runs original Python schema, task and history operations and snapshot
validation, with isolated in-memory connection and event doubles. A single
vertical Python-to-Rust-to-Python scenario plus three Rust tests; no claims
of complete queue parity. Strict CI pending.
