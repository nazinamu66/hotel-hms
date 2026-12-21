# Generated for staff-level Housekeeping material custody.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("housekeeping", "0013_cleaningassignmentreassignment"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(name="StaffMaterialCustody", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("status", models.CharField(choices=[("PENDING", "Awaiting Staff Acceptance"), ("ACCEPTED", "Accepted"), ("CANCELLED", "Cancelled")], db_index=True, default="PENDING", max_length=12)),
            ("notes", models.TextField(blank=True)), ("created_at", models.DateTimeField(auto_now_add=True)),
            ("accepted_at", models.DateTimeField(blank=True, null=True)), ("cancelled_at", models.DateTimeField(blank=True, null=True)),
            ("accepted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="housekeeping_staff_custodies_accepted", to=settings.AUTH_USER_MODEL)),
            ("cancelled_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="housekeeping_staff_custodies_cancelled", to=settings.AUTH_USER_MODEL)),
            ("hotel", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="housekeeping_staff_custodies", to="inventory.hotel")),
            ("issued_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="housekeeping_staff_custodies_issued", to=settings.AUTH_USER_MODEL)),
            ("staff", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="housekeeping_material_custodies_received", to=settings.AUTH_USER_MODEL)),
        ], options={"ordering": ("-created_at", "-id")}),
        migrations.CreateModel(name="StaffMaterialCustodyLine", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("quantity", models.DecimalField(decimal_places=3, max_digits=12)),
            ("custody", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="lines", to="housekeeping.staffmaterialcustody")),
            ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="housekeeping_staff_custody_lines", to="inventory.product")),
        ], options={"ordering": ("product__name", "id")}),
        migrations.CreateModel(name="StaffMaterialCustodyReturn", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("quantity", models.DecimalField(decimal_places=3, max_digits=12)),
            ("status", models.CharField(choices=[("PENDING", "Pending Confirmation"), ("CONFIRMED", "Confirmed"), ("REJECTED", "Rejected")], db_index=True, default="PENDING", max_length=12)),
            ("recorded_at", models.DateTimeField(auto_now_add=True)), ("confirmed_at", models.DateTimeField(blank=True, null=True)),
            ("notes", models.TextField(blank=True)),
            ("confirmed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="housekeeping_staff_material_returns_confirmed", to=settings.AUTH_USER_MODEL)),
            ("line", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="returns", to="housekeeping.staffmaterialcustodyline")),
            ("returned_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="housekeeping_staff_material_returns", to=settings.AUTH_USER_MODEL)),
        ], options={"ordering": ("recorded_at", "id")}),
        migrations.AddField(model_name="cleaningmaterialusage", name="staff_custody_line", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="usages", to="housekeeping.staffmaterialcustodyline")),
        migrations.AddIndex(model_name="staffmaterialcustody", index=models.Index(fields=["hotel", "staff", "status"], name="hk_staff_custody_idx")),
        migrations.AddIndex(model_name="staffmaterialcustodyreturn", index=models.Index(fields=["line", "status"], name="hk_staff_return_status_idx")),
        migrations.AddConstraint(model_name="staffmaterialcustodyline", constraint=models.UniqueConstraint(fields=("custody", "product"), name="hk_staff_custody_product_uniq")),
    ]
