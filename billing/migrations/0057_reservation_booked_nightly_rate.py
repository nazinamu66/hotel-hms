from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0056_guestdeposittransaction_reservation"),
    ]

    operations = [
        migrations.AddField(
            model_name="reservation",
            name="booked_nightly_rate",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text="Standard category rate agreed when this reservation was created.",
                max_digits=12,
                null=True,
            ),
        ),
    ]
