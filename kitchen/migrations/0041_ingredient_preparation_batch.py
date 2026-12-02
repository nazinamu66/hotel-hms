import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
import django.utils.timezone
from decimal import Decimal


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0040_staff_food_production"),
        ("inventory", "0058_alter_hotelfeature_feature"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="IngredientPreparationBatch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("input_quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("usable_quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("waste_quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("portion_size", models.DecimalField(decimal_places=3, help_text="Portion size expressed in the ingredient's inventory base unit.", max_digits=12)),
                ("portion_count", models.PositiveIntegerField(default=0)),
                ("total_cost", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=14)),
                ("output_unit_cost", models.DecimalField(decimal_places=4, default=Decimal("0.0000"), max_digits=14)),
                ("notes", models.TextField(blank=True)),
                ("is_completed", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("department", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="ingredient_preparation_batches", to="inventory.department")),
                ("input_movement", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="ingredient_preparation_input", to="inventory.stockmovement")),
                ("output_movement", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="ingredient_preparation_output", to="inventory.stockmovement")),
                ("prepared_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="ingredient_preparation_batches", to=settings.AUTH_USER_MODEL)),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="preparation_batches", to="inventory.product")),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "indexes": [
                    models.Index(fields=["department", "product", "created_at"], name="kitchen_ing_dept_product_idx"),
                ],
            },
        ),
    ]
