import decimal
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0059_product_preparation_configuration"),
        ("kitchen", "0046_direct_purchase_unit_conversion_snapshot"),
    ]

    operations = [
        migrations.AddField(
            model_name="recipeversionitem",
            name="requires_preparation",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="recipeversionitem",
            name="portion_size",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="recipeversionitem",
            name="portion_unit",
            field=models.CharField(default="portion", max_length=20),
        ),
        migrations.AlterField(
            model_name="recipeversionitem",
            name="unit",
            field=models.CharField(help_text="Inventory base unit or prepared portion unit frozen in this recipe version.", max_length=20),
        ),
        migrations.AlterField(
            model_name="recipeversionitem",
            name="tolerance_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, default=None, help_text="Optional maximum absolute variance in the ingredient's recipe unit.", max_digits=10, null=True),
        ),
        migrations.CreateModel(
            name="PreparedIngredientStock",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.DecimalField(decimal_places=3, default=decimal.Decimal("0.000"), max_digits=12)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("department", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="prepared_ingredient_balances", to="inventory.department")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="prepared_stock_balances", to="inventory.product")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("product", "department"), name="unique_prepared_stock_product_department"),
                ],
            },
        ),
    ]
