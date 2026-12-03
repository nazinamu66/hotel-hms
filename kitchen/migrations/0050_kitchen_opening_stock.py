from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone
import decimal


class Migration(migrations.Migration):
    dependencies = [
        ("accounting", "0001_initial"),
        ("inventory", "0001_initial"),
        ("kitchen", "0049_prepared_pos_reservations"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="preparedingredientcostlayer",
            name="preparation_batch",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="portion_cost_layers", to="kitchen.ingredientpreparationbatch",
            ),
        ),
        migrations.CreateModel(
            name="KitchenOpeningStockBatch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("opening_date", models.DateField()),
                ("reference", models.CharField(max_length=100, unique=True)),
                ("total_value", models.DecimalField(decimal_places=2, default=decimal.Decimal("0.00"), max_digits=14)),
                ("posted_at", models.DateTimeField(default=timezone.now)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="kitchen_opening_batches_created", to=settings.AUTH_USER_MODEL)),
                ("department", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="kitchen_opening_stock", to="inventory.department")),
                ("journal_entry", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="kitchen_opening_stock", to="accounting.journalentry")),
            ],
            options={"ordering": ["-posted_at", "-pk"]},
        ),
        migrations.CreateModel(
            name="KitchenOpeningStockLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("line_type", models.CharField(choices=[("BULK", "Bulk ingredient"), ("PREPARED", "Prepared portions"), ("FOOD", "Prepared food")], max_length=12)),
                ("quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("unit_cost", models.DecimalField(decimal_places=4, max_digits=14)),
                ("total_value", models.DecimalField(decimal_places=2, max_digits=14)),
                ("batch", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="lines", to="kitchen.kitchenopeningstockbatch")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="kitchen_opening_lines", to="inventory.product")),
            ],
            options={"ordering": ["product__name", "line_type"]},
        ),
        migrations.AddField(
            model_name="preparedingredientcostlayer",
            name="opening_batch",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="prepared_cost_layers", to="kitchen.kitchenopeningstockbatch"),
        ),
        migrations.AddField(
            model_name="preparedingredientmovement",
            name="opening_batch",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="prepared_movements", to="kitchen.kitchenopeningstockbatch"),
        ),
        migrations.AddConstraint(
            model_name="kitchenopeningstockline",
            constraint=models.UniqueConstraint(fields=("batch", "product", "line_type"), name="unique_kitchen_opening_line"),
        ),
    ]
