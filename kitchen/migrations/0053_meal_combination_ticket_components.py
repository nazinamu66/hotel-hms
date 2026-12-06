# Sale-time component snapshots for fixed meal combinations.
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0061_stockcorrection_reversal"),
        ("kitchen", "0052_meal_combination_configuration"),
    ]

    operations = [
        migrations.AlterField(
            model_name="kitchenticketitem",
            name="fulfillment_source",
            field=models.CharField(
                choices=[
                    ("PRECOOKED", "Precooked"),
                    ("MADE_TO_ORDER", "Fresh made-to-order"),
                    ("COMBINATION", "Meal combination"),
                ],
                default="PRECOOKED",
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="MealCombinationTicketComponent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.DecimalField(decimal_places=3, max_digits=14)),
                ("unit_cost", models.DecimalField(decimal_places=6, max_digits=18)),
                ("total_cost", models.DecimalField(decimal_places=6, max_digits=18)),
                ("component_product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="meal_combination_ticket_usages", to="inventory.product")),
                ("stock_movement", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="meal_combination_ticket_component", to="inventory.stockmovement")),
                ("ticket_item", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="combination_components", to="kitchen.kitchenticketitem")),
            ],
            options={"ordering": ["pk"]},
        ),
        migrations.AddConstraint(
            model_name="mealcombinationticketcomponent",
            constraint=models.CheckConstraint(condition=models.Q(("quantity__gt", 0)), name="meal_combo_ticket_qty_positive"),
        ),
    ]
