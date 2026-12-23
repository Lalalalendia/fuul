# Native task monitor — follow-up audit

## Implemented
- Project-scoped task snapshots from actual batch, single translation, glossary and AI Studio events.
- Validated live wave outcome/HTTP codes; no raw provider response, credentials or inferred online state. No automatic retry added.
- Managed live profile recovery recognition, scope checks and saved-task visibility on reopen.
- Removed unconditional zero progress on project cards; advertising read progress is indeterminate.
- Regression tests for idle display, real recorded batch progress and log, cancellation, recovery scope, and telemetry validation.

## Outstanding (not implemented by this patch)
- Consistency check: disabled whole-book check, terminology table/navigation and accepted forms.
- Semantic/book/literary/Alice QC: controls exist but are not connected in this view.
- Advertising: editable settings, pool actions, update/stop in this view; other Rulate/account controls exist.
- Translation editor: disabled maintenance, search/replace, quick Alice and whole-book operations; provenance viewer.
- Chapter editor: disabled recollect action.
- Glossary: manager/update-new-chapters and separate interrupt controls; generation modal has stop.

The audit is of related native Qt views, not a full feature-parity certification. Network is not actively probed. Existing consent, modal workflow, durable writes and no-repeat fences remain unchanged. Live Gemini requests and desktop installation were not executed as part of this source audit. CI is required before merge/release.
