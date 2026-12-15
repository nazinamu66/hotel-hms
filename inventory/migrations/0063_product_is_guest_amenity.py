from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0062_prepared_housekeeping_supply_requests"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="is_guest_amenity",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Classify this item as a guest-room amenity placed in rooms by "
                    "Housekeeping, rather than a cleaning material."
                ),
            ),
        ),
    ]
