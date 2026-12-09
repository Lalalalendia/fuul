# M07 debt pack execution candidate

Depends on #51; #50 merged at f804a870 (9/9 jobs). Connect real SQLite debt
claim, original model-based pack budget, history feedback after MAX_TOKENS,
existing source-core pack/repair prompt/parser, and existing session
request executor. The application adds a workspace edge to source-core,
not an external dependency. The owner supplies a unique worker generation,
the selected model and a glossary/style callback for each actual subpack.
Use non-streaming repair, allow_incomplete=false, original role and full
output allowance of the actual selected model. Reject oversized multi-job
envelopes before provider start and split in deterministic order without
another claim or RPD charge. A singleton envelope failure is counted once,
matching the original terminal attempt behavior. Complete responses commit
accepted/errors independently. Partial response saves complete accepted
jobs and releases only unresolved current jobs; other packs release neutral.
Transient/cancel releases are noncountable; local RPD denial drains the key.
Drop returns still-owned work neutral; already recorded RPD remains durable.
Stop returns sanitized reason, actual model, HTTP status and delay for the
worker manager, which still owns cancellation, failover and waiting policy.
No automatic content retries or calls after a stopped subpack. Context and
style production, legacy recovery circuit, actual scheduling by the manager,
final chapter coverage and persistent output commit remain open. No real
provider requests in tests. Three integrated offline tests using actual
queue/ledger and synthetic transport: split and charge, partial salvage,
future drop. Full Python worker orchestration parity and CI pending.
