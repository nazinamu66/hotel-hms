from django.db import migrations, models
import django.db.models.deletion
from django.conf import settings
from django.utils import timezone
from decimal import Decimal


def preserve_legacy_prepared_balances(apps, schema_editor):
    Balance = apps.get_model("kitchen", "PreparedIngredientStock")
    for row in Balance.objects.all().iterator():
        row.legacy_quantity = row.quantity
        row.quantity = Decimal("0.000")
        row.save(update_fields=["legacy_quantity", "quantity"])


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0047_prepared_ingredient_stock"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.AddField(
            model_name="preparedingredientstock",
            name="legacy_quantity",
            field=models.DecimalField(decimal_places=3, default=Decimal("0.000"), max_digits=12),
        ),
        migrations.RunPython(preserve_legacy_prepared_balances, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="ingredientpreparationbatch", name="usable_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name="ingredientpreparationbatch", name="waste_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name="ingredientpreparationbatch", name="portion_size",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.CreateModel(
            name="PreparedIngredientCostLayer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity_received", models.DecimalField(decimal_places=3, max_digits=12)),
                ("quantity_remaining", models.DecimalField(decimal_places=3, max_digits=12)),
                ("unit_cost", models.DecimalField(decimal_places=4, max_digits=14)),
                ("received_at", models.DateTimeField(default=timezone.now)),
                ("department", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="prepared_portion_cost_layers", to="inventory.department")),
                ("preparation_batch", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="portion_cost_layers", to="kitchen.ingredientpreparationbatch")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="prepared_portion_cost_layers", to="inventory.product")),
            ],
            options={"ordering": ["received_at", "id"]},
        ),
        migrations.AddIndex(
            model_name="preparedingredientcostlayer",
            index=models.Index(fields=["product", "department", "received_at"], name="prep_portion_fifo_idx"),
        ),
        migrations.CreateModel(
            name="PreparedIngredientMovement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("movement_type", models.CharField(choices=[("IN", "Prepared"), ("OUT", "Consumed")], max_length=3)),
                ("quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("reference", models.CharField(db_index=True, max_length=100)),
                ("created_at", models.DateTimeField(default=timezone.now)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
                ("department", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="prepared_portion_movements", to="inventory.department")),
                ("preparation_batch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="portion_movements", to="kitchen.ingredientpreparationbatch")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="prepared_portion_movements", to="inventory.product")),
            ],
        ),
    ]
