# Generated for the structured employee separation clearance register.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("personnel", "0011_roster_employeeprofile_identity"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="EmployeeSeparationClearanceItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("category", models.CharField(default="OTHER", max_length=40)),
                ("description", models.CharField(max_length=250)),
                ("quantity", models.DecimalField(decimal_places=3, default=1, max_digits=12)),
                ("unit", models.CharField(blank=True, max_length=40)),
                ("status", models.CharField(choices=[("OUTSTANDING", "Outstanding"), ("RETURNED", "Returned"), ("NOT_RETURNED", "Not returned"), ("WRITTEN_OFF", "Written off"), ("NOT_APPLICABLE", "Not applicable")], default="OUTSTANDING", max_length=20)),
                ("source_type", models.CharField(blank=True, max_length=60)),
                ("source_id", models.CharField(blank=True, max_length=80)),
                ("source_snapshot", models.JSONField(blank=True, default=dict)),
                ("manually_added", models.BooleanField(default=False)),
                ("resolution_note", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("added_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="separation_items_added", to=settings.AUTH_USER_MODEL)),
                ("clearance", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="items", to="personnel.employeeseparationclearance")),
                ("updated_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="separation_items_updated", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["status", "category", "description", "pk"]},
        ),
        migrations.AddConstraint(
            model_name="employeeseparationclearanceitem",
            constraint=models.UniqueConstraint(condition=~models.Q(source_id=""), fields=("clearance", "source_type", "source_id"), name="uniq_sep_clearance_source_item"),
        ),
        migrations.AddIndex(
            model_name="employeeseparationclearanceitem",
            index=models.Index(fields=["clearance", "status"], name="pers_sep_item_status"),
        ),
    ]
