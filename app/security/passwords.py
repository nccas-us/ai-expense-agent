"""Password policy and hashing (ADR-020).

Argon2id via argon2-cffi with its default (RFC 9106 low-memory) parameters. Hashes are PHC
strings carrying their own parameters, so raising the cost later only needs `needs_rehash`.
The policy follows NIST SP 800-63B: a minimum length and no composition rules."""

import re

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.domain.errors import InvalidInput

MIN_PASSWORD_LENGTH = 12
# Long enough for passphrases and password managers; bounded so hashing cost stays bounded.
MAX_PASSWORD_LENGTH = 128

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")
_hasher = PasswordHasher()
# Verified against when no account matches, so an unknown email costs as much as a wrong
# password and response time doesn't reveal which emails exist.
_DUMMY_HASH = _hasher.hash("timing-equalizer-not-a-real-password")


def normalize_email(email: str) -> str:
    """Trimmed and lower-cased. Raises InvalidInput (field `email`) for malformed input."""
    normalized = email.strip().lower()
    if len(normalized) > 254 or not _EMAIL.match(normalized):
        raise InvalidInput("Enter a valid email address.", details={"field": "email"})
    return normalized


def check_password_policy(password: str, *, email: str | None = None) -> None:
    """Raises InvalidInput (field `password`); the message never repeats the password."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise InvalidInput(
            f"Use at least {MIN_PASSWORD_LENGTH} characters.", details={"field": "password"}
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise InvalidInput(
            f"Use at most {MAX_PASSWORD_LENGTH} characters.", details={"field": "password"}
        )
    if len(set(password)) < 4:
        raise InvalidInput("Use a less repetitive password.", details={"field": "password"})
    if email is not None and password.strip().lower() == email.strip().lower():
        raise InvalidInput("Don't use your email as the password.", details={"field": "password"})


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant work whether or not there is a hash to check."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)
