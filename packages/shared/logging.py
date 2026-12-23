"""Structured logging utilities with automatic secret redaction."""
import logging
import re
import sys
from typing import Any

_SECRET_PATTERNS = [
    # GitHub personal/OAuth/app tokens
    (re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b"), r"\1_[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{12,}\b"), "github_pat_[REDACTED]"),
    # OpenAI / Groq / Anthropic / E2B / Google API keys
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "sk-[REDACTED]"),
    (re.compile(r"\bgsk_[A-Za-z0-9_-]{16,}\b"), "gsk_[REDACTED]"),
    (re.compile(r"\be2b_[A-Za-z0-9_-]{16,}\b"), "e2b_[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "AIza[REDACTED]"),
    # Bearer / token headers and x-access-token URLs
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{16,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(token\s+)[A-Za-z0-9._\-]{16,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(x-access-token:)[^@\s]+(@)", re.IGNORECASE), r"\1[REDACTED]\2"),
    # MongoDB URI credentials
    (re.compile(r"(mongodb(?:\+srv)?://[^:\s]+:)[^@\s]+(@)"), r"\1[REDACTED]\2"),
    # PEM private key blocks
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[PRIVATE_KEY_REDACTED]",
    ),
]


def redact_secrets(text: str) -> str:
    """Scrub sensitive tokens, credentials, and private keys from text."""
    if not text:
        return text
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def redact_dict(value: Any) -> Any:
    """Recursively redact secrets inside dicts and lists."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [redact_dict(item) for item in value]
    if isinstance(value, dict):
        redacted = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if any(s in key_lower for s in ("secret", "password", "private_key", "api_key", "access_token", "authorization")):
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = redact_dict(v)
        return redacted
    return value


class SecretRedactionFilter(logging.Filter):
    """Logging filter that strips accidental credentials before writing to stdout."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(redact_secrets(str(a)) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = redact_dict(record.args)
        return True


def _resolve_log_level() -> int:
    try:
        from packages.config.settings import get_settings
        level_name = get_settings().LOG_LEVEL
        return getattr(logging, level_name, logging.INFO)
    except Exception:
        return logging.INFO


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger with secret redaction attached."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        handler.addFilter(SecretRedactionFilter())
        logger.addHandler(handler)
        logger.setLevel(_resolve_log_level())
        logger.propagate = False
    return logger
