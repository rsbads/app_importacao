import re


def normalize_phone(raw: str | None) -> str:
    """Strip non-digits and normalize Brazilian phone numbers to 55 + DDD + number."""
    if not raw:
        return ""
    digits = re.sub(r"\D", "", str(raw))
    if not digits:
        return ""
    digits = digits.lstrip("0")
    if len(digits) in (10, 11) and not digits.startswith("55"):
        digits = f"55{digits}"
    return digits


def format_bitrix_phone(raw: str | None) -> str:
    """Format phone as 55DD9xxxx-xxxx (or 55DDxxxx-xxxx for 12-digit landlines)."""
    digits = normalize_phone(raw)
    if not digits:
        return ""
    if digits.startswith("55") and len(digits) == 13:
        return f"{digits[:9]}-{digits[9:]}"
    if digits.startswith("55") and len(digits) == 12:
        return f"{digits[:8]}-{digits[8:]}"
    return digits


def phone_search_variants(raw: str | None) -> list[str]:
    """Generate phone variants (formatted, +digits, digits-only, without 55) for Bitrix24 lookup."""
    digits = normalize_phone(raw)
    if not digits:
        return []
    formatted = format_bitrix_phone(digits)
    variants = [formatted, f"+{digits}"]
    if digits not in variants:
        variants.append(digits)
    if digits.startswith("55") and len(digits) in (12, 13):
        local = digits[2:]
        if local not in variants:
            variants.append(local)
    return variants
