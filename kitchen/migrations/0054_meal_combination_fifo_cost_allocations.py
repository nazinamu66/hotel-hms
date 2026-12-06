# Preserve exact FIFO cost allocations for combination components.
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0061_stockcorrection_reversal"),
        ("kitchen", "0053_meal_combination_ticket_components"),
    ]

    operations = [
        migrations.CreateModel(
            name="MealCombinationTicketCostAllocation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.DecimalField(decimal_places=3, max_digits=14)),
                ("unit_cost", models.DecimalField(decimal_places=4, max_digits=12)),
                ("total_cost", models.DecimalField(decimal_places=6, max_digits=18)),
                ("component_snapshot", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="cost_allocations", to="kitchen.mealcombinationticketcomponent")),
                ("original_cost_layer", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="meal_combination_refund_allocations", to="inventory.stockcostlayer")),
            ],
            options={"ordering": ["pk"]},
        ),
        migrations.AddConstraint(
            model_name="mealcombinationticketcostallocation",
            constraint=models.CheckConstraint(condition=models.Q(("quantity__gt", 0)), name="meal_combo_fifo_qty_positive"),
        ),
    ]
