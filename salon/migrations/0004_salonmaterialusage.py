import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0062_prepared_housekeeping_supply_requests"),
        ("salon", "0003_salonorder_shift"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SalonMaterialUsage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.DecimalField(decimal_places=3, max_digits=12)),
                ("total_cost", models.DecimalField(decimal_places=2, max_digits=14)),
                ("notes", models.CharField(blank=True, max_length=250)),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("order_item", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="material_usages", to="salon.salonorderitem")),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="salon_material_usages", to="inventory.product")),
                ("recorded_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="salon_material_usages_recorded", to=settings.AUTH_USER_MODEL)),
                ("stock_movement", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="salon_material_usage", to="inventory.stockmovement")),
            ],
            options={"ordering": ["recorded_at", "pk"]},
        ),
        migrations.AddConstraint(
            model_name="salonmaterialusage",
            constraint=models.UniqueConstraint(fields=("order_item", "product"), name="uniq_salon_order_item_material"),
        ),
        migrations.AddConstraint(
            model_name="salonmaterialusage",
            constraint=models.CheckConstraint(condition=models.Q(("quantity__gt", 0)), name="salon_material_usage_qty_positive"),
        ),
        migrations.AddConstraint(
            model_name="salonmaterialusage",
            constraint=models.CheckConstraint(condition=models.Q(("total_cost__gte", 0)), name="salon_material_usage_cost_nonnegative"),
        ),
    ]
