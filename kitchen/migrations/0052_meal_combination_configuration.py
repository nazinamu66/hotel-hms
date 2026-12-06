# Meal combination configuration: fixed one-portion components.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0051_ingredient_preparation_additional_item"),
        ("inventory", "0061_stockcorrection_reversal"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MealCombination",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="created_meal_combinations", to=settings.AUTH_USER_MODEL)),
                ("product", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="meal_combination", to="inventory.product")),
            ],
            options={"ordering": ["product__name"]},
        ),
        migrations.CreateModel(
            name="MealCombinationComponent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("display_order", models.PositiveSmallIntegerField(default=0)),
                ("combination", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="components", to="kitchen.mealcombination")),
                ("component_product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="used_in_meal_combinations", to="inventory.product")),
            ],
            options={"ordering": ["display_order", "component_product__name"]},
        ),
        migrations.AddConstraint(
            model_name="mealcombinationcomponent",
            constraint=models.UniqueConstraint(fields=("combination", "component_product"), name="unique_meal_combo_component"),
        ),
    ]
