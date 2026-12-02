from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kitchen", "0044_directpurchase_draft_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="directpurchaseitem",
            name="purchase_quantity",
            field=models.DecimalField(
                blank=True,
                decimal_places=3,
                help_text="Quantity ordered in the supplier purchase unit.",
                max_digits=10,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="directpurchaseitem",
            name="purchase_unit",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name="directpurchaseitem",
            name="purchase_unit_cost",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text="Supplier price per purchase unit.",
                max_digits=12,
                null=True,
            ),
        ),
    ]
