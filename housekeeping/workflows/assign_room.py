from django.db import transaction
from django.core.exceptions import ValidationError

from inventory.models import Department
from housekeeping.models import CleaningAssignment, CleaningAssignmentReassignment

from .common import (
    validate_assigner,
    get_housekeeper,
    validate_room_requires_cleaning,
)


def validate_room_assignment(room):

    exists = CleaningAssignment.objects.filter(
        room=room,
        status__in=[
            "ASSIGNED",
            "IN_PROGRESS",
            "INSPECTION",
        ],
    ).exists()

    if exists:
        raise ValidationError(
            "Room already has an active cleaning assignment."
        )


def create_assignment(
    room,
    housekeeper,
    assigned_by,
):

    return CleaningAssignment.objects.create(
        room=room,
        assigned_to=housekeeper,
        assigned_by=assigned_by,
    )


@transaction.atomic
def assign_room(
    room,
    assigned_by,
    housekeeper_id,
):

    housekeeping_department = (
        Department.objects
        .filter(
            hotel=room.hotel,
            department_type="HOUSEKEEPING",
            is_active=True,
        )
        .first()
    )

    if not housekeeping_department:
        raise ValidationError(
            "This hotel does not have an active "
            "Housekeeping department."
        )

    validate_assigner(
        assigned_by,
        housekeeping_department,
    )

    validate_room_requires_cleaning(
        room,
    )

    validate_room_assignment(
        room,
    )

    housekeeper = get_housekeeper(
        housekeeping_department,
        housekeeper_id,
    )

    assignment = create_assignment(
        room,
        housekeeper,
        assigned_by,
    )

    return assignment

@transaction.atomic
def reassign_room(assignment, reassigned_by, housekeeper_id, reason):
    """Reassign an untouched task without replacing its history or custody records."""
    assignment = (
        CleaningAssignment.objects.select_for_update()
        .select_related("room", "assigned_to")
        .get(pk=assignment.pk)
    )

    if assignment.status != "ASSIGNED":
        raise ValidationError(
            "Only tasks that have not started can be reassigned."
        )

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Please provide a reason for reassignment.")

    housekeeping_department = (
        Department.objects
        .filter(
            hotel=assignment.room.hotel,
            department_type="HOUSEKEEPING",
            is_active=True,
        )
        .first()
    )
    if not housekeeping_department:
        raise ValidationError(
            "This hotel does not have an active Housekeeping department."
        )

    validate_assigner(reassigned_by, housekeeping_department)
    new_housekeeper = get_housekeeper(
        housekeeping_department,
        housekeeper_id,
    )

    if new_housekeeper.pk == assignment.assigned_to_id:
        raise ValidationError(
            "Choose a different housekeeper from the current assignee."
        )

    # Do not transfer a task after any staff-specific consumables have
    # already been issued or recorded against it.
    if assignment.material_issues.exists() or assignment.material_usages.exists():
        raise ValidationError(
            "This task already has material custody or usage records. "
            "Keep the original assignee responsible for its existing audit trail."
        )

    CleaningAssignmentReassignment.objects.create(
        assignment=assignment,
        previous_assignee=assignment.assigned_to,
        new_assignee=new_housekeeper,
        reassigned_by=reassigned_by,
        reason=reason,
    )

    assignment.assigned_to = new_housekeeper
    assignment.save(update_fields=["assigned_to"])
    return assignment
