import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0053_pos_charge_correction_request"),
    ]

    operations = [
        migrations.AddField(
            model_name="poschargecorrectionrequest",
            name="destination_charge",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pos_correction_destinations",
                to="billing.charge",
            ),
        ),
    ]
