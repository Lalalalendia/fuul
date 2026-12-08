# M07: immutable source/target preparation and request packing candidate

Parent PR #20 accepted; original Python unchanged. CI pending.

- Reuse the existing HTML token fragment tree to extract visible source/target text slots with immutable DOM path, code-point offsets and source-unit SHA-256. Port original source promotion/footer/next-chapter policy. Mark exclusions; raw snapshot preserves even excluded text. Derived cleanup removes only classified slots or fully excluded blocks.
- Port exact bounded 480-code-point splitting, durable source-unit reconstruction without parsing, target slot signatures and CJK residue, provider TSEG/TSRC markers and render-domain identifiers. Provider bundle does not yet apply media/link placeholders; caller supplies the proper cleaned source chunk. Arbitrary malformed HTML/browser repair, nonstandard BeautifulSoup serialization, processing instructions, and exotic entity handling not accepted.
- Port source atom identities, 1:1 source-unit binding validation, source-owned render domains, semantic groups, exact columnar-v1 prompt JSON and meaningful-text gate. No coverage response reconciliation or render recovery in this candidate.
- Port debt ownership SHA-256, stale/corrupt scope refusal, age/completion-weighted packing under original job/source/output/atom budgets, split-pack and fair claim calculation. Single oversized work item remains a pack as in Python; the future executor must enforce final provider admission.
- Comparative CI invokes original source_units, prepared source/target, translation_completeness and translation_units code, plus original pure request packing definitions via AST. Uses actual generated fixtures, no provider calls, no credentials. No cache claims: bounded single-flight prepared cache and media/link restoration remain separate.
- Intentional typed input restrictions: positive split limit, valid debt identity, no negative budgets in work items. These failures are not counted as arbitrary malformed-input parity.
- Next: prepared provider/placeholder cache, context response validation and semantic preflight persistence, coverage reconciliation, provider adapters and executor.
