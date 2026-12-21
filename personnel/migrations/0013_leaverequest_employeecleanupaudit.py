# Two-stage leave management and safe employee cleanup audit.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("personnel", "0012_employeeseparationclearanceitem"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
            ]
    operations = [
        migrations.CreateModel(
            name="LeaveRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("leave_type", models.CharField(choices=[("ANNUAL", "Annual leave"), ("SICK", "Sick leave"), ("CASUAL", "Casual leave"), ("MATERNITY", "Maternity leave"), ("PATERNITY", "Paternity leave"), ("COMPASSIONATE", "Compassionate leave"), ("UNPAID", "Unpaid leave"), ("OTHER", "Other")], default="ANNUAL", max_length=20)),
                ("start_date", models.DateField()),
                ("end_date", models.DateField()),
                ("reason", models.TextField()),
                ("status", models.CharField(choices=[("SUBMITTED", "Awaiting HR Head review"), ("HR_APPROVED", "Awaiting Director / Admin"), ("APPROVED", "Approved"), ("HR_REJECTED", "Rejected by HR Head"), ("FINAL_REJECTED", "Rejected by Director / Admin"), ("CANCELLED", "Cancelled")], db_index=True, default="SUBMITTED", max_length=20)),
                ("submitted_at", models.DateTimeField(auto_now_add=True)),
                ("hr_reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("hr_review_note", models.TextField(blank=True)),
                ("final_reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("final_review_note", models.TextField(blank=True)),
                ("actual_return_date", models.DateField(blank=True, null=True)),
                ("returned_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("employee", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="leave_requests", to="personnel.employeeprofile")),
                ("hotel", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="employee_leave_requests", to="inventory.hotel")),
                ("submitted_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="leave_requests_submitted", to=settings.AUTH_USER_MODEL)),
                ("hr_reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="leave_requests_hr_reviewed", to=settings.AUTH_USER_MODEL)),
                ("final_reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="leave_requests_final_reviewed", to=settings.AUTH_USER_MODEL)),
                ("returned_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="leave_returns_recorded", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-submitted_at", "-pk"]},
        ),
        migrations.AddIndex(model_name="leaverequest", index=models.Index(fields=["hotel", "status", "start_date"], name="pers_leave_hotel_status")),
        migrations.CreateModel(
            name="EmployeeCleanupAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("employee_number", models.CharField(max_length=32)),
                ("employee_name", models.CharField(max_length=250)),
                ("hotel_name", models.CharField(max_length=160)),
                ("department_name", models.CharField(blank=True, max_length=160)),
                ("reason", models.TextField()),
                ("deleted_at", models.DateTimeField(auto_now_add=True)),
                ("deleted_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="employee_cleanup_events", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-deleted_at", "-pk"]},
        ),
    ]
