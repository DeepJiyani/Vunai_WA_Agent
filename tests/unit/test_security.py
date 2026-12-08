"""Unit tests for security, signature verification, and sensitive data redaction."""

import logging

from app.core.logging import RedactingFilter
from app.core.security import generate_meta_signature, verify_meta_signature


def test_valid_meta_signature_verification() -> None:
    """Ensure a correctly computed signature passes verification."""
    payload = b'{"object": "whatsapp_business_account", "entry": []}'
    app_secret = "super_secret_test_key_123"

    signature_header = generate_meta_signature(payload, app_secret)
    assert signature_header.startswith("sha256=")

    assert verify_meta_signature(payload, signature_header, app_secret) is True


def test_tampered_payload_rejection() -> None:
    """Ensure modified payload fails signature verification."""
    payload = b'{"object": "whatsapp_business_account"}'
    tampered = b'{"object": "tampered_data"}'
    app_secret = "super_secret_test_key_123"

    signature_header = generate_meta_signature(payload, app_secret)
    assert verify_meta_signature(tampered, signature_header, app_secret) is False


def test_invalid_signature_header_formats() -> None:
    """Ensure malformed signature headers are rejected."""
    payload = b'{"test": 1}'
    app_secret = "secret"

    assert verify_meta_signature(payload, None, app_secret) is False
    assert verify_meta_signature(payload, "", app_secret) is False
    assert verify_meta_signature(payload, "invalid_format", app_secret) is False
    assert verify_meta_signature(payload, "md5=12345", app_secret) is False
    assert verify_meta_signature(payload, "sha256=wrongdigest", app_secret) is False


def test_logging_redaction_filter() -> None:
    """Ensure sensitive tokens and keys are masked by the redacting filter."""
    redacting_filter = RedactingFilter()
    sample_msg = (
        "Calling OpenAI with key: sk-proj-1234567890abcdef123456 "
        "and Bearer eyJhbGciOiJIUzI1NiJ9.test"
    )
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="test.py",
        lineno=1,
        msg=sample_msg,
        args=(),
        exc_info=None,
    )
    redacting_filter.filter(record)

    assert "sk-proj" not in record.msg
    assert "[REDACTED_KEY]" in record.msg
    assert "eyJhbGci" not in record.msg
    assert "Bearer [REDACTED]" in record.msg

    # Verify Anthropic sk-ant- and NVIDIA nvapi- keys are redacted
    anthropic_msg = (
        "x-api-key: 'sk-ant-api03-secretvalue1234567890' and nvapi-abcdef1234567890123456"
    )
    redacted = RedactingFilter.redact(anthropic_msg)
    assert "sk-ant-" not in redacted
    assert "nvapi-" not in redacted
    assert "[REDACTED]" in redacted
    assert "[REDACTED_KEY]" in redacted
