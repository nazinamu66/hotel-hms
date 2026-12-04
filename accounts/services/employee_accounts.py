"""Safe linking of existing HMS login accounts to authoritative HR records."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from personnel.models import EmployeeProfile


# Operational account roles must match the employee's HR department type.
OPERATIONAL_ROLE_DEPARTMENTS = {
    "FRONTDESK": "FRONTDESK",
    "RESTAURANT": "RESTAURANT",
    "STORE": "STORE",
    "KITCHEN": "KITCHEN",
    "HOUSEKEEPING": "HOUSEKEEPING",
    "LAUNDRY": "LAUNDRY",
    "GYM": "GYM",
    "SALON": "SALON",
    "BOUTIQUE": None,  # Boutique is not a Department type in this installation.
    "MAINTENANCE": "MAINTENANCE",
    "SECURITY": "SECURITY",
    "HR": "HUMAN_RESOURCES",
}


def validate_employee_account_compatibility(employee, user):
    """Raise ValidationError unless the account scope fits the HR employee."""
    errors = {}

    if employee.employment_status != EmployeeProfile.ACTIVE:
        errors["employee"] = "Only active employees can be linked to an HMS login."

    if not employee.hotel_id:
        errors["employee"] = "The employee must be assigned to a hotel."

    if user.role in {"ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT"}:
        errors["user"] = "Organization and platform-level accounts cannot be linked to hotel employee records."

    if user.role in {"MANAGER", "ACCOUNTANT"}:
        if user.hotel_id != employee.hotel_id:
            errors["user"] = "The account and employee must belong to the same hotel."
        if user.department_id or employee.department_id:
            errors["user"] = "Hotel-level Manager and Accountant accounts must not have a department assignment on either record."

    elif user.role in OPERATIONAL_ROLE_DEPARTMENTS:
        expected_department_type = OPERATIONAL_ROLE_DEPARTMENTS[user.role]
        if not employee.department_id:
            errors["employee"] = "An operational employee must have a department before receiving this account role."
        elif user.department_id != employee.department_id:
            errors["user"] = "The account department must match the employee's HR department."
        elif expected_department_type and user.department.department_type != expected_department_type:
            errors["user"] = (
                f"The {user.get_role_display()} role requires a "
                f"{expected_department_type} department."
            )
        if user.hotel_id != employee.hotel_id:
            errors["user"] = "The account and employee must belong to the same hotel."

    else:
        errors["user"] = "This account role is not eligible for employee linking."

    if errors:
        raise ValidationError(errors)


def _actor_can_manage_employee_account(actor, employee):
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied
    if actor.role == "ADMIN":
        return
    if actor.role == "DIRECTOR" and employee.hotel.organization_id == actor.organization_id:
        return
    raise PermissionDenied


@transaction.atomic
def link_employee_account(*, employee, user, actor):
    """Link an existing account without changing credentials or account scope."""
    employee_id = getattr(employee, "pk", employee)
    user_id = getattr(user, "pk", user)

    locked_employee = (
        EmployeeProfile.objects.select_for_update()
        .select_related("hotel", "department", "linked_user")
        .get(pk=employee_id)
    )
    locked_user = User.objects.select_for_update().get(pk=user_id)

    _actor_can_manage_employee_account(actor, locked_employee)

    if locked_employee.linked_user_id:
        if locked_employee.linked_user_id == locked_user.pk:
            raise ValidationError({"employee": "This account is already linked to this employee."})
        raise ValidationError({"employee": "This employee already has a linked HMS account."})

    if EmployeeProfile.objects.filter(linked_user_id=locked_user.pk).exclude(pk=locked_employee.pk).exists():
        raise ValidationError({"user": "This HMS account is already linked to another employee."})

    validate_employee_account_compatibility(locked_employee, locked_user)

    locked_employee.linked_user = locked_user
    locked_employee.updated_by = actor
    locked_employee.full_clean()
    locked_employee.save(update_fields=["linked_user", "updated_by", "updated_at"])
    return locked_employee
