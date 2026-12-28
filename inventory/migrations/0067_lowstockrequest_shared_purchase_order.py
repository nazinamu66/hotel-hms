from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0066_product_operational_units"),
    ]

    operations = [
        migrations.AlterField(
            model_name="lowstockrequest",
            name="purchase_order",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="source_requests",
                to="inventory.purchaseorder",
            ),
        ),
    ]
