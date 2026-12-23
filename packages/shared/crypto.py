"""Authenticated encryption helpers for stored credentials at rest with safe key rotation."""
import base64
import hashlib
import hmac
from typing import List

from cryptography.fernet import Fernet, InvalidToken
from packages.config.settings import get_settings
from packages.shared.errors import SecurityBlockError

_ENC_PREFIX = "enc:v1:"


def _derive_hkdf_fernet_key(secret: str) -> bytes:
    prk = hmac.new(
        b"aegiscode-token-encryption-salt-v1",
        secret.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    okm = hmac.new(prk, b"aegiscode-fernet-v1\x01", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(okm)


def _normalize_to_fernet_key(raw_value: str) -> bytes:
    val = raw_value.strip()
    if val.startswith("hkdf:"):
        return _derive_hkdf_fernet_key(val[5:])
    raw_bytes = val.encode("utf-8")
    try:
        Fernet(raw_bytes)
        return raw_bytes
    except Exception:
        digest = hashlib.sha256(raw_bytes).digest()
        return base64.urlsafe_b64encode(digest)


def _derive_fernet_key() -> bytes:
    settings = get_settings()
    if settings.ENCRYPTION_KEY and settings.ENCRYPTION_KEY.strip():
        return _normalize_to_fernet_key(settings.ENCRYPTION_KEY)
    return _derive_hkdf_fernet_key(settings.SECRET_KEY)


def _candidate_fernet_keys() -> List[bytes]:
    """Return ordered list of Fernet keys: active primary first, then rotation fallbacks."""
    settings = get_settings()
    keys: List[bytes] = [_derive_fernet_key()]

    fallback_sources: List[str] = []
    if settings.ENCRYPTION_KEY_PREVIOUS and settings.ENCRYPTION_KEY_PREVIOUS.strip():
        fallback_sources.append(settings.ENCRYPTION_KEY_PREVIOUS.strip())
    if settings.ENCRYPTION_FALLBACK_KEYS and settings.ENCRYPTION_FALLBACK_KEYS.strip():
        fallback_sources.extend(
            item.strip() for item in settings.ENCRYPTION_FALLBACK_KEYS.split(",") if item.strip()
        )
    # If ENCRYPTION_KEY is configured, also keep HKDF(SECRET_KEY) as an automatic migration fallback
    if settings.ENCRYPTION_KEY and settings.ENCRYPTION_KEY.strip() and settings.SECRET_KEY:
        hkdf_key = _derive_hkdf_fernet_key(settings.SECRET_KEY)
        if hkdf_key not in keys:
            keys.append(hkdf_key)

    for src in fallback_sources:
        candidate = _normalize_to_fernet_key(src)
        if candidate not in keys:
            keys.append(candidate)
    return keys


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a sensitive credential string for database persistence."""
    if not plaintext:
        return plaintext
    if plaintext.startswith(_ENC_PREFIX):
        return plaintext
    fernet = Fernet(_derive_fernet_key())
    token = fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a stored credential string; supports key rotation and legacy plaintext."""
    if not ciphertext:
        return ciphertext
    if not ciphertext.startswith(_ENC_PREFIX):
        # Legacy plaintext value stored prior to encryption rollout
        return ciphertext
    payload = ciphertext[len(_ENC_PREFIX):].encode("utf-8")
    for key in _candidate_fernet_keys():
        try:
            return Fernet(key).decrypt(payload).decode("utf-8")
        except InvalidToken:
            continue
    raise SecurityBlockError("Failed to decrypt stored credential (invalid key or tampered ciphertext).")


def needs_reencryption(ciphertext: str) -> bool:
    """Return True if stored credential is plaintext or encrypted under a non-primary key."""
    if not ciphertext:
        return False
    if not ciphertext.startswith(_ENC_PREFIX):
        return True
    payload = ciphertext[len(_ENC_PREFIX):].encode("utf-8")
    try:
        Fernet(_derive_fernet_key()).decrypt(payload)
        return False
    except InvalidToken:
        return True
