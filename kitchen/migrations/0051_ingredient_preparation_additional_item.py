# Generated for additional ingredient costing in preparation batches.
from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
        ("kitchen", "0050_kitchen_opening_stock"),
    ]

    operations = [
        migrations.CreateModel(
            name="IngredientPreparationAdditionalItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("unit", models.CharField(max_length=30)),
                ("total_cost", models.DecimalField(decimal_places=2, max_digits=14)),
                ("created_at", models.DateTimeField(default=timezone.now)),
                ("ingredient", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="inventory.product")),
                ("preparation_batch", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="additional_ingredients", to="kitchen.ingredientpreparationbatch")),
                ("stock_movement", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="preparation_additional_item", to="inventory.stockmovement")),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.AddConstraint(
            model_name="ingredientpreparationadditionalitem",
            constraint=models.UniqueConstraint(fields=("preparation_batch", "ingredient"), name="unique_additional_ingredient_per_prep"),
        ),
    ]
