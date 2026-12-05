"""Experiment: do the NIST backup post-quantum algorithms work from Python today?

Checks, on a real machine:
  * HQC (NIST's backup to ML-KEM, different maths: error-correcting codes)
  * SLH-DSA (FIPS 205, hash-based signatures, backup to ML-DSA)
  * ML-KEM-1024 (the strongest ML-KEM level, already in our crypto library)
  * a combined ML-KEM-768 + HQC key, the way PartTrail would wrap company keys with both

Prints a Markdown report (also written to the GitHub Actions job summary).
Not production code: liboqs says it is for research and prototyping.
"""

from __future__ import annotations

import os
import platform
import statistics
import time
from collections.abc import Callable

import oqs
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import mlkem
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RUNS = 50
lines: list[str] = []


def out(text: str = "") -> None:
    print(text)
    lines.append(text)


def ms(fn: Callable[[], object], runs: int = RUNS) -> float:
    times = []
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times)


def pick(names: list[str], *wanted: str) -> str | None:
    for name in names:
        if all(w.lower() in name.lower() for w in wanted):
            return name
    return None


kems = oqs.get_enabled_kem_mechanisms()
sigs = oqs.get_enabled_sig_mechanisms()

out("# Backup post-quantum algorithms: live test")
out()
out(f"- liboqs {oqs.oqs_version()}, liboqs-python {oqs.oqs_python_version()}, "
    f"Python {platform.python_version()} on {platform.machine()}")
out(f"- HQC mechanisms available: {', '.join(n for n in kems if 'HQC' in n) or 'none'}")
out(f"- SLH-DSA mechanisms available: {sum('SLH' in n.upper() for n in sigs)}")
out()
out("| Algorithm | Works | Public key | Ciphertext / signature | Keygen | Encaps / sign | "
    "Decaps / verify |")
out("| --- | --- | --- | --- | --- | --- | --- |")

# --- HQC -------------------------------------------------------------------------------------
hqc_name = pick(kems, "HQC", "256") or pick(kems, "HQC")
if hqc_name:
    with oqs.KeyEncapsulation(hqc_name) as kem:
        public = kem.generate_keypair()
        ct, ss_enc = kem.encap_secret(public)
        ok = kem.decap_secret(ct) == ss_enc
        keygen = ms(lambda: oqs.KeyEncapsulation(hqc_name).generate_keypair(), 10)
        enc = ms(lambda: kem.encap_secret(public), 20)
        dec = ms(lambda: kem.decap_secret(ct), 20)
    out(f"| {hqc_name} | {'yes' if ok else 'NO'} | {len(public):,} B | {len(ct):,} B | "
        f"{keygen:.2f} ms | {enc:.2f} ms | {dec:.2f} ms |")
else:
    out("| HQC | not built into this liboqs | | | | | |")

# --- SLH-DSA ---------------------------------------------------------------------------------
slh_name = (
    pick(sigs, "SLH", "SHA2", "128S")
    or pick(sigs, "SLH", "128s")
    or pick(sigs, "SLH")
)
if slh_name:
    message = b"parttrail audit checkpoint"
    with oqs.Signature(slh_name) as signer:
        public = signer.generate_keypair()
        signature = signer.sign(message)
        with oqs.Signature(slh_name) as verifier:
            ok = verifier.verify(message, signature, public)
            bad = verifier.verify(message + b"!", signature, public)
        keygen = ms(lambda: oqs.Signature(slh_name).generate_keypair(), 3)
        sign = ms(lambda: signer.sign(message), 3)
        with oqs.Signature(slh_name) as v2:
            verify = ms(lambda: v2.verify(message, signature, public), 20)
    out(f"| {slh_name} | {'yes' if ok and not bad else 'NO'} | {len(public):,} B | "
        f"{len(signature):,} B | {keygen:.2f} ms | {sign:.2f} ms | {verify:.2f} ms |")
else:
    out("| SLH-DSA | not built into this liboqs | | | | | |")

# --- ML-KEM-1024 (our current library) -------------------------------------------------------
key = mlkem.MLKEM1024PrivateKey.generate()
pub = key.public_key()
ss, ct = pub.encapsulate()
ok = key.decapsulate(ct) == ss
keygen = ms(mlkem.MLKEM1024PrivateKey.generate)
enc = ms(pub.encapsulate)
dec = ms(lambda: key.decapsulate(ct))
out(f"| ML-KEM-1024 (cryptography) | {'yes' if ok else 'NO'} | "
    f"{len(pub.public_bytes_raw()):,} B | {len(ct):,} B | {keygen:.3f} ms | {enc:.3f} ms | "
    f"{dec:.3f} ms |")

# --- Combined ML-KEM-768 + HQC wrapping key ---------------------------------------------------
out()
if hqc_name:
    ml = mlkem.MLKEM768PrivateKey.generate()
    ml_ss, ml_ct = ml.public_key().encapsulate()
    with oqs.KeyEncapsulation(hqc_name) as h:
        h_pub = h.generate_keypair()
        h_ct, h_ss = h.encap_secret(h_pub)
        h_back = h.decap_secret(h_ct)
    info = b"parttrail/dek-wrap/mlkem768+hqc"
    kek_wrap = HKDF(hashes.SHA256(), 32, None, info).derive(ml_ss + h_ss)
    kek_open = HKDF(hashes.SHA256(), 32, None, info).derive(ml.decapsulate(ml_ct) + h_back)
    extra = len(h_ct)
    out(f"- Combined ML-KEM-768 + {hqc_name} key: "
        f"{'matches on both sides' if kek_wrap == kek_open else 'MISMATCH'}; adds "
        f"{extra:,} bytes to each wrapped company key (one per key version, not per record).")
out(f"- Random check: {os.urandom(4).hex()} (proves this ran fresh)")

summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
