"""Safe linking and provisioning of HMS login accounts for HR employees."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.crypto import get_random_string

from accounts.services.access import get_accessible_hotels
from personnel.models import EmployeeProfile
from personnel.permissions import is_hr_head

User = get_user_model()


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
    "BOUTIQUE": None,  # No matching Department type is configured in this installation.
    "MAINTENANCE": "MAINTENANCE",
    "SECURITY": "SECURITY",
    "HR": "HUMAN_RESOURCES",
}

HR_RESTRICTED_ACCOUNT_ROLES = {
    "MANAGER",
    "DIRECTOR",
    "GENERAL_MANAGER",
    "CHIEF_ACCOUNTANT",
}


def _actor_can_manage_employee_account(actor, employee):
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied

    if actor.role == "ADMIN":
        return

    if actor.role == "DIRECTOR":
        if employee.hotel.organization_id == actor.organization_id:
            return
        raise PermissionDenied

    # HR Heads may manage employee logins for every department in their
    # own hotel. They cannot provision hotel or organization leadership.
    if is_hr_head(actor):
        if employee.hotel_id == actor.department.hotel_id:
            return
        raise PermissionDenied

    raise PermissionDenied


def _actor_is_hr(actor):
    return bool(actor and actor.is_authenticated and actor.role == "HR")


def eligible_employee_account_roles(employee, actor=None):
    """Return existing account roles supported by the employee and actor."""
    if employee.department_id:
        department_type = employee.department.department_type
        eligible = [
            role for role, expected_type in OPERATIONAL_ROLE_DEPARTMENTS.items()
            if expected_type and expected_type == department_type
        ]
    else:
        eligible = ["MANAGER", "ACCOUNTANT"]

    if _actor_is_hr(actor):
        eligible = [role for role in eligible if role not in HR_RESTRICTED_ACCOUNT_ROLES]

    return [
        (role, label)
        for role, label in User.ROLE_CHOICES
        if role in eligible
    ]


def validate_employee_account_compatibility(employee, user):
    """Raise ValidationError unless the account scope fits the HR employee."""
    errors = {}

    if employee.employment_status != EmployeeProfile.ACTIVE:
        errors["employee"] = "Only active employees can be linked to an HMS login."

    if not employee.hotel_id:
        errors["employee"] = "The employee must be assigned to a hotel."

    if user.role in {"ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT"}:
        errors["user"] = "Management and platform-level accounts cannot be linked to hotel employee records."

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
        elif not expected_department_type:
            errors["user"] = "This role is not currently available for employee account provisioning."

    else:
        errors["user"] = "This account role is not eligible for employee linking."

    if errors:
        raise ValidationError(errors)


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

    if _actor_is_hr(actor) and locked_user.role in HR_RESTRICTED_ACCOUNT_ROLES:
        raise PermissionDenied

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


def _initial_employee_password():
    """Use the configured hotel onboarding password, or a unique fallback."""
    configured = getattr(settings, "EMPLOYEE_ACCOUNT_DEFAULT_PASSWORD", "")
    return configured or get_random_string(20)


@transaction.atomic
def create_employee_account(*, employee, username, role, actor, is_department_head=False):
    """Create a temporary-password login and link it to an existing HR employee."""
    employee_id = getattr(employee, "pk", employee)
    locked_employee = (
        EmployeeProfile.objects.select_for_update()
        .select_related("hotel", "department", "linked_user")
        .get(pk=employee_id)
    )
    _actor_can_manage_employee_account(actor, locked_employee)

    if locked_employee.employment_status != EmployeeProfile.ACTIVE:
        raise ValidationError({"employee": "Only active employees can receive an HMS login."})
    if locked_employee.linked_user_id:
        raise ValidationError({"employee": "This employee already has an HMS login account."})

    allowed_roles = dict(eligible_employee_account_roles(locked_employee, actor=actor))
    if role not in allowed_roles:
        raise ValidationError({"role": "This role is not available to your account for the employee's hotel and department."})
    if is_department_head and not locked_employee.department_id:
        raise ValidationError({"is_department_head": "A department head must belong to a department."})

    temporary_password = _initial_employee_password()
    user = User(
        username=username,
        email=locked_employee.personal_email or "",
        first_name=locked_employee.first_name,
        last_name=locked_employee.last_name,
        role=role,
        hotel=locked_employee.hotel if role in {"MANAGER", "ACCOUNTANT"} else None,
        department=locked_employee.department if role in OPERATIONAL_ROLE_DEPARTMENTS else None,
        is_department_head=is_department_head,
        is_active=True,
        must_change_password=True,
    )
    user.set_password(temporary_password)
    user.full_clean()
    validate_employee_account_compatibility(locked_employee, user)
    user.save()

    locked_employee.linked_user = user
    locked_employee.updated_by = actor
    locked_employee.full_clean()
    locked_employee.save(update_fields=["linked_user", "updated_by", "updated_at"])

    return locked_employee, user, temporary_password
