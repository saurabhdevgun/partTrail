"""Password hashing (Argon2id) and the password policy."""

from __future__ import annotations

import os
import re

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

# OWASP 2024 minimum for Argon2id: 19 MiB memory, 2 iterations, 1 lane.
MEMORY_KIB = 19 * 1024
ITERATIONS = 2
LANES = 1
HASH_BYTES = 32
SALT_BYTES = 16

MIN_LENGTH = 12
MAX_LENGTH = 128

# A short list of passwords that pass the length rule but are guessed first.
COMMON_PASSWORDS = frozenset(
    {
        "password1234",
        "password12345",
        "123456789012",
        "qwertyuiop12",
        "iloveyou1234",
        "letmein12345",
        "welcome12345",
        "trustno11234",
        "administrator",
        "passwordpassword",
        "qwertyqwerty",
        "abcdefghijkl",
        "111111111111",
        "000000000000",
    }
)

_PARAMS_RE = re.compile(r"^\$argon2id\$v=19\$m=(\d+),t=(\d+),p=(\d+)\$")


class PasswordPolicyError(ValueError):
    pass


def check_policy(password: str, email: str = "") -> None:
    """Raise PasswordPolicyError with a plain-English reason if the password is not allowed."""
    if len(password) < MIN_LENGTH:
        raise PasswordPolicyError(f"Use at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        raise PasswordPolicyError(f"Use at most {MAX_LENGTH} characters.")
    if not password.strip():
        raise PasswordPolicyError("The password cannot be only spaces.")
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS or len(set(lowered)) < 4:
        raise PasswordPolicyError("That password is too easy to guess.")
    local_part = email.split("@", 1)[0].lower()
    if local_part and (lowered == email.lower() or lowered == local_part):
        raise PasswordPolicyError("The password cannot be your email address.")


def _kdf(salt: bytes) -> Argon2id:
    return Argon2id(
        salt=salt, length=HASH_BYTES, iterations=ITERATIONS, lanes=LANES, memory_cost=MEMORY_KIB
    )


def hash_password(password: str) -> str:
    return _kdf(os.urandom(SALT_BYTES)).derive_phc_encoded(password.encode())


def verify_password(password: str, encoded: str) -> bool:
    try:
        Argon2id.verify_phc_encoded(password.encode(), encoded)
    except (InvalidKey, ValueError):
        return False
    return True


def needs_rehash(encoded: str) -> bool:
    """True when a stored hash uses weaker settings than today's, so login can upgrade it."""
    match = _PARAMS_RE.match(encoded)
    if not match:
        return True
    memory, iterations, lanes = (int(g) for g in match.groups())
    return memory < MEMORY_KIB or iterations < ITERATIONS or lanes < LANES


# Verified against when the email is unknown, so a wrong email takes as long as a wrong password.
DUMMY_HASH = hash_password("dummy-password-for-timing")
