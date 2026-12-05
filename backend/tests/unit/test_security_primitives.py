import base64
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from app.core import passwords, tokens, totp
from app.core.crypto import Sealer, SealError

pytestmark = pytest.mark.unit

KEY = bytes(range(32))


class TestSealer:
    def test_round_trip(self) -> None:
        s = Sealer(KEY)
        sealed = s.seal(b"secret", "users.totp:t1:u1")
        assert s.open(sealed, "users.totp:t1:u1") == b"secret"

    def test_same_value_seals_differently_each_time(self) -> None:
        s = Sealer(KEY)
        assert s.seal(b"secret", "ctx") != s.seal(b"secret", "ctx")
        assert b"secret" not in s.seal(b"secret", "ctx")

    def test_value_moved_to_another_row_fails(self) -> None:
        s = Sealer(KEY)
        sealed = s.seal(b"secret", "users.totp:t1:u1")
        with pytest.raises(SealError):
            s.open(sealed, "users.totp:t2:u1")

    def test_wrong_key_fails(self) -> None:
        sealed = Sealer(KEY).seal(b"secret", "ctx")
        with pytest.raises(SealError):
            Sealer(bytes(32)).open(sealed, "ctx")

    @pytest.mark.parametrize("position", [0, 5, -1])
    def test_tampering_is_detected(self, position: int) -> None:
        s = Sealer(KEY)
        sealed = bytearray(s.seal(b"secret", "ctx"))
        sealed[position] ^= 0x01
        with pytest.raises(SealError):
            s.open(bytes(sealed), "ctx")

    def test_truncated_value_is_refused(self) -> None:
        with pytest.raises(SealError):
            Sealer(KEY).open(b"\x01short", "ctx")

    def test_key_must_be_32_bytes(self) -> None:
        with pytest.raises(ValueError):
            Sealer(b"too short")


class TestPasswords:
    def test_hash_and_verify(self) -> None:
        h = passwords.hash_password("correct horse battery")
        assert h.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
        assert passwords.verify_password("correct horse battery", h)
        assert not passwords.verify_password("correct horse batterY", h)

    def test_hashes_are_salted(self) -> None:
        assert passwords.hash_password("same password!") != passwords.hash_password(
            "same password!"
        )

    @pytest.mark.parametrize("encoded", ["", "plaintext", "$argon2id$v=19$m=1,t=1,p=1$x$y"])
    def test_garbage_hashes_never_verify(self, encoded: str) -> None:
        assert not passwords.verify_password("anything", encoded)

    def test_current_hashes_do_not_need_rehash(self) -> None:
        assert not passwords.needs_rehash(passwords.hash_password("a fine password"))

    @pytest.mark.parametrize(
        "encoded",
        [
            "$argon2id$v=19$m=4096,t=2,p=1$c2FsdA$aGFzaA",
            "$argon2id$v=19$m=19456,t=1,p=1$c2FsdA$aGFzaA",
            "$2b$12$somebcrypthash",
        ],
    )
    def test_weaker_or_foreign_hashes_need_rehash(self, encoded: str) -> None:
        assert passwords.needs_rehash(encoded)

    def test_dummy_hash_is_a_real_hash(self) -> None:
        assert not passwords.verify_password("guess", passwords.DUMMY_HASH)

    @pytest.mark.parametrize(
        ("password", "reason"),
        [
            ("short1!", "at least 12"),
            ("x" * 129, "at most 128"),
            ("             ", "only spaces"),
            ("Password1234", "too easy"),
            ("aaaaaaaaaaaaaaa", "too easy"),
            ("abababababab", "too easy"),
            ("sam.driver.long", "email"),
        ],
    )
    def test_policy_refusals(self, password: str, reason: str) -> None:
        with pytest.raises(passwords.PasswordPolicyError, match=reason):
            passwords.check_policy(password, email="sam.driver.long@example.com")

    def test_policy_accepts_a_reasonable_passphrase(self) -> None:
        passwords.check_policy("brake chambers on aisle 4", email="sam@example.com")


def b32(ascii_key: str) -> str:
    return base64.b32encode(ascii_key.encode()).decode()


SHA1_KEY = b32("12345678901234567890")
SHA256_KEY = b32("12345678901234567890123456789012")
SHA512_KEY = b32("1234567890123456789012345678901234567890123456789012345678901234")


class TestTotp:
    # RFC 6238 Appendix B test vectors (8 digits).
    @pytest.mark.parametrize(
        ("at", "sha1", "sha256", "sha512"),
        [
            (59, "94287082", "46119246", "90693936"),
            (1111111109, "07081804", "68084774", "25091201"),
            (1111111111, "14050471", "67062674", "99943326"),
            (1234567890, "89005924", "91819424", "93441116"),
            (2000000000, "69279037", "90698825", "38618901"),
            (20000000000, "65353130", "77737706", "47863826"),
        ],
    )
    def test_rfc6238_vectors(self, at: int, sha1: str, sha256: str, sha512: str) -> None:
        step = totp.time_step(at)
        assert totp.code_at_step(SHA1_KEY, step, digits=8, digest="sha1") == sha1
        assert totp.code_at_step(SHA256_KEY, step, digits=8, digest="sha256") == sha256
        assert totp.code_at_step(SHA512_KEY, step, digits=8, digest="sha512") == sha512

    def test_current_code_verifies(self) -> None:
        secret = totp.new_secret()
        code = totp.code_at_step(secret, totp.time_step(1_000_000))
        assert totp.verify(secret, code, at=1_000_000) == totp.time_step(1_000_000)

    @pytest.mark.parametrize("drift", [-30, 30])
    def test_one_step_of_clock_drift_is_allowed(self, drift: int) -> None:
        secret = totp.new_secret()
        code = totp.code_at_step(secret, totp.time_step(1_000_000 + drift))
        assert totp.verify(secret, code, at=1_000_000) is not None

    @pytest.mark.parametrize("drift", [-90, 90])
    def test_old_or_future_codes_are_refused(self, drift: int) -> None:
        secret = totp.new_secret()
        code = totp.code_at_step(secret, totp.time_step(1_000_000 + drift))
        assert totp.verify(secret, code, at=1_000_000) is None

    def test_a_code_cannot_be_used_twice(self) -> None:
        secret = totp.new_secret()
        code = totp.code_at_step(secret, totp.time_step(1_000_000))
        used = totp.verify(secret, code, at=1_000_000)
        assert used is not None
        assert totp.verify(secret, code, at=1_000_000, last_used_step=used) is None

    @pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef", "12 34 5x"])
    def test_malformed_codes_are_refused(self, code: str) -> None:
        assert totp.verify(totp.new_secret(), code, at=1_000_000) is None

    def test_spaces_in_code_are_ignored(self) -> None:
        secret = totp.new_secret()
        code = totp.code_at_step(secret, totp.time_step(1_000_000))
        assert totp.verify(secret, f"{code[:3]} {code[3:]}", at=1_000_000) is not None

    def test_secret_is_160_bits_of_base32(self) -> None:
        secret = totp.new_secret()
        assert len(secret) == 32
        assert base64.b32decode(secret) and len(base64.b32decode(secret)) == 20

    def test_provisioning_uri(self) -> None:
        uri = urlparse(totp.provisioning_uri("ABC", "sam@acme.example.com"))
        assert uri.scheme == "otpauth"
        assert uri.netloc == "totp"
        assert unquote(uri.path) == "/PartTrail:sam@acme.example.com"
        query = parse_qs(uri.query)
        assert query["secret"] == ["ABC"]
        assert query["issuer"] == ["PartTrail"]


class TestTokens:
    def test_tokens_are_long_and_unique(self) -> None:
        made = {tokens.new_token() for _ in range(100)}
        assert len(made) == 100
        assert all(len(t) >= 43 for t in made)

    def test_hash_matches_only_its_token(self) -> None:
        t = tokens.new_token()
        h = tokens.token_hash(t)
        assert len(h) == 32
        assert tokens.matches(t, h)
        assert not tokens.matches(tokens.new_token(), h)
