"""Argon2id password hashing and verification using argon2-cffi."""

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

# Explicit OWASP-aligned Argon2id parameters:
# - time_cost=3 iterations
# - memory_cost=65536 KiB (64 MiB)
# - parallelism=4 lanes
# - hash_len=32 bytes, salt_len=16 bytes
_PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Pre-computed dummy hash for constant-work timing-safe rejection when user is unknown.
_DUMMY_HASH = _PASSWORD_HASHER.hash("aegis-timing-dummy-password-!@#")


class PasswordPolicyError(ValueError):
    """Raised when a candidate password violates length or format bounds."""


def validate_password_policy(password: str) -> None:
    """Enforce password length bounds without logging or exposing the secret."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must not exceed {MAX_PASSWORD_LENGTH} characters."
        )


def hash_password(plain_password: str) -> str:
    """Hash a password with Argon2id after policy validation."""
    validate_password_policy(plain_password)
    return _PASSWORD_HASHER.hash(plain_password)


def verify_password(plain_password: str, stored_hash: str) -> tuple[bool, bool]:
    """Verify a password against a stored Argon2id hash.

    Returns (is_valid, needs_rehash). Never raises on mismatch or malformed input.
    """
    if not plain_password or len(plain_password) > MAX_PASSWORD_LENGTH:
        return False, False
    try:
        verified = _PASSWORD_HASHER.verify(stored_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
    if not verified:
        return False, False
    return True, _PASSWORD_HASHER.check_needs_rehash(stored_hash)


def dummy_verify_password(plain_password: str) -> None:
    """Perform a dummy Argon2id check to equalize timing on unknown-email logins."""
    try:
        _PASSWORD_HASHER.verify(_DUMMY_HASH, plain_password[:MAX_PASSWORD_LENGTH] or "x")
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        pass
