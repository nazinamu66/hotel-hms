from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from billing.models import Reservation, ReservationRoomAllocation, ReservationRescheduleAudit
from rooms.models import Room
from frontdesk.services import get_available_rooms


@transaction.atomic
def reschedule_ordinary_reservation(*, reservation_id, hotel, user, check_in, check_out, reason):
    """Move every still-reserved room allocation as one audited transaction.

    Checked-in, completed, cancelled and no-show allocations are never silently
    moved. Corporate/group bookings use their own allocation workflow.
    """
    try:
        new_check_in = date.fromisoformat(str(check_in))
        new_check_out = date.fromisoformat(str(check_out))
    except (TypeError, ValueError):
        raise ValidationError("Enter valid new check-in and check-out dates.")

    if new_check_out <= new_check_in:
        raise ValidationError("New check-out date must be after the new check-in date.")

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required for rescheduling.")

    reservation = (
        Reservation.objects.select_for_update()
        .select_related("room_category")
        .get(pk=reservation_id, hotel=hotel)
    )
    if hasattr(reservation, "group_allocation"):
        raise ValidationError("Corporate/group reservations must be rescheduled through their group booking workflow.")
    if reservation.status != "RESERVED":
        raise ValidationError("Only reservations that are still Reserved can be rescheduled.")

    allocations = list(
        ReservationRoomAllocation.objects.select_for_update()
        .filter(reservation=reservation)
        .order_by("allocation_number", "pk")
    )
    if not allocations:
        raise ValidationError("This reservation has no room allocations to reschedule.")
    if any(row.status != "RESERVED" for row in allocations):
        raise ValidationError("All room allocations must still be Reserved. Reschedule checked-in or completed stays through the stay workflow.")

    # Lock physical room rows in a stable order so concurrent reschedules and
    # room assignments cannot race on the same hotel inventory.
    room_ids = [row.room_id for row in allocations if row.room_id]
    if len(room_ids) != len(set(room_ids)):
        raise ValidationError("The same room is assigned to more than one allocation.")
    # Lock the category inventory in a stable order while availability is checked.
    list(Room.objects.select_for_update().filter(
        hotel=hotel, category_id=reservation.room_category_id,
    ).order_by("pk").values_list("pk", flat=True))
    if room_ids:
        locked_ids = set(
            Room.objects.filter(
                hotel=hotel, pk__in=room_ids,
                category_id=reservation.room_category_id,
            ).values_list("pk", flat=True)
        )
        if locked_ids != set(room_ids):
            raise ValidationError("One of the assigned rooms is no longer valid for this reservation.")

    available = get_available_rooms(
        hotel,
        reservation.room_category,
        new_check_in,
        new_check_out,
        exclude_reservation_id=reservation.pk,
    )
    available_ids = set(available.values_list("pk", flat=True))
    if any(row.room_id and row.room_id not in available_ids for row in allocations):
        raise ValidationError(
            "One or more assigned rooms are unavailable for the new dates. "
            "Reassign those rooms before rescheduling."
        )
    unassigned_count = sum(1 for row in allocations if row.room_id is None)
    free_unassigned_capacity = len(available_ids - set(room_ids))
    if unassigned_count > free_unassigned_capacity:
        raise ValidationError(
            "There are not enough unassigned rooms available in this category for the new dates."
        )

    old_check_in = reservation.check_in_date
    old_check_out = reservation.check_out_date
    if (old_check_in, old_check_out) == (new_check_in, new_check_out):
        raise ValidationError("The new dates are identical to the current reservation dates.")

    audit = ReservationRescheduleAudit.objects.create(
        reservation=reservation,
        old_check_in_date=old_check_in,
        old_check_out_date=old_check_out,
        new_check_in_date=new_check_in,
        new_check_out_date=new_check_out,
        reason=reason,
        changed_by=user,
        changed_at=timezone.now(),
    )

    reservation.check_in_date = new_check_in
    reservation.check_out_date = new_check_out
    reservation.save(update_fields=["check_in_date", "check_out_date"])

    for allocation in allocations:
        allocation.check_in_date = new_check_in
        allocation.check_out_date = new_check_out
        allocation.save(update_fields=["check_in_date", "check_out_date"])

    return reservation, audit
