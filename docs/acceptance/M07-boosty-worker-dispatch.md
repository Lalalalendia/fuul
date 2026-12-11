# M07/M08 boundary: native Boosty worker dispatch — candidate

The current workspace contains reusable Rust crates, not a native desktop shell. The frozen Python UI remains unchanged. This package implements the real nonblocking operation boundary needed by the M08 desktop adapter; it is not a GUI acceptance claim.

One application-owned BoostyWorker slot is shared across the planner and manager windows. The selected operation, database path, browser config and reviewed evidence are owned by the dedicated native thread. The thread opens the existing database and owns Chromium for its whole lifetime. No connection or browser session is transferred into UI state. start rejects overlap until the terminal result is consumed. poll drains progress before one final result and never joins a running thread. request_stop is cooperative; no thread is detached, killed or retried. Drop is a blocking shutdown fallback; desktop close must request stop and continue polling instead of destroying the slot on the event loop.

Action mapping:
- Upload selected/queue: explicit project/account/post IDs -> existing scoped queue, progress, durable confirmed/failed/uncertain report.
- Refresh subscription levels: verified creator -> existing complete-observation sync.
- Test selected post: same native prepare-only flow -> inspection-ready event, keep visible window until close or stop. No local claim or scripted submit; operator must not manually publish from the test window.
- Open profile: existing profile, visible Chromium -> manual-ready event, no claimed auth result.
- Stop/close: cooperative stop, retain any post-click confirmation and wait for cleanup.

Visible workers observe the count of all Chrome windows without reading URL or content. Lost WebDriver observation is separate from zero windows and does not prove a clean user close. Browser close errors stay explicit, preserving the existing profile-lock policy. Queue/UI messages carry IDs and metadata, not copied chapter text. Worker panic is terminal, with recovery still restricted to exclusive startup. The clock must match browser local time. No default live DOM selectors or real remote posts.

Four new lifecycle/dispatch tests plus an extended local HTTP WebDriver fixture for window counting. No new dependencies, schema migrations, Python changes or GUI toolkit selection. M08 graphical windows, real click tests and controlled live acceptance remain NOT RUN. CI pending.
