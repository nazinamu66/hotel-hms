from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import (EmployeeEmploymentHistory, EmployeeProfile, PersonnelAction, PersonnelActionEvent, EmployeeSeparationClearance, EmployeeSeparationClearanceEvent)


def _history_value(employee, field):
    value = getattr(employee, field)
    if field == "department":
        return {"id": employee.department_id, "name": str(employee.department)}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


@transaction.atomic
def apply_personnel_action(action_id, *, today=None):
    """Apply one approved action on/after its effective date, exactly once."""
    today = today or timezone.localdate()
    action = (
        PersonnelAction.objects.select_for_update()
        .select_related("employee", "decided_by", "proposed_department")
        .filter(pk=action_id)
        .first()
    )
    if not action or action.status != PersonnelAction.APPROVED or action.applied_at:
        return False
    if action.effective_date > today:
        return False
    if not action.decided_by_id:
        raise ValidationError("An approved action must identify its approving Manager or authorised Director/Admin.")

    employee = EmployeeProfile.objects.select_for_update().get(pk=action.employee_id)
    before = {
        "department": _history_value(employee, "department"),
        "job_title": employee.job_title,
        "employment_status": employee.employment_status,
        "end_date": employee.end_date.isoformat() if employee.end_date else None,
    }
    changed_fields = []

    if action.action_type in {PersonnelAction.PROMOTION, PersonnelAction.APPOINTMENT}:
        if not action.proposed_job_title:
            raise ValidationError("A proposed job title is required before applying this action.")
        employee.job_title = action.proposed_job_title.strip()
        changed_fields.append("job_title")
        if action.action_type == PersonnelAction.APPOINTMENT and action.proposed_department_id:
            employee.department = action.proposed_department
            changed_fields.append("department")

    elif action.action_type == PersonnelAction.TRANSFER:
        if not action.proposed_department_id:
            raise ValidationError("A proposed department is required before applying this transfer.")
        if action.proposed_department.hotel_id != employee.hotel_id:
            raise ValidationError("The destination department must belong to the employee's current hotel.")
        employee.department = action.proposed_department
        changed_fields.append("department")

    elif action.action_type == PersonnelAction.SUSPENSION:
        if employee.employment_status not in {EmployeeProfile.ACTIVE, EmployeeProfile.ON_LEAVE}:
            raise ValidationError("Only an active employee or an employee on leave can be suspended.")
        employee.employment_status = EmployeeProfile.SUSPENDED
        changed_fields.append("employment_status")

    elif action.action_type == PersonnelAction.REINSTATEMENT:
        if employee.employment_status != EmployeeProfile.SUSPENDED:
            raise ValidationError("Only a suspended employee can be reinstated.")
        employee.employment_status = EmployeeProfile.ACTIVE
        changed_fields.append("employment_status")

    elif action.action_type in {
        PersonnelAction.RESIGNATION, PersonnelAction.RETIREMENT,
        PersonnelAction.TERMINATION, PersonnelAction.DISMISSAL,
    }:
        # Approval starts the exit-clearance workflow. Employment status and
        # end_date are deliberately held until the clearance receives final approval.
        if employee.employment_status not in {
            EmployeeProfile.ACTIVE, EmployeeProfile.ON_LEAVE, EmployeeProfile.SUSPENDED,
        }:
            raise ValidationError("This employee is already separated from active employment.")

    # Query, warning, commendation and award remain in the Personnel Action
    # register and do not mutate the employee's core employment fields.
    if changed_fields:
        employee.updated_by = action.decided_by
        employee.full_clean()
        employee.save(update_fields=list(dict.fromkeys(changed_fields + ["updated_by", "updated_at"])))
        after = {
            "department": _history_value(employee, "department"),
            "job_title": employee.job_title,
            "employment_status": employee.employment_status,
            "end_date": employee.end_date.isoformat() if employee.end_date else None,
        }
        event_for_field = {
            "department": "DEPARTMENT_TRANSFER",
            "job_title": "JOB_TITLE_CHANGE",
            "employment_status": "STATUS_CHANGE",
            "end_date": "END_DATE_CHANGE",
        }
        grouped = {}
        for field in changed_fields:
            if before[field] != after[field]:
                event_type = event_for_field[field]
                grouped.setdefault(event_type, {"old": {}, "new": {}})
                grouped[event_type]["old"][field] = before[field]
                grouped[event_type]["new"][field] = after[field]
        for event_type, values in grouped.items():
            EmployeeEmploymentHistory.objects.create(
                employee=employee,
                event_type=event_type,
                effective_date=action.effective_date,
                previous_values=values["old"],
                new_values=values["new"],
                reason=f"{action.get_action_type_display()}: {action.title}. {action.reason}".strip(),
                recorded_by=action.decided_by,
            )

    action.applied_at = timezone.now()
    action.save(update_fields=["applied_at", "updated_at"])

    separation_types = {PersonnelAction.RESIGNATION, PersonnelAction.RETIREMENT, PersonnelAction.TERMINATION, PersonnelAction.DISMISSAL}
    if action.action_type in separation_types:
        open_separation_clearance(action, actor=action.decided_by)

    PersonnelActionEvent.objects.create(
        action=action,
        event_type="APPLIED",
        actor=action.decided_by,
        note=f"Automatically applied by the effective-date processor on {action.effective_date:%d %b %Y}.",
    )
    return True





@transaction.atomic
def suspend_employee_login_for_separation(action, *, actor):
    """Immediately block a linked login when HR submits a separation request."""
    action = PersonnelAction.objects.select_for_update().select_related("employee").get(pk=action.pk)
    if action.action_type not in {
        PersonnelAction.RESIGNATION, PersonnelAction.RETIREMENT,
        PersonnelAction.TERMINATION, PersonnelAction.DISMISSAL,
    }:
        return False
    if action.events.filter(event_type="ACCOUNT_SUSPENDED").exists():
        return False
    employee = EmployeeProfile.objects.select_for_update().select_related("linked_user").get(pk=action.employee_id)
    if not employee.linked_user_id:
        note = "No linked HMS login account existed when HR submitted this separation request."
    else:
        user = employee.linked_user
        was_active = user.is_active
        if was_active:
            user.is_active = False
            user.save(update_fields=["is_active"])
        note = (
            "Linked HMS login suspended at HR submission. "
            f"Account was active before suspension: {'yes' if was_active else 'no'}."
        )
    PersonnelActionEvent.objects.create(
        action=action, event_type="ACCOUNT_SUSPENDED", actor=actor, note=note,
    )
    return bool(employee.linked_user_id)


@transaction.atomic
def restore_employee_login_after_rejection(action, *, actor):
    """Restore only a login that this separation workflow suspended from active state."""
    action = PersonnelAction.objects.select_for_update().select_related("employee").get(pk=action.pk)
    suspension = action.events.filter(event_type="ACCOUNT_SUSPENDED").order_by("created_at").first()
    if not suspension or "Account was active before suspension: yes." not in suspension.note:
        return False
    employee = EmployeeProfile.objects.select_for_update().select_related("linked_user").get(pk=action.employee_id)
    if not employee.linked_user_id or employee.linked_user.is_active:
        return False
    user = employee.linked_user
    user.is_active = True
    user.save(update_fields=["is_active"])
    PersonnelActionEvent.objects.create(
        action=action, event_type="ACCOUNT_RESTORED", actor=actor,
        note="HMS login restored because the Hotel Manager rejected the separation request; it was active before HR submitted the request.",
    )
    return True

@transaction.atomic
def open_separation_clearance(action, *, actor):
    """Open the HOD/HR inventory-clearance task immediately after Manager approval."""
    action = PersonnelAction.objects.select_for_update().select_related("employee").get(pk=action.pk)
    if action.action_type not in {
        PersonnelAction.RESIGNATION, PersonnelAction.RETIREMENT,
        PersonnelAction.TERMINATION, PersonnelAction.DISMISSAL,
    }:
        raise ValidationError("Only separation actions can open an exit clearance.")
    if action.status != PersonnelAction.APPROVED:
        raise ValidationError("The separation must be approved by the Hotel Manager first.")
    clearance, created = EmployeeSeparationClearance.objects.get_or_create(action=action)
    if created:
        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type="CREATED", actor=actor,
            note="Opened immediately after Hotel Manager approval. Department Head is requested to prepare the employee property and assigned-items register; this is not a separation approval.",
        )
        from .separation_inventory import import_recorded_employee_holdings
        imported_count = import_recorded_employee_holdings(clearance, actor=actor)
        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type="INVENTORY_IMPORTED", actor=actor,
            note=f"System-assisted snapshot created with {imported_count} recorded holding(s). Department Head must verify and add any missing items.",
        )
        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type="HOD_ITEMS_REQUESTED", actor=actor,
            note="Department Head notified to list all company and department property assigned to the employee, including items not captured by the system.",
        )
    return clearance, created

@transaction.atomic
def finalize_employee_separation(clearance, *, actor):
    """Apply the employment separation only after final clearance approval."""
    clearance = (
        EmployeeSeparationClearance.objects.select_for_update()
        .select_related("action", "action__employee")
        .get(pk=clearance.pk)
    )
    if clearance.status != EmployeeSeparationClearance.APPROVED:
        raise ValidationError("Finalise employment only after the clearance is approved.")
    if not clearance.action.applied_at:
        raise ValidationError("The approved Personnel Action has not reached its effective date.")
    employee = EmployeeProfile.objects.select_for_update().get(pk=clearance.action.employee_id)
    if employee.employment_status not in {
        EmployeeProfile.ACTIVE, EmployeeProfile.ON_LEAVE, EmployeeProfile.SUSPENDED,
    }:
        if employee.end_date == clearance.action.effective_date:
            return False
        raise ValidationError("This employee is already separated from active employment.")

    before_status = employee.employment_status
    before_end_date = employee.end_date.isoformat() if employee.end_date else None
    employee.employment_status = {
        PersonnelAction.RESIGNATION: EmployeeProfile.RESIGNED,
        PersonnelAction.RETIREMENT: EmployeeProfile.RETIRED,
        PersonnelAction.TERMINATION: EmployeeProfile.TERMINATED,
        PersonnelAction.DISMISSAL: EmployeeProfile.TERMINATED,
    }[clearance.action.action_type]
    employee.end_date = clearance.action.effective_date
    employee.updated_by = actor
    employee.full_clean()
    employee.save(update_fields=["employment_status", "end_date", "updated_by", "updated_at"])
    EmployeeEmploymentHistory.objects.create(
        employee=employee,
        event_type="STATUS_CHANGE",
        effective_date=clearance.action.effective_date,
        previous_values={
            "employment_status": before_status,
            "end_date": before_end_date,
        },
        new_values={
            "employment_status": employee.employment_status,
            "end_date": employee.end_date.isoformat(),
        },
        reason=(
            f"{clearance.action.get_action_type_display()}: "
            f"{clearance.action.title}. {clearance.action.reason}. "
            "Final separation clearance approved."
        ).strip(),
        recorded_by=actor,
    )
    EmployeeSeparationClearanceEvent.objects.create(
        clearance=clearance, event_type="EMPLOYMENT_SEPARATED", actor=actor,
        note="Employee employment status updated after final clearance approval.",
    )
    if employee.linked_user_id:
        login = employee.linked_user
        if login.is_active:
            login.is_active = False
            login.save(update_fields=["is_active"])
        if not clearance.events.filter(event_type="ACCOUNT_DEACTIVATED").exists():
            EmployeeSeparationClearanceEvent.objects.create(
                clearance=clearance, event_type="ACCOUNT_DEACTIVATED", actor=actor,
                note="Linked HMS login permanently deactivated after Director/Admin final clearance approval.",
            )
    return True
