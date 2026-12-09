# M07 split-v2 executor and queue integration candidate

Depends on #58. One explicit worker step per invocation: register canonical
source and save split plan; send one pending leaf through the same admitted
Gemini executor and persist its reconciled coverage; settle paid leaf locally;
hold parent with durable repair jobs if incomplete; reapply only unapplied
completed repairs of that exact leaf; record complete leaf and continue.
RPD/cancel/provider-stop never resend the persisted paid/complete sibling.
Parent publication recomputes canonical source IDs, split plan, complete
coverage and final XHTML from the queue-owned checkpoint under the original
project commit lock; register same quality revision and map, then complete task.
Two offline actual EPUB/queue/ledger tests (snapshot reopen and partial repair).
No live requests, no new dependencies. Locked Linux/Windows CI pending.

Explicit deviations from Python: worker step API instead of recursive provider
loop; one leaf repaired before continuing pending siblings, rather than
accumulating sibling debts before holding; stricter source ID and exact clean
leaf verification; paid_leaf internal checkpoint and retained evidence;
refuse leaf exceeding supplied target rather than guessing; no older Python
split-v2 import. Caller must loop on SPLIT_PENDING, handle provider stops,
RPD/drain/cancel and flush snapshots before reporting durable progress.
No cross-resource crash atomicity. Deferred leaf residual logic retains
history and stops unchanged/repeated completeness scope. Source-only planner
is not a full external API or GUI equivalence claim. Emergency epub_chunk
queue/assembler, proactive option wiring/adaptive target, full parent QA,
semantic audit, batch and manager remain open.
