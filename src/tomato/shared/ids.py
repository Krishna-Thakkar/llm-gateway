"""IDs and API keys."""

import hashlib
import secrets
import uuid

KEY_PREFIX = "tmt_"


def new_trace_id() -> str:
    """A unique ID for one request."""
    return uuid.uuid4().hex


def new_api_key() -> str:
    """A new team key. It is shown once, and only its hash is stored."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    """The form in which a key is stored. A plain hash is enough for a long random key."""
    return hashlib.sha256(key.encode()).hexdigest()
