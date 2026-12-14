from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_ph = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2)

COMMON = {
    "password", "password1", "password123", "123456789", "1234567890", "qwerty123", "letmein123",
    "welcome123", "iloveyou12", "admin12345", "passw0rd123", "qwertyuiop", "abc1234567",
}


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(hashed: str | None, pw: str) -> bool:
    if not hashed:
        # constant-ish time dummy verify to reduce user enumeration timing
        try:
            _ph.verify(_DUMMY, pw)
        except Exception:  # noqa: BLE001
            pass
        return False
    try:
        return _ph.verify(hashed, pw)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_problems(pw: str, email: str | None = None) -> list[str]:
    problems = []
    if len(pw) < 10:
        problems.append("Password must be at least 10 characters.")
    if len(pw) > 256:
        problems.append("Password is too long.")
    if pw.lower() in COMMON:
        problems.append("Password is too common.")
    if email and pw.lower() == email.lower():
        problems.append("Password must not equal your email.")
    if pw.isdigit() or pw.isalpha():
        problems.append("Password must mix letters with numbers or symbols.")
    return problems


_DUMMY = _ph.hash("dummy-password-for-timing")
