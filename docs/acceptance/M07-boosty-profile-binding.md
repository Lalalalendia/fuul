# M07 existing Boosty browser profiles — candidate

The saved SQLite account ID, creator slug and explicit existing profile directory are reused, with Python's checked owner identity 20,000,000 + account ID. The supplied profile root is an explicit trust boundary: missing paths, relative paths, the root itself, outside-root paths and symlink escapes are rejected. Existing shared ChromeDriver profile locking and Python marker schema/owner checks are reused. Existing directories are not reset, renamed, copied or replaced. A nonempty unmarked profile is rejected for manual reconciliation. The original Rulate profile launch remains unchanged.

Manual login opens a visible Chromium window at the Boosty homepage once. The caller owns the session and its close lifecycle. No passwords, cookies or tokens are read, exported or injected. Stored auth_status and successful navigation are not proof of the signed-in creator. The actual live owner DOM evidence is still missing, and this package does not set authorized or enable submission. Custom legacy paths require an explicitly approved containing root; missing directories are not silently created.

Four profile-binding tests (one Unix-only) and two existing-directory lock/marker tests. CI pending. No new dependencies, schema changes or real remote account actions.
