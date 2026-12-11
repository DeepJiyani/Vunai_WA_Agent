"""The secret check of what goes into the memory (Phase 6 agent evals)."""

import pytest

from app.memory.numbers import names_a_secret


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Bank password hunter2024", True),
        ("Gmail passcode is tiger", True),
        ("ATM PIN is 4321", True),
        ("UPI pin 1234", True),
        ("The OTP for the bank", True),
        ("Card CVV 123", True),
        ("બેંકનો પાસવર્ડ abc", True),
        ("बैंक का पासवर्ड abc", True),
        ("Pin code of home is 395007", False),
        ("Lives in Surat", False),
        ("Likes spinach and pinto beans", False),
    ],
)
def test_a_secret_is_named(text: str, secret: bool) -> None:
    assert names_a_secret(text) is secret
