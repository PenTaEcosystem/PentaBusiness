"""Phone number normalization and cross-channel search variants (VN/KH/E.164)."""

from __future__ import annotations

import re

E164_PATTERN = re.compile(r"^\+[1-9]\d{6,14}$")


def normalize_phone(raw: str | None, default_cc: str = "84") -> str | None:
    """Normalize a phone string into E.164 when possible, or stripped digits (>=7)."""
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-.()]+", "", raw.strip())
    if not cleaned:
        return None

    has_plus = cleaned.startswith("+")
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return None

    cc = re.sub(r"\D", "", default_cc) or "84"

    if has_plus:
        return f"+{digits}" if 8 <= len(digits) <= 15 else None

    if digits.startswith("00"):
        intl = digits[2:]
        return f"+{intl}" if 8 <= len(intl) <= 15 else None

    if digits.startswith("0") and 8 <= len(digits) <= 11:
        return f"+{cc}{digits[1:]}"

    if (digits.startswith("84") or digits.startswith("855")) and 10 <= len(digits) <= 12:
        return f"+{digits}"

    if len(digits) >= 7:
        return digits
    return None


def is_valid_e164(phone: str | None) -> bool:
    """True when `phone` matches strict E.164 (+country_code + digits)."""
    return bool(phone and E164_PATTERN.fullmatch(phone.strip()))


def phone_variants(raw: str | None, default_cc: str = "84") -> list[str]:
    """Return deduplicated search variants (raw, E.164, bare digits, local 0...)."""
    if not raw or not raw.strip():
        return []

    variants: list[str] = []
    cc = re.sub(r"\D", "", default_cc) or "84"

    def add(val: str | None) -> None:
        if val and val not in variants:
            variants.append(val)

    trimmed = raw.strip()
    add(trimmed)

    compact = re.sub(r"[\s\-.()]+", "", trimmed)
    add(compact)

    norm = normalize_phone(trimmed, default_cc=cc)
    add(norm)

    if norm and norm.startswith("+"):
        bare = norm[1:]
        add(bare)
        for prefix in dict.fromkeys((cc, "84", "855")):
            if bare.startswith(prefix) and len(bare) > len(prefix) + 5:
                add("0" + bare[len(prefix) :])

    return variants
