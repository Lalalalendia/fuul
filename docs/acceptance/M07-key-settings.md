# M07 persistent API key settings candidate

Depends on #45. Use original UTF-8 settings.json and adjacent settings.json.lock,
not a new credential database. Preserve unrelated JSON fields, write a private
same-directory temporary file, fsync, atomic replace with bounded Windows
sharing-violation retry. File::lock uses the platform file lock; exact
cross-process Python/Rust lock compatibility still needs a dedicated test.
Do not run both applications as concurrent settings writers: Python's delayed
whole-cache saves can overwrite newer metadata despite an OS lock.

Startup imports nested legacy request histories into the existing SQLite
ledger before clearing them (idempotent import), migrates the simple api_keys
list, validates key shape, filters rejected and active quota-exhausted keys
and checks real RPD for the explicitly selected initial model. Existing
session open remains an isolated non-persistent entry point. Ancient flat
records with ambiguous model identity and non-UTF-8/corrupt settings fail
closed rather than guessing or overwriting; complete legacy encoding/flat
migration and automatic reset metadata cleanup remain pending.

HTTP 200 authentication evidence is persisted even for a rejected response
body, and explicit authentication rejection is distinct from quota
exhaustion. The executor returns settings-write success/failure without
discarding the provider result. Evidence is written after the attempt returns,
not immediately on response headers if the attempt future is dropped.
Reason is a stable nonsecret marker instead of arbitrary exception text.
Explicit provider quota exhaustion is model-specific; local budget denial
already lives in SQLite and does not extend the reset time. Manual clear
does not refund RPD. The startup snapshot is immutable for a session; live
settings edits and hot addition of keys require manager integration.
Worker failure status writes are synchronous at the worker boundary,
not appropriate for the GUI thread; successful verification uses a blocking
task. Full parity, exact lock interoperability and actual worker/queue
management are not accepted yet. Three storage tests plus one session
restart test, existing locked cross-platform CI; no real API calls.
