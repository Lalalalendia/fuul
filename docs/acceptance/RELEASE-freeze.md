# FUUL — P09 release freeze (2026-12-17)

Owner decision: do not expand auto-mode further; move to final release. The
existing author-mode implementation, limits and recovery safeguards remain.
No new queue features are required. Defects that threaten data, account scope,
duplicate external effects or safe cancellation remain release blockers.
This is a scope freeze, not production release authorization or a test waiver.

Candidate: [PR #154](https://github.com/Lalalalendia/fuul/pull/154), previously
`9fa85f0609bce11bce61bf7fabf134b3690b20e3`, targeting main
`139cc8bddb2b026ee24665eb2d7f9890101e1bb9`. The current release-freeze commit
only applies the exact trailing-line rustfmt correction and records this decision.
New CI must be checked against the exact new SHA.

## Verified baseline for the freeze

- P08N/P08O/P08P: Erolate recorded editor, larger than 32 chapter admission,
  backup retention and native release acceptance passed on the preceding
  candidates. P08P architecture debt/fanout/format errors = 0 on `fe6edc81`.
- On `9fa85f06`, [Repository rules](https://github.com/Lalalalendia/fuul/actions/runs/50051555843)
  measured 809 Rust files, zero hard debt and exactly one trailing blank-line
  formatting difference. Clippy correctness is a separate required gate.
- On the same SHA, [signed updater transaction](https://github.com/Lalalalendia/fuul/actions/runs/50051555901)
  passed on Windows and Linux; [fixture write](https://github.com/Lalalalendia/fuul/actions/runs/50051555868),
  [backup policy](https://github.com/Lalalalendia/fuul/actions/runs/50051556007),
  native Qt updater, Rust reusable core, Python/Rust parity laboratory,
  project-card read parity and Python visual reference succeeded.
- [Frozen Windows Python baseline initial](https://github.com/Lalalalendia/fuul/actions/runs/50051556034/job/154298998524)
  still fails `test_streamed_hashes_zip_and_restore_preserve_wal_commits`:
  WinError 5 during os.replace of projects.sqlite3.restoretmp. 67 tests
  passed, one failed in that job. Do not patch the frozen source, skip the
  assertion, or represent that failure as PASS. Compare the native restore
  evidence and resolve the treatment of the historical failure explicitly.
- Native desktop, browser spike and combined native release candidate were
  still running on that SHA at this snapshot.

## Release critical path (no new product features)

| Gate | Required evidence | Status at freeze |
|---|---|---|
| P09-A | Fresh native CI on exact integration head; zero hard architecture or formatting debt; retain the historical baseline report | Pending |
| P09-B | Ordinary Windows/Linux startup and migration of a closed copy, source unchanged, independent SQLite and backup/restore checks; manual smoke of core translation, source collection and publication workflows on disposable profiles | Partial; prior CI evidence, no real external actions approved here |
| P09-C | Build final Windows/Linux distribution from one accepted SHA; runtime inventory, licenses, clean-machine startup, stable launcher and worker lifecycle | Partial; current combined workflow is a disposable candidate, Windows compiler runtime and Linux Qt prerequisites must be accounted for |
| P09-D | Owner-controlled publisher key ceremony, reviewed public-key pin, exact version/tag/history, independently signed six-asset set and draft/promotion review | Blocked: key pin unset, no GitHub releases at audit |
| P09-E | Production update/rollback across two real installed generations, persistent trust floor, data/profile checkpoint, safe drain and recovery; separately approved activation | Blocked: production channel deliberately disabled |
| P09-F | Explicit final release approval, immutable release configuration, post-publication verification | Not started |

Existing detailed gates remain in [M10 release operator](M10-release-operator.md),
[production readiness](M10K-production-readiness.md) and
[product acceptance](../PRODUCT_ACCEPTANCE.md). The above snapshot does not
replace those safety contracts. P07 new automation development is removed
from the critical path; manual core workflows and existing P07 safety tests
remain required.

## Delivery distinction

The current 0.2.0 build is a candidate, not an authorized tag. A manual
first-release distribution with automatic updates disabled could be considered
separately if the owner explicitly accepts that change to the original
release contract, after distribution, data safety and relevant core gates
pass. It must not be presented as a fully functioning signed auto-updater.
Do not create a release/tag, enable the stable channel, install into a real
profile, publish a chapter, call paid providers or generate a real publisher
private key in CI or ChatGPT. The owner generates and retains the private key
outside the repository; only the independently verified public key is pinned.

Until the release gates are satisfied, production remains HOLD. No estimate
of product completeness is inferred from the number of successful workflows.

## P09-C — exact Release delivery (2026-12-17)

Acceptance of `c045cda6`: 12/13 workflows PASS; all native Rust/Qt workflows
including both real [native desktop jobs](https://github.com/Lalalalendia/fuul/actions/runs/50053756468)
and all five [combined release jobs](https://github.com/Lalalalendia/fuul/actions/runs/50053755974)
passed. Architecture report: 809 Rust files, hard debt=0, format errors=0,
cycles=0. Historical Windows Python baseline remains FAIL. The combined
signature uses a temporary CI key and installed-path acceptance uses isolated
profiles, not production authority.

Next revision changes packaging and CI only: each platform receives an
explicit 30-day downloadable Release-candidate artifact containing the exact
archive bytes actually consumed by the native verifier, the signed manifest,
fixture signatures, fixture public key, delivery receipt, SHA-256 sums, and
Russian launch prerequisites. Upload follows successful native staged tests.
Linux verify installs runtime packages rather than Qt SDK and additionally
starts the actual archived Qt executable in a fresh Ubuntu 24.04 container
with runtime-only dependencies and checks dynamic linking of the application,
workers and Node driver. The container smoke is not a full desktop clean-VM
acceptance; Windows runner still has preinstalled system components. Windows
uses the official Microsoft redistributable as a prerequisite, not arbitrary
copied compiler DLLs. Chromium is not preinstalled in the delivery.

No new app functions, no production key or channel activation, no stable
tag/release, and no new provider requests. Fresh CI required; full runtime
licensing/clean-machine and production gates remain open.

## P09-C2 — first-launch legacy discovery

User smoke on the delivered Windows candidate found an unnecessary manual
folder search. Frozen Python `config/paths.py` confirms its normal Windows
data root is `%LOCALAPPDATA%/FullCycleApp/data`; non-Windows fallback is
`~/.full_cycle_app/data`. The new Qt chooser checks the explicit absolute
`FULL_CYCLE_DATA_DIR`, normal runtime root, explicit legacy override and
recognized adjacent portable/development locations. No drive or arbitrary
sibling enumeration. Multiple candidates require selection; one candidate
is shown directly for confirmation, with a manual alternative. The existing
Rust copy/validation, no-overwrite and pending SQLite journal gates remain.
Existing imported workspaces reopen without rediscovery.

A synthetic native test checks the actual discovery function on both OSes,
candidate order, missing/relative/managed refusal, deduplication, portable
marker, no sibling scan and unchanged bytes. No real user profile was
accessed. CI pending. No new product function beyond first-launch usability.

## P09-C3 — import of closed legacy profiles with SQLite journals

User smoke found that any WAL, SHM or rollback journal caused the importer
to refuse the entire profile. The importer now captures and verifies the
raw closed profile, including associated journals, before opening any
SQLite handle. It normalizes affected databases in the unpublished private
copy using the existing SQLite Backup API. SHM is rebuilt only in that copy;
valid committed WAL frames and standalone hot rollback recovery use SQLite.
Inactive PERSIST journals are supported. Corrupt WAL checksums, orphaned
journals, ambiguous mixed active journals, and super-journal references
are rejected with the affected relative path. The source is rehashed before
admission, and no original journal is deleted. This remains an offline
import: close the old application and browser workers first; a per-file
stability check is not a live multi-database snapshot guarantee.

Added native process-level fixtures for committed/uncommitted WAL data,
nested DBs, inactive rollback journals, real hot rollback recovery,
damaged WAL refusal, orphan refusal and unchanged originals. Existing
pending recovery and no-overwrite checks remain. CI pending.

## P09-C4 — ordinary user profile in place, no library copy

Owner smoke found that copying the entire library into AppLocalData exhausted
the system disk. Owner authorized in-place operation. Ordinary no-argument
startup now selects the existing data root, validates/adopts it with a
distinct live admission marker, remembers its location, and opens it directly.
The previous copy importer is retained only for isolated historical tests.
Existing old copies are neither automatically reused, merged nor deleted.
All edits are real edits to the selected profile.

No mandatory full profile copy, database snapshot on every ordinary edit,
or full snapshot per live monitor tick. Existing-schema SQLite open performs
no automatic main-schema migration. The old disposable tests still require
their original snapshots. SQLite recovery remains SQLite-owned; initial
admission checks known database headers/journals and quick_check, pending
restores, and required main schema. Native owner and writer locks exclude
competing native sessions/mutations; old packaged Python does NOT participate
in these locks. The launcher checks the known old executable name where
possible. The user must close Python and all workers and never run both.
No claim of a cross-version hard lock, or of production update authorization.

New actual Qt acceptance uses an arbitrarily named existing data folder,
real WAL data, a real GUI pin mutation, remembered path, native owner
exclusion, fixture-mode refusal, incompatible schema refusal, and no
whole-profile copy/ordinary per-action backup. CI required before delivery.

Known existing Erolate schema migrations and missing quality/RPD schema
objects take a verified standalone snapshot of the affected DB only, in
the original profile's db_backups folder. Existing complete schemas do not
take that snapshot. These are native SQLite recovery files, not Python
backup ZIPs. No library files are duplicated. Added a unit test for
missing-index backup versus unchanged-schema no-op.

Ordinary publication/approved live batch UI admission uses the new marker.
Recorded repair/replay and the old copy importer do not accept live data.
Reopening rechecks the main DB writer availability and schema. An
unwritable application settings directory is nonfatal: the user may
select the data location again, without any requirement to write a
second copy to the system disk.

## P09-C5 — historical main-database schema compatibility

A user profile predating projects.is_pinned failed at the existing-schema
guard. Native ordinary admission now migrates projects.sqlite3 in place:
38 known tables, 66 explicit additive column rules, 38 index/trigger
definitions derived from the frozen Python schema. An independent catalog
checker compares every definition and the derived-summary/edited-timestamp
backfill against Python. Missing tables/fields are planned before DDL and
indexes/triggers are applied after columns. The original book library and
unknown user tables/columns are not copied or removed. Unknown missing base
identity fields or unrelated databases are refused rather than guessed.

Only the affected main SQLite database is backed up, in the selected data
directory, when schema changes are necessary. The verified backup includes
committed WAL records. All migrations are transactional; a failure leaves
the original logical schema/data unchanged (SQLite journal recovery may
already have occurred). No additional backup when the schema is current.
Existing complete schemas only refresh missing derived project summaries.
No automatic ad-policy rewrite or unrelated sidecar migration in this step.
The historical source fixture now removes pinning, prompt and edited source
fields, summary/funnel tables, and an index before actual Qt startup; tests
assert the original canary, committed data, verified pre-migration DB,
recreated objects, and absence of another copy or backup on restart.

## P09-C6 — user smoke: responsive layout, existing Chrome profiles, updater entry

The ordinary Qt main window no longer sums the width of all account/project
actions into its minimum size. Action groups wrap at available logical width;
account splitter is resizable and project columns scroll independently. The
initial window is bounded by the current display's work area. Real Qt tests
resize to 1024x600 and 1366x768, check every visible action/filter, exercise the
original sorting/pinning flow and save compact screenshot evidence.

The frozen Python browser code resolves MY_PROJECT_PROFILES_ROOT or
HOME/.my_project/profiles (USERPROFILE on Windows). Live Rust Rulate sessions
now look there first for the exact acc_ID_login or older acc_ID directory,
validate the existing account marker, and use it in place. Previously
created native profiles remain available as a fallback; no cookie copying,
directory reset, disk scan, or automatic login to a different account.
The native lock and remote account identity checks remain. Missing profiles
are created only by explicitly requested authorization. Disposable tests
never look in the actual home. ChromeDriver may be suggested from PATH;
it still requires one explicit executable approval, and Python's installed
Chrome/Playwright does not by itself provide a ChromeDriver executable.

Owner requested automatic updates. Ordinary packaged startup now exposes a
separate update control and starts the existing signed updater's automatic
status/check path once per launch. An unavailable channel closes silently;
a verified offer is displayed when a production channel is ready. Existing
manual Gemini settings and laboratory tests remain. This is not yet a
production automatic installation: at this audit the Releases collection
was empty, the independent publisher pin was None and the production
installer/channel remained HOLD. Do not use CI fixture signatures or simply
flip the channel flag. Owner key provisioning and writable installed
two-generation acceptance remain required before activation. The user
authorizes completing that work; no private key is requested in chat.

## P09-C7 — automatic ChromeDriver provisioning

For an admitted live profile, the Qt caller determines the installed Google Chrome version and requests a matching MAJOR.MINOR.BUILD from Google's official Chrome for Testing endpoint. The Rust helper downloads the fixed HTTPS archive without redirects, bounds response/expanded sizes, extracts only the exact executable, and installs it into a new versioned directory beside the data. A local SHA-256 receipt detects cache modifications; authenticity of the original download relies on the fixed HTTPS origins, not a Google-provided signature. A matching cached driver requires no download. After Chrome build changes, a new cache is selected. Manual approval is a fallback, not the normal flow. Disposable tests cannot access the live cache or network. Added offline tests for URL/version constraints, bounded extraction, cache reuse and modified binary refusal. Actual network compatibility on the user's machine remains to be verified.

## P09-C8 — portable signed updates (separate stacked acceptance)

A downloaded verified package can now be staged beside the program in
.fuul-versions/vVERSION/app, with its exact signed manifest and signature
retained outside the signed application tree. No in-use executable is
overwritten, no user library is copied, and the original generation
remains available as evidence. Ordinary launch checks the new signed tree,
holds the existing profile owner/writer locks, and runs an actual read-only
Qt account/project startup check before recording a monotonic floor and
starting the new application with the same admitted profile. If an
unconfirmed candidate fails verification or read-only startup, the current
generation can continue; if a previously admitted higher floor cannot be
satisfied, refuse downgrade instead of guessing at data recovery.

The ordinary updater can automatically check, download and prepare a signed
release; activation occurs at the next normal launch, never by killing
an open session. This portable path admits schema-compatible updates.
It does not claim automatic rollback of user writes or schema migrations
that fail after read-only preflight. There is still no production publisher
pin or published release: the independent channel flag remains closed
until the owner key and installed-path acceptance are available. Fixture
keys cannot enable production. Existing transaction/rollback laboratory
is retained, and new signed version-store tampering/floor tests added.

## P09-C9 — live Rulate account admission

Ordinary account-bound Rulate jobs open only an existing marked profile; they no longer create an empty profile during an operation. The common Session checks the authenticated account on the Rulate home page before opening any selected book or invoking a sync, publication, recovery or advertising operation. A missing, different, or unconfirmed account is not an admission. Unknown site markup or challenge pages fail closed rather than treating a public author link as proof. Existing per-page account checks remain in force. The TOC/text/recovery dialog distinguishes blocked authentication from generic synchronization failure and has a readable minimum width. No account is reassigned, no cookie data is copied, no automatic logout or password submission occurs. Added unit tests for exact identity admission and rejection of guest, other account, unavailable and cancelled checks. Actual site DOM and saved session compatibility on the owner's machine are not established by these offline tests.
