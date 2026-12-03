from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
import django.db.models.deletion


EMPLOYEE_ROLES = {
    "MANAGER", "ACCOUNTANT", "FRONTDESK", "RESTAURANT", "STORE",
    "KITCHEN", "MAINTENANCE", "HOUSEKEEPING", "LAUNDRY", "GYM",
    "SALON", "BOUTIQUE", "SECURITY", "HR",
}


def import_existing_hotel_users(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    EmployeeProfile = apps.get_model("personnel", "EmployeeProfile")
    EmployeeEmploymentHistory = apps.get_model("personnel", "EmployeeEmploymentHistory")
    db = schema_editor.connection.alias

    users = User.objects.using(db).filter(role__in=EMPLOYEE_ROLES).select_related(
        "hotel", "department",
    ).order_by("pk")

    for user in users.iterator():
        hotel_id = user.hotel_id or (
            user.department.hotel_id if user.department_id else None
        )
        if not hotel_id:
            continue

        department_id = user.department_id
        if department_id and user.department.hotel_id != hotel_id:
            department_id = None

        if EmployeeProfile.objects.using(db).filter(linked_user_id=user.pk).exists():
            continue

        first_name = (user.first_name or "").strip()
        last_name = (user.last_name or "").strip()
        name_needs_review = not first_name or not last_name
        if not first_name:
            first_name = (user.username or "Employee")[:80]
        if not last_name:
            last_name = "Not provided"

        role_label = user.get_role_display() if hasattr(user, "get_role_display") else user.role
        hire_date = user.date_joined.date() if hasattr(user.date_joined, "date") else user.date_joined
        notes = (
            "Imported from an existing HMS login account. "
            "The hire date was provisionally copied from User.date_joined and requires HR verification."
        )
        if name_needs_review:
            notes += " One or more name fields were unavailable and require HR verification."

        employee_number = f"EMP-{hotel_id:03d}-{user.pk:08d}"
        profile = EmployeeProfile.objects.using(db).create(
            employee_number=employee_number,
            hotel_id=hotel_id,
            department_id=department_id,
            linked_user_id=user.pk,
            first_name=first_name,
            last_name=last_name,
            personal_email=(user.email or "")[:254],
            phone=(user.phone or "")[:30],
            job_title=(role_label or user.role or "Employee")[:120],
            hire_date=hire_date,
            hire_date_needs_verification=True,
            hr_notes=notes,
            created_by_id=user.pk,
            updated_by_id=user.pk,
        )
        EmployeeEmploymentHistory.objects.using(db).create(
            employee_id=profile.pk,
            event_type="HIRED",
            effective_date=hire_date,
            previous_values={},
            new_values={
                "hotel": {"id": hotel_id},
                "department": {"id": department_id},
                "job_title": profile.job_title,
                "hire_date": hire_date.isoformat(),
            },
            reason=(
                "Imported from an existing HMS login. User.date_joined was used as a "
                "provisional hire date; HR verification is required."
            ),
            recorded_by_id=user.pk,
        )


def prevent_unsafe_reverse(apps, schema_editor):
    raise IrreversibleError(
        "Imported employee records may have been reviewed or edited by HR; "
        "reversing this migration could destroy employee data."
    )


class Migration(migrations.Migration):
    dependencies = [
        ("personnel", "0009_weeklyroster_rest_days_per_employee"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="employeeprofile",
            name="department",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="employee_profiles",
                to="inventory.department",
            ),
        ),
        migrations.AddField(
            model_name="employeeprofile",
            name="hire_date_needs_verification",
            field=models.BooleanField(
                default=False,
                help_text="The imported hire date is provisional and requires HR verification.",
            ),
        ),
        migrations.RunPython(import_existing_hotel_users, prevent_unsafe_reverse),
    ]
