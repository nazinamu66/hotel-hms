import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0052_company_invoice_group_reservations"),
        ("restaurant", "0027_pos_food_fulfillment_quantities"),
        ("rooms", "0013_roomcategory_hotel"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="POSChargeCorrectionRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("destination_type", models.CharField(choices=[("ROOM", "Another room"), ("WALKIN", "Walk-in")], max_length=10)),
                ("reason", models.TextField()),
                ("status", models.CharField(choices=[("PENDING", "Pending review"), ("APPROVED", "Approved"), ("REJECTED", "Rejected"), ("COMPLETED", "Completed")], default="PENDING", max_length=12)),
                ("requested_at", models.DateTimeField(auto_now_add=True)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("rejection_reason", models.TextField(blank=True)),
                ("executed_at", models.DateTimeField(blank=True, null=True)),
                ("destination_room", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="pos_charge_correction_requests", to="rooms.room")),
                ("executed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="pos_charge_corrections_executed", to=settings.AUTH_USER_MODEL)),
                ("from_folio", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pos_corrections_from", to="billing.folio")),
                ("original_charge", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pos_correction_requests", to="billing.charge")),
                ("pos_order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="charge_correction_requests", to="restaurant.posorder")),
                ("requested_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pos_charge_corrections_requested", to=settings.AUTH_USER_MODEL)),
                ("reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="pos_charge_corrections_reviewed", to=settings.AUTH_USER_MODEL)),
                ("to_folio", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="pos_corrections_to", to="billing.folio")),
            ],
            options={"ordering": ["-requested_at", "-id"]},
        ),
    ]