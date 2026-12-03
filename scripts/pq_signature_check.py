"""Dependency-free ML-DSA-65 publisher-signature check for the macos-26 CI job.

Uses only synthetic keys made here. Exits non-zero when the ML-DSA-65 helper
cannot be built or run, when a valid statement fails to verify, or when a
tampered, relabelled or downgraded envelope is accepted. The full cases live in
tests/test_artifact_signature.py (pytest), which skips ML-DSA where CryptoKit
lacks it.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/mac-mini"))
import artifact_signature as signatures  # noqa: E402


def refused(call):
    try:
        call()
    except signatures.SignatureRefused:
        return True
    return False


def main():
    if not signatures.pq_available():
        print("ML-DSA-65 helper unavailable: needs CryptoKit from the macOS 26 SDK and OS")
        return 1
    with tempfile.TemporaryDirectory(prefix="harbor-pq-check-") as temporary:
        root = Path(temporary)
        seed = root / "synthetic.seed"
        seed.write_bytes(os.urandom(signatures.ML_DSA_65_SEED_BYTES))
        seed.chmod(0o600)
        with seed.open("rb") as key:
            public = signatures.ml_dsa_public_key(key.fileno()).encode("ascii")
        rsa = root / "synthetic.pem"
        subprocess.run(["/usr/bin/openssl", "genrsa", "-out", str(rsa), "2048"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rsa_public = subprocess.check_output(["/usr/bin/openssl", "rsa", "-in", str(rsa), "-pubout"],
                                             stderr=subprocess.DEVNULL)
        raw = b"synthetic immutable offline archive"
        identity = signatures.digest(public)
        trust = signatures.trust_document({identity: public.decode()})
        value = signatures.statement(key_id=identity, source_commit="a" * 40, bundle_sha256=signatures.digest(raw),
                                     release_sequence=3, issued_at=1000, expires_at=2000)
        with seed.open("rb") as key:
            envelope = signatures.sign_statement(value, private_key_fd=key.fileno())
        args = dict(trust_sha256=signatures.digest(trust), key_id=identity, source_commit="a" * 40,
                    bundle_sha256=signatures.digest(raw), release_sequence=3, now=1100)
        checks = {}
        checks["valid ML-DSA-65 statement verifies"] = signatures.verify_artifact(raw, envelope, trust, **args).release_sequence == 3
        tampered = json.loads(envelope)
        tampered["statement"]["release_sequence"] = 4
        checks["tampered statement refused"] = refused(lambda: signatures.verify_artifact(
            raw, signatures.canonical(tampered), trust, **dict(args, release_sequence=4)))
        checks["substituted archive refused"] = refused(lambda: signatures.verify_artifact(raw + b"x", envelope, trust, **args))
        relabelled = json.loads(envelope)
        relabelled["statement"].update(schema_version=1, algorithm="rsa-sha256")
        checks["schema 1 relabel under ML-DSA trust refused"] = refused(lambda: signatures.verify_artifact(
            raw, signatures.canonical(relabelled), trust, **args))
        rsa_id = signatures.digest(rsa_public)
        rsa_value = dict(value, schema_version=1, algorithm="rsa-sha256", key_id=rsa_id)
        with rsa.open("rb") as key:
            rsa_envelope = signatures.sign_statement(rsa_value, private_key_fd=key.fileno())
        mixed = signatures.trust_document({rsa_id: rsa_public.decode()}, schema_version=2)
        checks["RSA envelope under ML-DSA trust refused"] = refused(lambda: signatures.verify_artifact(
            raw, rsa_envelope, mixed, **dict(args, trust_sha256=signatures.digest(mixed), key_id=rsa_id)))
        # Rotation: a ledger that consumed an RSA release accepts the next ML-DSA one.
        node = root / "node"
        node.mkdir(mode=0o700)
        ledger = node / "releases.json"
        rsa_trust = signatures.trust_document({rsa_id: rsa_public.decode()}, schema_version=1)
        rsa_old = dict(rsa_value, release_sequence=2)
        with rsa.open("rb") as key:
            old_envelope = signatures.sign_statement(rsa_old, private_key_fd=key.fileno())
        signatures.consume_release(signatures.verify_artifact(raw, old_envelope, rsa_trust, **dict(
            args, trust_sha256=signatures.digest(rsa_trust), key_id=rsa_id, release_sequence=2)), ledger, now=1100)
        receipt = signatures.verify_artifact(raw, envelope, trust, **args)
        signatures.consume_release(receipt, ledger, now=1100)
        checks["RSA-to-ML-DSA rotation keeps the release ledger"] = (
            json.loads(ledger.read_text())["release_sequence"] == 3
            and refused(lambda: signatures.consume_release(receipt, ledger, now=1100)))
    for name, ok in checks.items():
        print(("ok    " if ok else "FAIL  ") + name)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
