import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from decimal import Decimal


class Migration(migrations.Migration):
    dependencies = [
        ("accounting", "0029_remove_bankstatementline_bank_statement_one_amount_side_and_more"),
        ("inventory", "0059_product_preparation_configuration"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="StockCorrection",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("reference", models.CharField(max_length=100, unique=True)),
                ("system_quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("counted_quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("variance_quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("unit_cost", models.DecimalField(decimal_places=4, max_digits=12)),
                ("variance_value", models.DecimalField(decimal_places=2, max_digits=14)),
                ("reason", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("department", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_corrections", to="inventory.department")),
                ("journal_entry", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="stock_correction", to="accounting.journalentry")),
                ("movement", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="stock_correction", to="inventory.stockmovement")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_corrections", to="inventory.product")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_corrections_created", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
    ]
