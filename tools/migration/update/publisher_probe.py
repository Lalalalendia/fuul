"""Disposable publisher ceremony acceptance, using independent OpenSSL keys."""
import hashlib
import json
import sys

from prepare_release import ROOT, pinned_publisher, public_der, require_pinned_publisher


def exercise(root, key, public, other_key, other_public, pack_command, run):
    script = ROOT / "tools/migration/update/publisher_ceremony.py"
    challenge = root / "publisher.challenge"
    proof = root / "publisher.proof"
    raw = public_der(public)
    fingerprint = hashlib.sha256(raw).hexdigest()
    prefix = [sys.executable, script]
    create = prefix + ["challenge", "--public-key", public, "--challenge", challenge]
    prove = prefix + ["prove", "--public-key", public, "--private-key", key,
                      "--challenge", challenge, "--proof", proof]
    review = prefix + ["review", "--public-key", public, "--challenge", challenge,
                       "--proof", proof, "--expected-fingerprint", fingerprint]
    run(create)
    run(create, ok=False)
    wrong = prove.copy()
    wrong[wrong.index("--private-key") + 1] = other_key
    run(wrong, ok=False)
    assert not proof.exists()
    run(prove)
    run(prove, ok=False)
    report = json.loads(run(review))
    assert report["proof_of_possession"] and not report["publisher_approved"]
    assert report["production_authority"] is False
    assert report["public_key_sha256"] == fingerprint
    assert report["public_key_hex"] == raw.hex()
    source = "pub(super) const PUBLISHER_KEY: Option<[u8; 32]> = " + report["rust_candidate"] + ";"
    assert pinned_publisher(source) == raw
    wrong = review.copy()
    wrong[-1] = hashlib.sha256(public_der(other_public)).hexdigest()
    run(wrong, ok=False)
    wrong = review.copy()
    wrong[wrong.index("--public-key") + 1] = other_public
    run(wrong, ok=False)
    # A proof from the same key cannot satisfy a new reviewer challenge.
    next_challenge = root / "publisher-next.challenge"
    next_create = create.copy()
    next_create[-1] = next_challenge
    run(next_create)
    wrong = review.copy()
    wrong[wrong.index("--challenge") + 1] = next_challenge
    run(wrong, ok=False)
    changed = bytearray(proof.read_bytes())
    changed[0] ^= 1
    proof.write_bytes(changed)
    run(review, ok=False)
    # The disposable key must not satisfy the actual committed publisher pin.
    # This gate remains mandatory after the owner has provisioned a real pin.
    try:
        require_pinned_publisher(raw, fingerprint)
    except ValueError as error:
        assert ("publisher key not provisioned" in str(error)
                or "signer is not the committed FUUL publisher" in str(error))
    else:
        raise AssertionError("disposable publisher unexpectedly authorized")
    # Production-intended signing must fail before generating any output.
    command = pack_command.copy()
    out = root / "pinned-release"
    command[command.index("--out") + 1] = out
    run(command + ["--require-pinned-publisher", "--publisher-fingerprint", fingerprint],
        ok=False)
    assert not out.exists()
    print("PASS FUUL publisher challenge, proof, fingerprint, replay and unprovisioned pin gate")
    print("PASS disposable publisher cannot authorize a pinned production release")
