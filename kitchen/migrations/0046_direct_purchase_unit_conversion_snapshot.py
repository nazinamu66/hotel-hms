from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kitchen", "0045_direct_purchase_purchase_units"),
    ]

    operations = [
        migrations.AddField(
            model_name="directpurchaseitem",
            name="purchase_unit_multiplier",
            field=models.DecimalField(
                decimal_places=4,
                default=Decimal("1.0000"),
                help_text="Inventory base units represented by one supplier purchase unit, snapshotted when ordered.",
                max_digits=12,
            ),
        ),
    ]
