from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("housekeeping", "0015_operational_unit_audit"),
    ]

    operations = [
        migrations.AddField(
            model_name="cleaningmaterialreturn",
            name="entered_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="cleaningmaterialreturn",
            name="entered_unit",
            field=models.CharField(blank=True, max_length=20),
        ),
    ]
