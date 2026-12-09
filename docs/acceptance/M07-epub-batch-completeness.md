# M07 — HTML batch completeness and isolated media assessment

Python reference: 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Original translation_completeness.validate_translation_completeness and its deterministic marker parser/sequence repair.

Ports exact and lenient TSEG parsing, adjacent TSRC, unique source-hash recovery,
one unambiguous ID typo, long offset runs, missing/duplicate markers, meaningful
visible content, and original per-unit and total length thresholds. Adds 28 direct
Python comparisons to the existing batch oracle per OS, including positive and
negative boundary cases. Numeric markers with non-ASCII digits fail closed.

Local resume assesses each extracted candidate independently and restores media
from that chapter's exact prepared placeholder map. Missing boundary affects
only its own candidate. Result remains BATCH_CANDIDATES: neither a completeness
pass nor restored_body authorizes a revision or completion. Uses prepared
chapter maps rather than reconstructing the legacy full-document map.
No new dependencies, Python reference modifications, provider calls or publication.
Deterministic translation gates, canonical marker/provenance reconstruction,
body replacement, quality registration and retry decisions remain pending.
CI pending; parser differences on malformed HTML remain a comparison risk.
