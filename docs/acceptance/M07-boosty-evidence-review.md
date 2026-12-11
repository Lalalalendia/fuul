# Boosty M07 evidence review

Reviewed all 17 BOOSTY feature IDs and 69 original test declarations in the existing registry. 33 now point to related Rust tests actually observed passing in the Ubuntu job of [#113](https://github.com/Lalalalendia/fuul/pull/113), [run 48766892631](https://github.com/Lalalalendia/fuul/actions/runs/48766892631), SHA 67f94464d3a24723b45713833a447742737db6a3; the Linux/Windows matrix completed successfully. These links cover 12 feature IDs and identify useful native evidence, NOT necessarily full equivalence of the Python test. Parity status and feature stage are not promoted. The remaining 36 original test declarations need specific mapping or coverage. The project-store comparative report recorded 198 mixed operations, 30 error cases and 21 tables; these are not Boosty-only counts.

Candidate implementation review by feature:
- 001–004: durable queue claim/recovery, typed form, title cap, account state (#97–102, #112–113); current live receipt and login unverified.
- 005–008: book metadata, snapshot source fallback, append-only plan, review/manual links, CSV (#103–105); historical data and exact original scenario coverage open.
- 009–012: creator URL, future schedule, optional tags, whole-chapter planning (#97–100); real DOM and optional-tag failure behavior still need proof.
- 013–016: defaults, journal, shared accounts, selection (#108–113); enhanced stage diagnostics #114 is not yet accepted. No full diagnostic or GUI parity claim.
- 017: offline TXT export (#106), including 422-part native test, original content parity subset; graphical actions pending.

M07 as a whole remains ACTIVE; registry denominator is not approved (103 feature entries across subsystems). Important deviations needing owner review: strict paid-mode block without stored verified price, account-wide reservations across creator filters, legacy invalid URL review, safer duplicate/attempted-row protection and CSV formula neutralization. No change to release gates. M08 work may proceed on a separate read-only vertical slice while this evidence is completed; do not claim complete parity or operational acceptance.
