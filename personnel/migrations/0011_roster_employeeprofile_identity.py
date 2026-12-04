from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
import django.db.models.deletion


def migrate_roster_employee_links(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    EmployeeProfile = apps.get_model("personnel", "EmployeeProfile")
    RosterAssignment = apps.get_model("personnel", "RosterAssignment")
    RosterReconciliation = apps.get_model("personnel", "RosterReconciliation")
    db = schema_editor.connection.alias

    profiles_by_user = {}

    def profile_for(user_id, hotel_id=None, department_id=None):
        if not user_id:
            return None
        if user_id in profiles_by_user:
            return profiles_by_user[user_id]

        profile = EmployeeProfile.objects.using(db).filter(linked_user_id=user_id).first()
        if profile:
            profiles_by_user[user_id] = profile.pk
            return profile.pk

        user = User.objects.using(db).select_related("hotel", "department").get(pk=user_id)
        resolved_hotel_id = user.hotel_id or (
            user.department.hotel_id if user.department_id else None
        ) or hotel_id
        if not resolved_hotel_id:
            raise RuntimeError(
                f"Cannot migrate roster employee User {user_id}: no hotel can be determined."
            )

        resolved_department_id = user.department_id
        if resolved_department_id:
            if user.department.hotel_id != resolved_hotel_id:
                resolved_department_id = None
        elif department_id:
            Department = apps.get_model("inventory", "Department")
            department = Department.objects.using(db).filter(
                pk=department_id, hotel_id=resolved_hotel_id,
            ).first()
            resolved_department_id = department.pk if department else None

        first_name = (user.first_name or "").strip() or (user.username or "Employee")[:80]
        last_name = (user.last_name or "").strip() or "Not provided"
        hire_date = user.date_joined.date() if hasattr(user.date_joined, "date") else user.date_joined
        role_label = user.get_role_display() if hasattr(user, "get_role_display") else user.role
        employee_number = f"EMP-{resolved_hotel_id:03d}-{user.pk:08d}"
        profile = EmployeeProfile.objects.using(db).create(
            employee_number=employee_number,
            hotel_id=resolved_hotel_id,
            department_id=resolved_department_id,
            linked_user_id=user.pk,
            first_name=first_name,
            last_name=last_name,
            personal_email=(user.email or "")[:254],
            phone=(user.phone or "")[:30],
            job_title=(role_label or user.role or "Employee")[:120],
            hire_date=hire_date,
            hire_date_needs_verification=True,
            hr_notes=(
                "Created during roster identity migration because a historical roster or "
                "reconciliation referenced this HMS login. Hire date copied provisionally "
                "from User.date_joined; HR verification is required."
            ),
            created_by_id=user.pk,
            updated_by_id=user.pk,
        )
        profiles_by_user[user_id] = profile.pk
        return profile.pk

    assignments = list(
        RosterAssignment.objects.using(db).select_related("roster").order_by("pk")
    )
    for assignment in assignments:
        profile_id = profile_for(
            assignment.employee_id,
            hotel_id=assignment.roster.hotel_id,
            department_id=assignment.roster.department_id,
        )
        RosterAssignment.objects.using(db).filter(pk=assignment.pk).update(
            employee_profile_id=profile_id,
        )

    reconciliations = list(
        RosterReconciliation.objects.using(db).select_related(
            "attendance", "roster_assignment__roster",
        ).order_by("pk")
    )
    for reconciliation in reconciliations:
        employee_profile_id = profile_for(
            reconciliation.employee_id,
            hotel_id=reconciliation.hotel_id,
            department_id=reconciliation.roster_assignment.roster.department_id,
        )
        covered_profile_id = profile_for(
            reconciliation.covered_employee_id,
            hotel_id=reconciliation.hotel_id,
            department_id=None,
        ) if reconciliation.covered_employee_id else None
        RosterReconciliation.objects.using(db).filter(pk=reconciliation.pk).update(
            employee_profile_id=employee_profile_id,
            covered_employee_profile_id=covered_profile_id,
        )


def prevent_unsafe_reverse(apps, schema_editor):
    raise IrreversibleError(
        "Roster employee identities have been migrated to HR records. "
        "Reversing could detach roster history from employee records."
    )


class Migration(migrations.Migration):
    dependencies = [
        ("personnel", "0010_employeeprofile_optional_department_and_user_import"),
        ("security", "0011_remove_securitydeliveryvisit_department_receipt_note_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="rosterassignment",
            name="employee_profile",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="personnel.employeeprofile",
            ),
        ),
        migrations.AddField(
            model_name="rosterreconciliation",
            name="employee_profile",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="personnel.employeeprofile",
            ),
        ),
        migrations.AddField(
            model_name="rosterreconciliation",
            name="covered_employee_profile",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="personnel.employeeprofile",
            ),
        ),
        migrations.RunPython(migrate_roster_employee_links, prevent_unsafe_reverse),
        # Remove the legacy-field unique constraint before dropping its User FK.
        # SQLite rebuilds the table during RemoveField and otherwise tries to
        # recreate the constraint against a column that no longer exists.
        migrations.RemoveConstraint(
            model_name="rosterassignment",
            name="uniq_roster_employee_workday",
        ),
        migrations.RemoveField(
            model_name="rosterassignment",
            name="employee",
        ),
        migrations.RemoveField(
            model_name="rosterreconciliation",
            name="employee",
        ),
        migrations.RemoveField(
            model_name="rosterreconciliation",
            name="covered_employee",
        ),
        migrations.RenameField(
            model_name="rosterassignment",
            old_name="employee_profile",
            new_name="employee",
        ),
        migrations.RenameField(
            model_name="rosterreconciliation",
            old_name="employee_profile",
            new_name="employee",
        ),
        migrations.RenameField(
            model_name="rosterreconciliation",
            old_name="covered_employee_profile",
            new_name="covered_employee",
        ),
        migrations.AddConstraint(
            model_name="rosterassignment",
            constraint=models.UniqueConstraint(
                fields=("roster", "employee", "work_date"),
                name="uniq_roster_employee_workday",
            ),
        ),
        migrations.AlterField(
            model_name="rosterassignment",
            name="employee",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="roster_assignments",
                to="personnel.employeeprofile",
            ),
        ),
        migrations.AlterField(
            model_name="rosterreconciliation",
            name="employee",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="roster_reconciliations",
                to="personnel.employeeprofile",
            ),
        ),
        migrations.AlterField(
            model_name="rosterreconciliation",
            name="covered_employee",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="covered_by_reconciliations",
                to="personnel.employeeprofile",
            ),
        ),
        migrations.AlterModelOptions(
            name="rosterassignment",
            options={
                "ordering": [
                    "work_date", "employee__last_name",
                    "employee__first_name", "employee__employee_number",
                ],
            },
        ),
    ]
