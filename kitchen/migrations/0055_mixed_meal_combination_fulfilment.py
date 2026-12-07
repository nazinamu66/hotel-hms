# Mixed prepared/fresh meal-combination fulfilment.
from django.db import migrations, models
import django.db.models.deletion


def preserve_existing_prepared_components(apps, schema_editor):
    Component = apps.get_model("kitchen", "MealCombinationTicketComponent")
    for component in Component.objects.all().iterator():
        component.prepared_quantity = component.quantity
        component.fresh_quantity = 0
        component.source = "PRECOOKED"
        component.save(update_fields=["prepared_quantity", "fresh_quantity", "source"])


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0054_meal_combination_fifo_cost_allocations"),
    ]

    operations = [
        migrations.AddField(
            model_name="kitchenticketitem",
            name="parent_combination_item",
            field=models.ForeignKey(
                blank=True,
                help_text="Parent combo ticket line when this fresh-made item fulfils one combo component.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="fresh_combination_components",
                to="kitchen.kitchenticketitem",
            ),
        ),
        migrations.AddField(
            model_name="mealcombinationticketcomponent",
            name="prepared_quantity",
            field=models.DecimalField(decimal_places=3, default=0, max_digits=14),
        ),
        migrations.AddField(
            model_name="mealcombinationticketcomponent",
            name="fresh_quantity",
            field=models.DecimalField(decimal_places=3, default=0, max_digits=14),
        ),
        migrations.AddField(
            model_name="mealcombinationticketcomponent",
            name="source",
            field=models.CharField(
                choices=[
                    ("PRECOOKED", "Prepared Kitchen stock"),
                    ("FRESH", "Fresh made-to-order"),
                    ("MIXED", "Prepared and fresh"),
                ],
                default="PRECOOKED",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="mealcombinationticketcomponent",
            name="fresh_ticket_item",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="meal_combination_component_snapshot",
                to="kitchen.kitchenticketitem",
            ),
        ),
        migrations.AlterField(
            model_name="mealcombinationticketcomponent",
            name="stock_movement",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="meal_combination_ticket_component",
                to="inventory.stockmovement",
            ),
        ),
        migrations.AlterField(
            model_name="mealcombinationticketcomponent",
            name="unit_cost",
            field=models.DecimalField(decimal_places=6, default=0, max_digits=18),
        ),
        migrations.AlterField(
            model_name="mealcombinationticketcomponent",
            name="total_cost",
            field=models.DecimalField(decimal_places=6, default=0, max_digits=18),
        ),
        migrations.RunPython(preserve_existing_prepared_components, migrations.RunPython.noop),
    ]
