import os
import uuid

import pytest

from app.core.crypto import Sealer, SealError
from app.core.keyring import MemoryKeyStore, TenantCipher
from app.core.pqc import (
    KEM_CT_BYTES,
    WRAP_V1_MLKEM768,
    WRAP_V2_MLKEM1024,
    AuditSigner,
    AuditVerifier,
    HybridSignature,
    KeyWrapError,
    KeyWrapper,
    LocalRootKey,
)

pytestmark = pytest.mark.unit

ROOT = bytes(range(32))
KEM_SEED = bytes(range(64))
T1, T2 = uuid.uuid4(), uuid.uuid4()


def wrapper(root: bytes = ROOT, seed: bytes = KEM_SEED) -> KeyWrapper:
    return KeyWrapper(LocalRootKey(root), seed)


def cipher(**kwargs: object) -> TenantCipher:
    return TenantCipher(wrapper(), Sealer(ROOT), **kwargs)  # type: ignore[arg-type]


class TestKeyWrapper:
    def test_round_trip(self) -> None:
        w = wrapper()
        dek = w.new_data_key()
        assert w.unwrap(w.wrap(dek, T1, 1), T1, 1) == dek

    def test_new_keys_use_ml_kem_1024(self) -> None:
        w = wrapper()
        dek = w.new_data_key()
        wrapped = w.wrap(dek, T1, 1)
        assert wrapped[0] == WRAP_V2_MLKEM1024
        # 1 format byte + 12 root nonce + 1568 ML-KEM-1024 ciphertext + 12 + 32 key + 2 tags
        assert len(wrapped) == 1 + 12 + KEM_CT_BYTES[WRAP_V2_MLKEM1024] + 12 + 32 + 16 + 16
        assert dek not in wrapped

    def test_keys_wrapped_with_ml_kem_768_still_open(self) -> None:
        w = wrapper()
        dek = w.new_data_key()
        old = w.wrap(dek, T1, 1, fmt=WRAP_V1_MLKEM768)
        assert old[0] == WRAP_V1_MLKEM768
        assert len(old) == 1 + 12 + KEM_CT_BYTES[WRAP_V1_MLKEM768] + 12 + 32 + 16 + 16
        assert w.unwrap(old, T1, 1) == dek

    def test_format_byte_cannot_be_swapped(self) -> None:
        w = wrapper()
        wrapped = bytearray(w.wrap(w.new_data_key(), T1, 1))
        wrapped[0] = WRAP_V1_MLKEM768
        with pytest.raises(KeyWrapError):
            w.unwrap(bytes(wrapped), T1, 1)

    def test_unknown_format_is_refused(self) -> None:
        with pytest.raises(KeyWrapError, match="unknown"):
            wrapper().unwrap(b"\x09" + bytes(100), T1, 1)

    def test_wrapping_twice_gives_different_bytes(self) -> None:
        w = wrapper()
        dek = w.new_data_key()
        assert w.wrap(dek, T1, 1) != w.wrap(dek, T1, 1)

    def test_key_wrapped_for_one_company_does_not_open_for_another(self) -> None:
        w = wrapper()
        wrapped = w.wrap(w.new_data_key(), T1, 1)
        with pytest.raises(KeyWrapError):
            w.unwrap(wrapped, T2, 1)

    def test_key_version_is_bound(self) -> None:
        w = wrapper()
        wrapped = w.wrap(w.new_data_key(), T1, 1)
        with pytest.raises(KeyWrapError):
            w.unwrap(wrapped, T1, 2)

    def test_root_key_alone_is_not_enough(self) -> None:
        wrapped = wrapper().wrap(os.urandom(32), T1, 1)
        with pytest.raises(KeyWrapError, match="post-quantum"):
            wrapper(seed=bytes(64)).unwrap(wrapped, T1, 1)

    def test_ml_kem_key_alone_is_not_enough(self) -> None:
        wrapped = wrapper().wrap(os.urandom(32), T1, 1)
        with pytest.raises(KeyWrapError, match="root"):
            wrapper(root=bytes(32)).unwrap(wrapped, T1, 1)

    @pytest.mark.parametrize("position", [0, 1, 40, 600, -1])
    def test_tampering_is_detected(self, position: int) -> None:
        w = wrapper()
        wrapped = bytearray(w.wrap(w.new_data_key(), T1, 1))
        wrapped[position] ^= 0x01
        with pytest.raises(KeyWrapError):
            w.unwrap(bytes(wrapped), T1, 1)

    def test_wrapped_key_too_short_inside_is_refused(self) -> None:
        # A blob that passes the root layer but is too short to hold an ML-KEM ciphertext.
        root = LocalRootKey(ROOT)
        inner = root.encrypt(b"tiny", f"parttrail/tenant-dek/v2/{T1}/1")
        with pytest.raises(KeyWrapError, match="damaged"):
            wrapper().unwrap(b"\x02" + inner, T1, 1)

    @pytest.mark.parametrize(("root", "seed"), [(b"short", KEM_SEED), (ROOT, b"short")])
    def test_bad_key_material_is_refused(self, root: bytes, seed: bytes) -> None:
        with pytest.raises(ValueError):
            KeyWrapper(LocalRootKey(root), seed)

    def test_data_key_must_be_32_bytes(self) -> None:
        with pytest.raises(ValueError):
            wrapper().wrap(b"short", T1, 1)


class TestTenantCipher:
    def test_first_use_creates_key_version_1(self) -> None:
        store = MemoryKeyStore()
        sealed = cipher().seal(store, T1, b"secret", "users.totp")
        assert store.latest(T1) is not None
        assert store.latest(T1)[0] == 1  # type: ignore[index]
        assert sealed[0] == 2

    def test_round_trip(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        sealed = c.seal(store, T1, b"secret", "users.totp")
        assert c.open(store, T1, sealed, "users.totp") == b"secret"

    def test_each_company_has_its_own_key(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        c.seal(store, T1, b"a", "x")
        c.seal(store, T2, b"b", "x")
        assert store.get(T1, 1) != store.get(T2, 1)

    def test_value_copied_to_another_company_does_not_open(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        sealed = c.seal(store, T1, b"secret", "ctx")
        c.seal(store, T2, b"other", "ctx")
        with pytest.raises(SealError):
            c.open(store, T2, sealed, "ctx")

    def test_value_moved_to_another_field_does_not_open(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        sealed = c.seal(store, T1, b"secret", "users.totp:u1")
        with pytest.raises(SealError):
            c.open(store, T1, sealed, "users.totp:u2")

    def test_header_cannot_be_altered(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        sealed = bytearray(c.seal(store, T1, b"secret", "ctx"))
        c.rotate(store, T1)
        sealed[4] = 2  # claim key version 2
        with pytest.raises(SealError):
            c.open(store, T1, bytes(sealed), "ctx")

    def test_rotation_keeps_old_values_readable_and_flags_them(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        old = c.seal(store, T1, b"secret", "ctx")
        assert not c.needs_reseal(store, T1, old)
        assert c.rotate(store, T1) == 2
        new = c.seal(store, T1, b"secret", "ctx")
        assert new[1:5] == (2).to_bytes(4, "big")
        assert c.open(store, T1, old, "ctx") == b"secret"
        assert c.needs_reseal(store, T1, old)
        assert not c.needs_reseal(store, T1, new)

    def test_day3_values_still_open_and_need_reseal(self) -> None:
        store, c = MemoryKeyStore(), cipher()
        legacy = Sealer(ROOT).seal(b"old secret", "users.totp")
        assert c.open(store, T1, legacy, "users.totp") == b"old secret"
        assert c.needs_reseal(store, T1, legacy)

    def test_missing_key_version_is_an_error(self) -> None:
        sealed = cipher().seal(MemoryKeyStore(), T1, b"secret", "ctx")
        with pytest.raises(SealError, match="not found"):
            cipher().open(MemoryKeyStore(), T1, sealed, "ctx")

    def test_keys_are_cached_after_first_unwrap(self) -> None:
        store = MemoryKeyStore()
        writer = cipher()
        sealed = writer.seal(store, T1, b"secret", "ctx")
        reader = cipher()
        assert reader.open(store, T1, sealed, "ctx") == b"secret"
        store.keys.clear()  # the cache now answers without the store
        assert reader.open(store, T1, sealed, "ctx") == b"secret"

    def test_cache_expires(self) -> None:
        store = MemoryKeyStore()
        sealed = cipher().seal(store, T1, b"secret", "ctx")
        reader = cipher(cache_seconds=0)
        reader.open(store, T1, sealed, "ctx")
        store.keys.clear()
        with pytest.raises(SealError):
            reader.open(store, T1, sealed, "ctx")

    @pytest.mark.parametrize("value", [b"", b"\x09junk", b"\x02\x00\x00\x00\x01short"])
    def test_garbage_is_refused(self, value: bytes) -> None:
        with pytest.raises(SealError):
            cipher().open(MemoryKeyStore(), T1, value, "ctx")


class BrokenStore(MemoryKeyStore):
    """A store that silently drops writes, as a failing database might."""

    def add(self, tenant_id: uuid.UUID, version: int, wrapped: bytes) -> bool:
        return False


class TestKeyStoreEdgeCases:
    def test_store_that_cannot_save_a_key_is_an_error(self) -> None:
        with pytest.raises(SealError, match="could not create"):
            cipher().seal(BrokenStore(), T1, b"secret", "ctx")

    def test_losing_a_race_to_create_a_key_uses_the_winners_key(self) -> None:
        store = MemoryKeyStore()
        first, second = cipher(), cipher()
        sealed = first.seal(store, T1, b"secret", "ctx")
        # The second process tries to add version 1 too; the store refuses the duplicate.
        assert not store.add(T1, 1, b"other")
        assert second.rotate(store, T1) == 2
        assert second.open(store, T1, sealed, "ctx") == b"secret"

    def test_duplicate_version_is_not_cached(self) -> None:
        store = MemoryKeyStore()
        c = cipher()
        c.seal(store, T1, b"x", "ctx")
        racing = MemoryKeyStore(dict(store.keys))
        loser = cipher()
        # latest() says nothing exists yet, so the loser picks version 1, which already exists.
        racing.latest = lambda tenant_id: None  # type: ignore[method-assign]
        assert loser.rotate(racing, T1) == 1
        assert loser._cached(T1, 1) is None  # noqa: SLF001 - checking it kept no wrong key


class TestAuditSigner:
    def test_sign_and_verify(self) -> None:
        signer = AuditSigner(bytes(32))
        sig = signer.sign(b"checkpoint")
        assert len(sig.ml_dsa) == 3309  # ML-DSA-65 signature size
        assert len(sig.ed25519) == 64
        assert signer.verifier.verify(b"checkpoint", sig)

    def test_changed_message_fails(self) -> None:
        signer = AuditSigner(bytes(32))
        assert not signer.verifier.verify(b"checkpoinT", signer.sign(b"checkpoint"))

    @pytest.mark.parametrize("which", ["ml_dsa", "ed25519"])
    def test_both_signatures_must_be_valid(self, which: str) -> None:
        signer = AuditSigner(bytes(32))
        sig = signer.sign(b"checkpoint")
        other = AuditSigner(bytes([1]) * 32).sign(b"checkpoint")
        mixed = HybridSignature(
            ml_dsa=other.ml_dsa if which == "ml_dsa" else sig.ml_dsa,
            ed25519=other.ed25519 if which == "ed25519" else sig.ed25519,
        )
        assert not signer.verifier.verify(b"checkpoint", mixed)

    def test_same_seed_gives_same_public_keys(self) -> None:
        a, b = AuditSigner(bytes(32)), AuditSigner(bytes(32))
        assert a.verifier.key_id == b.verifier.key_id
        assert a.verifier.key_id != AuditSigner(bytes([7]) * 32).verifier.key_id

    def test_verifier_needs_only_public_keys(self) -> None:
        signer = AuditSigner(bytes(32))
        public = AuditVerifier(signer.verifier.ml_dsa_public, signer.verifier.ed25519_public)
        assert public.verify(b"m", signer.sign(b"m"))

    def test_seed_must_be_32_bytes(self) -> None:
        with pytest.raises(ValueError):
            AuditSigner(b"short")
