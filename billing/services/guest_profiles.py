import re
from difflib import SequenceMatcher

from django.core.exceptions import ValidationError


def normalize_guest_phone(value):
    """Normalize CCH guest numbers while retaining international prefixes."""
    raw = (value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        raise ValidationError("A guest phone number is required.")

    if raw.startswith("+"):
        normalized = "+" + digits
    elif raw.startswith("00"):
        normalized = "+" + digits[2:]
    elif digits.startswith("234"):
        normalized = "+" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        normalized = "+234" + digits[1:]
    elif len(digits) == 10:
        normalized = "+234" + digits
    else:
        normalized = "+" + digits

    if len(normalized) < 8 or len(normalized) > 20:
        raise ValidationError("Enter a valid guest phone number, including the country code for international numbers.")
    return normalized


def find_similar_guest_names(*, hotel, first_name, last_name, exclude_guest_id=None, limit=5):
    """Return likely name matches for a soft warning; never blocks same-name guests."""
    from billing.models import Guest

    target = " ".join((first_name or "").casefold().split() + (last_name or "").casefold().split())
    matches = []
    queryset = Guest.objects.filter(hotel=hotel)
    if exclude_guest_id:
        queryset = queryset.exclude(pk=exclude_guest_id)

    for guest in queryset.only("id", "first_name", "last_name").iterator():
        candidate = " ".join(
            (guest.first_name or "").casefold().split()
            + (guest.last_name or "").casefold().split()
        )
        ratio = SequenceMatcher(None, target, candidate).ratio()
        if ratio >= 0.84:
            matches.append((ratio, guest))

    matches.sort(key=lambda item: (-item[0], item[1].last_name.casefold(), item[1].first_name.casefold()))
    return [guest for _ratio, guest in matches[:limit]]
