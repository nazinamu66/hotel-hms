from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("housekeeping", "0016_cleaningreturn_operational_units"),
    ]

    operations = [
        migrations.AddField(
            model_name="staffmaterialcustodyline",
            name="issued_units_per_base_unit",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
    ]
