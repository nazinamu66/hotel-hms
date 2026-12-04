from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
import django.db.models.deletion


def migrate_security_employee_links(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    EmployeeProfile = apps.get_model("personnel", "EmployeeProfile")
    Department = apps.get_model("inventory", "Department")
    db = schema_editor.connection.alias
    profile_cache = {}

    def profile_for(user_id, hotel_id):
        key = (user_id, hotel_id)
        if key in profile_cache:
            return profile_cache[key]
        profile = EmployeeProfile.objects.using(db).filter(linked_user_id=user_id).first()
        if profile:
            profile_cache[key] = profile.pk
            return profile.pk

        user = User.objects.using(db).select_related("department").get(pk=user_id)
        department_id = user.department_id
        if department_id:
            department = Department.objects.using(db).filter(pk=department_id).first()
            if not department or department.hotel_id != hotel_id:
                department_id = None

        first_name = (user.first_name or "").strip() or (user.username or "Employee")[:80]
        last_name = (user.last_name or "").strip() or "Not provided"
        hire_date = user.date_joined.date() if hasattr(user.date_joined, "date") else user.date_joined
        role_label = user.get_role_display() if hasattr(user, "get_role_display") else user.role
        profile = EmployeeProfile.objects.using(db).create(
            employee_number=f"EMP-{hotel_id:03d}-SEC-{user.pk:08d}",
            hotel_id=hotel_id,
            department_id=department_id,
            linked_user_id=user.pk,
            first_name=first_name,
            last_name=last_name,
            job_title=(role_label or user.role or "Employee")[:120],
            personal_email=(user.email or "")[:254],
            phone=(user.phone or "")[:30],
            hire_date=hire_date,
            hire_date_needs_verification=True,
            hr_notes=(
                "Created during Security employee identity migration from historical "
                "attendance or exit-pass records. Hire date is provisional and requires HR verification."
            ),
            created_by_id=user.pk,
            updated_by_id=user.pk,
        )
        profile_cache[key] = profile.pk
        return profile.pk

    Attendance = apps.get_model("security", "StaffAttendance")
    ExitPass = apps.get_model("security", "StaffExitPass")
    for record in list(Attendance.objects.using(db).all().order_by("pk")):
        profile_id = profile_for(record.employee_id, record.hotel_id)
        Attendance.objects.using(db).filter(pk=record.pk).update(employee_profile_id=profile_id)
    for record in list(ExitPass.objects.using(db).all().order_by("pk")):
        profile_id = profile_for(record.employee_id, record.hotel_id)
        ExitPass.objects.using(db).filter(pk=record.pk).update(employee_profile_id=profile_id)


def prevent_unsafe_reverse(apps, schema_editor):
    raise IrreversibleError(
        "Security attendance and exit-pass records now reference HR employee identities. "
        "Reversing could detach historical records from employee profiles."
    )


class Migration(migrations.Migration):
    dependencies = [
        ("personnel", "0011_roster_employeeprofile_identity"),
        ("security", "0011_remove_securitydeliveryvisit_department_receipt_note_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="staffattendance",
            name="employee_profile",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="+", to="personnel.employeeprofile",
            ),
        ),
        migrations.AddField(
            model_name="staffexitpass",
            name="employee_profile",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="+", to="personnel.employeeprofile",
            ),
        ),
        migrations.RunPython(migrate_security_employee_links, prevent_unsafe_reverse),
        migrations.RemoveConstraint(
            model_name="staffattendance",
            name="uniq_staff_attendance_employee_day",
        ),
        migrations.RemoveIndex(
            model_name="staffexitpass",
            name="security_st_hotel_i_f605af_idx",
        ),
        migrations.RemoveField(model_name="staffattendance", name="employee"),
        migrations.RemoveField(model_name="staffexitpass", name="employee"),
        migrations.RenameField(
            model_name="staffattendance", old_name="employee_profile", new_name="employee",
        ),
        migrations.RenameField(
            model_name="staffexitpass", old_name="employee_profile", new_name="employee",
        ),
        migrations.AddConstraint(
            model_name="staffattendance",
            constraint=models.UniqueConstraint(
                fields=("hotel", "employee", "work_date"),
                name="uniq_staff_attendance_employee_day",
            ),
        ),
        migrations.AlterField(
            model_name="staffattendance",
            name="employee",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="staff_attendance", to="personnel.employeeprofile",
            ),
        ),
        migrations.AlterField(
            model_name="staffexitpass",
            name="employee",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="staff_exit_passes", to="personnel.employeeprofile",
            ),
        ),
        migrations.AddIndex(
            model_name="staffexitpass",
            index=models.Index(
                fields=["hotel", "employee", "created_at"],
                name="security_st_hotel_i_f605af_idx",
            ),
        ),
    ]
