"""
Local user accounts for MedTriage.

Passwords are stored as salted PBKDF2-HMAC-SHA256 digests, never as a bare
SHA-256 of the password:

    pbkdf2_sha256$<iterations>$<salt-b64>$<digest-b64>

Rows written by older versions (unsalted ``sha256(hex)``) still verify, so
existing accounts keep working, and are transparently re-hashed with PBKDF2 the
next time the user logs in successfully.

This module deliberately does **not** import Streamlit: it has to be importable
(head and test) without a Streamlit runtime. Caching belongs to the caller.

The database location is resolved relative to this file, not the process working
directory, so running the app from a different folder cannot silently create a
second account database. Override with the ``MEDTRIAGE_DB`` environment variable.
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 260_000
SALT_BYTES = 16
MIN_PASSWORD_LENGTH = 8

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "medtriage_users.db"

_CREATE_USERS_TABLE = """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
"""


def db_path() -> Path:
    """Return the account database path (``MEDTRIAGE_DB`` overrides the default)."""
    return Path(os.environ.get("MEDTRIAGE_DB", str(DEFAULT_DB_PATH)))


def get_db() -> sqlite3.Connection:
    """
    Open a new connection to the account database, creating the schema if needed.

    Each call returns a fresh connection that the caller owns and should close
    (``with closing(get_db()) as conn:``). A single shared, cross-thread
    connection used to be handed to every Streamlit session, which serialises
    access at best and corrupts state at worst.
    """
    conn = sqlite3.connect(db_path())
    conn.execute(_CREATE_USERS_TABLE)
    conn.commit()
    return conn


def hash_password(password: str, *, salt: Optional[bytes] = None,
                  iterations: int = PBKDF2_ITERATIONS) -> str:
    """
    Hash a password with PBKDF2-HMAC-SHA256 and a per-user random salt.

    Args:
        password: Plaintext password.
        salt: Optional explicit salt (used by tests); random by default.
        iterations: PBKDF2 iteration count.

    Returns:
        Encoded hash string: ``pbkdf2_sha256$<iterations>$<salt>$<digest>``.
    """
    if salt is None:
        salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f"{PBKDF2_ALGORITHM}${iterations}${salt_b64}${digest_b64}"


def is_legacy_hash(stored_hash: str) -> bool:
    """Return True for the old unsalted ``sha256`` hex format."""
    return bool(re.fullmatch(r"[0-9a-f]{64}", stored_hash or ""))


def verify_password(stored_hash: str, password: str) -> bool:
    """
    Check a password against a stored hash (constant-time comparison).

    Supports both the current PBKDF2 format and the legacy unsalted SHA-256
    format so existing accounts are not locked out.

    Args:
        stored_hash: Value from the ``users.password_hash`` column.
        password: Plaintext password supplied by the user.

    Returns:
        True when the password matches.
    """
    if not stored_hash or password is None:
        return False

    if is_legacy_hash(stored_hash):
        legacy = hashlib.sha256(password.encode("utf-8")).hexdigest()
        return hmac.compare_digest(legacy, stored_hash)

    try:
        algorithm, iterations_text, salt_b64, digest_b64 = stored_hash.split("$")
        if algorithm != PBKDF2_ALGORITHM:
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations_text)
        )
    except (ValueError, TypeError):
        return False

    return hmac.compare_digest(actual, expected)


def validate_email(email: str) -> bool:
    """Lightweight email shape check."""
    return re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email or "") is not None


def signup_user(username: str, email: str, password: str) -> Tuple[bool, str]:
    """
    Create a user account.

    Args:
        username: 3+ characters, letters/numbers/underscore only.
        email: Email address.
        password: At least ``MIN_PASSWORD_LENGTH`` characters.

    Returns:
        (success, message)
    """
    if not username.strip():
        return False, "Username is required."
    if len(username.strip()) < 3:
        return False, "Username must be at least 3 characters."
    if not re.match(r"^[a-zA-Z0-9_]+$", username.strip()):
        return False, "Username can only contain letters, numbers, and underscores."
    if not validate_email(email):
        return False, "Invalid email format."
    if len(password) < MIN_PASSWORD_LENGTH:
        return False, f"Password must be at least {MIN_PASSWORD_LENGTH} characters."

    try:
        with closing(get_db()) as conn:
            conn.execute(
                "INSERT INTO users (username, email, password_hash, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    username.strip(),
                    email.strip(),
                    hash_password(password),
                    datetime.now().isoformat(),
                ),
            )
            conn.commit()
        return True, "Account created successfully! Please log in."
    except sqlite3.IntegrityError:
        return False, "Username or email already exists."


def login_user(username: str, password: str) -> Tuple[bool, str]:
    """
    Authenticate a user.

    On a successful login with a legacy unsalted hash, the stored hash is
    upgraded to PBKDF2 in place.

    Args:
        username: Account username.
        password: Plaintext password.

    Returns:
        (success, email) - the second value is empty on failure.
    """
    with closing(get_db()) as conn:
        row = conn.execute(
            "SELECT username, email, password_hash FROM users WHERE username = ?",
            (username.strip(),),
        ).fetchone()

        if row is None:
            return False, ""

        db_username, email, stored_hash = row
        if not verify_password(stored_hash, password):
            return False, ""

        if is_legacy_hash(stored_hash):
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (hash_password(password), db_username),
            )
            conn.commit()

        return True, email
