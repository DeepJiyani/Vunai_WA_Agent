"""Masked forms of a phone number, an email address and a username, for pages and
messages: enough to recognise one's own, not enough to learn someone else's."""

DOT = "•"  # •


def mask_phone(phone: str | None) -> str:
    """``919876543812`` -> ``+91 98•••••812``."""
    digits = "".join(ch for ch in phone or "" if ch.isdigit())
    if len(digits) < 8:
        return DOT * 6
    country, rest = (digits[:2], digits[2:]) if len(digits) > 10 else ("", digits)
    shown = f"{rest[:2]}{DOT * (len(rest) - 5)}{rest[-3:]}"
    return f"+{country} {shown}" if country else shown


def mask_email(address: str) -> str:
    """``ravi.shah@gmail.com`` -> ``r•••@gmail.com``."""
    local, at, domain = address.partition("@")
    if not at or not local or not domain:
        return DOT * 6
    return f"{local[0]}{DOT * 3}@{domain}"


def mask_username(name: str) -> str:
    """A login name: an address is masked as one, anything else keeps two characters."""
    if "@" in name:
        return mask_email(name)
    if len(name) <= 2:
        return DOT * 3
    return f"{name[0]}{DOT * 3}{name[-1]}"
