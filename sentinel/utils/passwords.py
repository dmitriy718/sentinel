"""One password policy shared by bootstrap, administration, and settings."""

from __future__ import annotations

from dataclasses import asdict, dataclass

MIN_PASSWORD_CHARACTERS = 12
MAX_PASSWORD_BYTES = 72
PASSWORD_SYMBOLS = frozenset(r"""!@#$%^&*()_+-=[]{};:'"\|,.<>/?""")


@dataclass(frozen=True)
class PasswordPolicyResult:
    valid: bool
    min_length: bool
    within_max_bytes: bool
    has_uppercase: bool
    has_lowercase: bool
    has_number: bool
    has_symbol: bool
    has_no_whitespace: bool

    def as_dict(self) -> dict[str, bool]:
        return asdict(self)


def validate_password_policy(password: str) -> PasswordPolicyResult:
    """Evaluate a password without hashing it or retaining derived material."""
    try:
        byte_length = len(password.encode("utf-8"))
    except UnicodeEncodeError:
        byte_length = MAX_PASSWORD_BYTES + 1
    checks = {
        "min_length": len(password) >= MIN_PASSWORD_CHARACTERS,
        "within_max_bytes": byte_length <= MAX_PASSWORD_BYTES,
        "has_uppercase": any(char.isupper() for char in password),
        "has_lowercase": any(char.islower() for char in password),
        "has_number": any(char.isdigit() for char in password),
        "has_symbol": any(char in PASSWORD_SYMBOLS for char in password),
        "has_no_whitespace": not any(char.isspace() for char in password),
    }
    return PasswordPolicyResult(valid=all(checks.values()), **checks)


def password_policy_message(result: PasswordPolicyResult) -> str:
    """Return a stable, non-secret-bearing description of failed rules."""
    failures: list[str] = []
    if not result.min_length:
        failures.append(f"at least {MIN_PASSWORD_CHARACTERS} characters")
    if not result.within_max_bytes:
        failures.append(f"at most {MAX_PASSWORD_BYTES} UTF-8 bytes")
    if not result.has_uppercase:
        failures.append("at least 1 uppercase letter")
    if not result.has_lowercase:
        failures.append("at least 1 lowercase letter")
    if not result.has_number:
        failures.append("at least 1 number")
    if not result.has_symbol:
        failures.append("at least 1 supported symbol")
    if not result.has_no_whitespace:
        failures.append("no whitespace")
    return "Password must contain: " + ", ".join(failures)
