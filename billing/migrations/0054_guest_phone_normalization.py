import re

from django.db import migrations, models


def normalize_phone(value):
    raw = (value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    if raw.startswith("+"):
        return "+" + digits
    if raw.startswith("00"):
        return "+" + digits[2:]
    if digits.startswith("234"):
        return "+" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return "+234" + digits[1:]
    if len(digits) == 10:
        return "+234" + digits
    return "+" + digits


def backfill_normalized_guest_phones(apps, schema_editor):
    Guest = apps.get_model("billing", "Guest")
    for guest in Guest.objects.exclude(phone="").iterator():
        normalized = normalize_phone(guest.phone)
        if normalized:
            Guest.objects.filter(pk=guest.pk).update(phone_normalized=normalized)


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0053_pos_charge_correction_request"),
    ]

    operations = [
        migrations.AddField(
            model_name="guest",
            name="phone_normalized",
            field=models.CharField(
                blank=True,
                db_index=True,
                help_text="Normalized phone number used for duplicate prevention.",
                max_length=20,
            ),
        ),
        migrations.RunPython(
            backfill_normalized_guest_phones,
            migrations.RunPython.noop,
        ),
    ]
