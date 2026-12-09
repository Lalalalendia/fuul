# M07 — project-local entity gate

Python reference 1d137e2da8e8ede685e4194e6a45670ecd29a3a5.
Ports the entity branch of original translation_gates.run_translation_gates:
canonical name inflections, unambiguous source evidence, one-character CJK
lexical ambiguity (NFKC and original Unicode ranges), stable longest-name-first
substitution, explicit capitalized alias drift, unverified-name warnings, and
coreference relaxation after an established canonical name. Keeps the original
ordering and exact finding evidence. Does not block a name merely because it
is replaced by a pronoun. Ambiguous canonical names remain warnings.
24 direct comparisons per OS against actual Python with controlled compiled
context and exact-slot map. No claim of end-to-end context compiler wiring.
No new dependencies, original Python changes, publication or live requests.
Remaining: connect actual per-chapter context, structural validator, full XHTML
body replacement, canonical provenance, registration and queue settlement.
CI pending.
