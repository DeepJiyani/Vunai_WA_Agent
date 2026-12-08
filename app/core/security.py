"""Security and cryptographic verification utilities."""

import hashlib
import hmac


def verify_meta_signature(
    payload: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Verify incoming Meta WhatsApp webhook payload using HMAC-SHA256.

    Meta sends the signature in the header:
    X-Hub-Signature-256: sha256={hash}

    Args:
        payload: The raw HTTP request body bytes.
        signature_header: The value of the X-Hub-Signature-256 header.
        app_secret: The Meta App Secret configured for your app.

    Returns:
        bool: True if signature is valid, False otherwise.
    """
    if not app_secret or not signature_header:
        return False

    parts = signature_header.split("=", 1)
    if len(parts) != 2 or parts[0].strip().lower() != "sha256":
        return False

    provided_signature = parts[1].strip()
    expected_signature = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=payload,
        digestmod=hashlib.sha256,
    ).hexdigest()

    # Use constant-time comparison to prevent timing attacks
    return hmac.compare_digest(expected_signature, provided_signature)


def admin_key_matches(provided: str | None, expected: str) -> bool:
    """Constant-time check of an X-Admin-Key value. No configured key matches nothing."""
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def generate_meta_signature(payload: bytes, app_secret: str) -> str:
    """Generate a valid Meta webhook signature header value (used for tests).

    Args:
        payload: The raw payload bytes.
        app_secret: The Meta App Secret.

    Returns:
        str: Formatted as 'sha256={hex_digest}'
    """
    digest = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=payload,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"
