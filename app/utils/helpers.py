"""Shared helper utilities for string sanitation and formatting."""

import re


def sanitize_phone_number(phone: str) -> str:
    """Normalize phone number to international E.164 digits without symbols.

    Example:
        "+1 (555) 123-4567" -> "15551234567"
    """
    return re.sub(r"[^\d]", "", phone)


def mask_secret(secret: str, visible_suffix: int = 4) -> str:
    """Mask a secret or key, showing only the final visible characters.

    Example:
        "sk-proj-1234567890abcdef" -> "****************cdef"
    """
    if not secret:
        return "[NOT SET]"
    if len(secret) <= visible_suffix:
        return "*" * len(secret)
    masked_length = len(secret) - visible_suffix
    return ("*" * masked_length) + secret[-visible_suffix:]
