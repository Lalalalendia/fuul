# M07 glossary request executor — candidate

The two-phase owned queue now has an application-layer Gemini adapter. The frozen original GlossaryBatchProcessor uses request_role=glossary, allow_incomplete=False and separate discovery/canonization prompts. This adapter uses the existing KeyLease admission/transport, preserves configured streaming, rejects network partials, retains complete JSON entries on other truncation, and separates the paid report from local atomic settlement. Empty phase inputs skip the provider; stale claims cannot commit.

Scope: explicit two-phase tasks, with caller-supplied original canonization reference filtering/formatting. The original SmartGlossaryFilter formatting and project-manager dispatch are not claimed here. The project-manager must retain paid reports until local settlement, wire the configured reference context and failure/backlog handling, and maintain the global phase barrier. No new schema/dependency or frozen Python modification. No real API call or publication.

Acceptance candidate: existing direct Python prompt and reply comparisons plus recorded transport against the actual quota ledger and SQLite queue. CI pending. Production integration and recovery acceptance remain open.
