# M07 debt pack wire and independent response validation candidate

Depends on #50; #49 merged at 9ee79254 (9/9 jobs). Reuse original budgeted
packing, scope-bound debt work item and pack split already accepted in #21,
instead of creating a second packer. Add missing repair prompt (original
fixed instructions and ordered JSON fields), response decoding and per-debt
validation, candidate fingerprint and original same-source-aware echo and
cross-item contamination guards using the accepted Rust salvage/render
functions. Complete valid jobs survive truncated JSONL; unknown IDs ignored,
first occurrence of each known debt owns its response. Check exact coverage,
DOM domain, nonempty meaningful text and safe deterministic markup salvage;
return original scope hash with accepted segments. No hidden retries or
provider call; queue owner still validates scope against durable source.
Mixed-kind/duplicate expected work IDs fail closed (typed pack boundary).
Numeric atom adjacency assumes normal u64 atom IDs; diagnostic repr for
unusual atom IDs is not exhaustively equivalent. Add estimated repair runway
per kind, not a reservation or guarantee of RPD. Actual pack calls, pre-send
split dispatch, final coverage application and worker orchestration remain
pending. Two Rust tests and 279 original Python comparisons per OS planned,
including exact prompt strings, partial response, invalid segments, echo,
contamination and runway. No additional dependencies. Locked CI pending.
