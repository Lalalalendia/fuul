"""Offline FUUL publisher key ceremony; no automatic pin, activation or publication.

The reviewer owns the challenge and independently checks the public fingerprint.
The signer owns the private key on a separate trusted machine. A valid proof
demonstrates possession only; it is not proof of identity or approval.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

from prepare_release import ROOT, ordinary, public_der, run, signature

DOMAIN = b"FUUL-PUBLISHER-KEY-PROOF-V1\0"
PREFIX = b"repository=Lalalalendia/fuul\nproduct=FUUL\n"
PATTERN = re.compile(
    re.escape(DOMAIN + PREFIX)
    + rb"public_sha256=([a-f0-9]{64})\nnonce=([a-f0-9]{64})\n"
)


def external(path, exists=True):
    path = Path(path)
    if exists and not stat.S_ISREG(ordinary(path).st_mode):
        raise ValueError("expected an ordinary ceremony file")
    path = path.resolve(strict=exists)
    if path.is_relative_to(ROOT):
        raise ValueError("ceremony files must stay outside the source checkout")
    return path


def bounded(path, limit):
    path = external(path)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("ceremony file outside size budget")
    return data


def write_new(path, data):
    path = external(path, exists=False)
    with path.open("xb") as stream:
        stream.write(data)


def identity(public):
    raw = public_der(external(public))
    return raw, hashlib.sha256(raw).hexdigest()


def initialize(directory):
    """Owner-operated first key only; private bytes and password never printed."""
    directory = Path(directory).expanduser().resolve()
    if directory.is_relative_to(ROOT):
        raise ValueError("publisher directory must stay outside the source checkout")
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    private = directory / "fuul-publisher.pem"
    public = directory / "fuul-public.pem"
    # OpenSSL obtains the encryption passphrase interactively from the owner.
    # Inherit the local terminal, never accept or forward a password parameter.
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519",
                    "-aes-256-cbc", "-out", str(private)], check=True)
    private.chmod(0o600)
    subprocess.run(["openssl", "pkey", "-in", str(private),
                    "-pubout", "-out", str(public)], check=True)
    raw, fingerprint = identity(public)
    write_new(directory / "fuul-public.raw", raw)
    return {
        "repository": "Lalalalendia/fuul",
        "public_key_hex": raw.hex(),
        "public_key_sha256": fingerprint,
        "production_authority": False,
    }


def challenge_bytes(public):
    _, fingerprint = identity(public)
    return (DOMAIN + PREFIX + f"public_sha256={fingerprint}\n".encode("ascii")
            + f"nonce={secrets.token_hex(32)}\n".encode("ascii"))


def checked_challenge(challenge, public):
    raw, fingerprint = identity(public)
    message = bounded(challenge, 512)
    match = PATTERN.fullmatch(message)
    if not match or match[1].decode("ascii") != fingerprint:
        raise ValueError("challenge is not bound to this FUUL public key")
    return message, raw, fingerprint, match[2].decode("ascii")


def create(public, challenge):
    message = challenge_bytes(public)
    write_new(challenge, message)


def prove(public, private, challenge, proof):
    public = external(public)
    private = external(private)
    message, raw, _, _ = checked_challenge(challenge, public)
    if public_der(private, private=True) != raw:
        raise ValueError("private key does not match the challenge public key")
    with tempfile.TemporaryDirectory(prefix="fuul-publisher-proof-") as tmp:
        output = Path(tmp) / "proof.sig"
        signature(message, private, public, output)
        write_new(proof, output.read_bytes())


def review(public, challenge, proof, expected_fingerprint):
    public = external(public)
    message, raw, fingerprint, nonce = checked_challenge(challenge, public)
    if fingerprint != expected_fingerprint:
        raise ValueError("independent public fingerprint differs")
    proof_bytes = bounded(proof, 64)
    if len(proof_bytes) != 64:
        raise ValueError("invalid proof signature length")
    # Verify a private snapshot of the exact reviewed message and signature.
    with tempfile.TemporaryDirectory(prefix="fuul-review-proof-") as tmp:
        message_path = Path(tmp) / "challenge.bin"
        signature_path = Path(tmp) / "proof.sig"
        message_path.write_bytes(message)
        signature_path.write_bytes(proof_bytes)
        run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin",
             "-inkey", public, "-in", message_path, "-sigfile", signature_path])
    return {
        "repository": "Lalalalendia/fuul",
        "algorithm": "Ed25519",
        "public_key_sha256": fingerprint,
        "public_key_hex": raw.hex(),
        "challenge_nonce": nonce,
        "proof_of_possession": True,
        "rust_candidate": "Some([" + ", ".join(f"0x{x:02x}" for x in raw) + "])",
        "publisher_approved": False,
        "production_authority": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    init = sub.add_parser("init")
    init.add_argument("--key-dir", type=Path, default=Path.home() / ".fuul-publisher")
    for op in ("challenge", "prove", "review"):
        command = sub.add_parser(op)
        command.add_argument("--public-key", type=Path, required=True)
        command.add_argument("--challenge", type=Path, required=True)
        if op != "challenge":
            command.add_argument("--proof", type=Path, required=True)
        if op == "prove":
            command.add_argument("--private-key", type=Path, required=True)
        if op == "review":
            command.add_argument("--expected-fingerprint", required=True)
    args = parser.parse_args()
    if args.op == "init":
        print(json.dumps(initialize(args.key_dir)))
    elif args.op == "challenge":
        create(args.public_key, args.challenge)
        print(json.dumps({"challenge_created": True, "production_authority": False}))
    elif args.op == "prove":
        prove(args.public_key, args.private_key, args.challenge, args.proof)
        print(json.dumps({"proof_created": True, "production_authority": False}))
    else:
        print(json.dumps(review(args.public_key, args.challenge, args.proof,
                                args.expected_fingerprint)))


if __name__ == "__main__":
    main()
