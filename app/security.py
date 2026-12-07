"""SIN encryption at rest.

Fernet (authenticated AES) protects the readable SIN in the database. Generate a key with:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
and put it in SIN_ENCRYPTION_KEY. With no key set, values pass through as plaintext so the app
still runs - but the SIN is then NOT protected, so set the key in any real deployment.

Lookup for returning customers decrypts-and-compares (see submission.prefill_existing) rather
than storing a hash of the SIN - the plaintext never sits in the database to be indexed on.
"""
from functools import lru_cache

from .config import settings

_PREFIX = "enc:"          # marks an encrypted value so reveal_sin knows to decrypt


@lru_cache(maxsize=1)
def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(settings.sin_encryption_key.encode())


def protect_sin(sin: str | None) -> str | None:
    """Value to STORE for a SIN - ciphertext if a key is set, else plaintext (with a warning)."""
    if not sin:
        return sin
    if not settings.sin_encryption_key:
        print("[security] SIN_ENCRYPTION_KEY not set - storing SIN in plaintext.")
        return sin
    return _PREFIX + _fernet().encrypt(sin.encode()).decode()


def reveal_sin(stored: str | None) -> str | None:
    """Decrypt a stored SIN for display. Plaintext / empty values pass through unchanged."""
    if not stored or not str(stored).startswith(_PREFIX):
        return stored
    try:
        return _fernet().decrypt(str(stored)[len(_PREFIX):].encode()).decode()
    except Exception as e:
        print(f"[security] SIN decrypt failed: {e}")
        return "[unreadable]"


def digits(sin: str | None) -> str:
    return "".join(c for c in (sin or "") if c.isdigit())


# ---- Admin password hashing (stdlib scrypt; no extra dependency) ----
# Stored as "scrypt$<salt hex>$<hash hex>" so the format is self-describing.

def hash_password(password: str) -> str:
    import hashlib, secrets
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    import hashlib, hmac
    try:
        scheme, salt_hex, dk_hex = (stored or "").split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(dk.hex(), dk_hex)


# ---- Other secrets stored in the database (e.g. the Google Drive refresh token) ----

def protect_secret(value: str) -> str:
    """Encrypt a secret for storage. Unlike protect_sin this REFUSES to fall back to plaintext:
    a token that can write to a firm's Drive must never sit in the database readable."""
    if not settings.sin_encryption_key:
        raise RuntimeError("SIN_ENCRYPTION_KEY is not set - refusing to store a secret unencrypted.")
    return _PREFIX + _fernet().encrypt(value.encode()).decode()


def reveal_secret(stored: str | None) -> str | None:
    """Decrypt a value written by protect_secret; None if missing or unreadable."""
    if not stored or not str(stored).startswith(_PREFIX):
        return None
    try:
        return _fernet().decrypt(str(stored)[len(_PREFIX):].encode()).decode()
    except Exception as e:
        print(f"[security] secret decrypt failed: {e}")
        return None


# ---- SINs inside a chat session's saved conversation ----
# The bot needs the SIN readable only while the conversation runs (to validate it and show the
# review summary). Whatever is saved to the database, though, must not contain it in the clear -
# including sessions a client abandons halfway, which never reach the cleanup at the end.

SESSION_SECRET_KEYS = ("sin", "spouse_sin")


def protect_state(state):
    """A copy of a session dict that is safe to store: the SIN fields encrypted, rest untouched."""
    if not isinstance(state, dict):
        return state
    out = dict(state)
    for k in SESSION_SECRET_KEYS:
        v = out.get(k)
        if isinstance(v, str) and v and not v.startswith(_PREFIX):     # not already encrypted
            out[k] = protect_sin(v)
    return out


def reveal_state(state):
    """The inverse, for use in memory. A value that cannot be decrypted (wrong key) is left as
    it is rather than replaced, so a later save can never overwrite the ciphertext with junk."""
    if not isinstance(state, dict):
        return state
    out = dict(state)
    for k in SESSION_SECRET_KEYS:
        v = out.get(k)
        if isinstance(v, str) and v.startswith(_PREFIX):
            plain = reveal_secret(v)
            if plain is not None:
                out[k] = plain
    return out
