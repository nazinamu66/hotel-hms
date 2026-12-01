from django.db import transaction
from django.core.exceptions import ValidationError

from frontdesk.services import get_available_rooms
from frontdesk.workflows.check_in import (
        check_in_guest,
    )


def validate_reservation(reservation):

    if reservation.status != "RESERVED":
        raise ValidationError(
            "Reservation not valid."
        )



def find_available_room(reservation):
    available_rooms = get_available_rooms(
        reservation.hotel,
        reservation.room_category,
        reservation.check_in_date,
        reservation.check_out_date,
        exclude_reservation_id=reservation.pk,
        require_operationally_ready=True,
    )

    # Honor an explicit room assignment; do not silently move the occupant.
    if reservation.room_id:
        assigned_room = available_rooms.filter(pk=reservation.room_id).first()
        if not assigned_room:
            raise ValidationError(
                f"Assigned room {reservation.room.room_number} is no longer available."
            )
        return assigned_room

    available_room = available_rooms.first()

    if not available_room:
        raise ValidationError("No room available.")

    return available_room



def mark_reservation_checked_in(
    reservation,
    room,
):
    reservation.room = room

    reservation.status = "CHECKED_IN"

    reservation.save(
        update_fields=[
            "room",
            "status",
        ]
    )


@transaction.atomic
def check_in_reservation(
    reservation,
    user,
):

    validate_reservation(
        reservation,
    )

    # Ordinary reservations now check in one room allocation at a time.
    # Corporate occupant reservations keep the established group path below.
    if not hasattr(reservation, "group_allocation"):
        allocations = reservation.room_allocations.all()
        if allocations.exists():
            if allocations.count() != 1:
                raise ValidationError(
                    "This reservation contains multiple rooms. Check in each room from its allocation card."
                )
            from frontdesk.workflows.reservation_allocations import check_in_room_allocation
            allocation, room, folio = check_in_room_allocation(
                allocations.first().pk,
                reservation.hotel,
                user,
            )
            return room, folio

    room = find_available_room(
        reservation,
    )

    

    allocation = getattr(reservation, "group_allocation", None)

    folio = check_in_guest(
        room=room,
        user=user,
        guest=reservation.guest,
        expected_checkout=reservation.check_out_date,
        group_allocation=allocation,
        reservation=reservation,
    )

    mark_reservation_checked_in(
        reservation,
        room,
    )

    if allocation is not None:
        from billing.services.group_reservations import sync_group_reservation_status
        sync_group_reservation_status(allocation.group_reservation)

    # Group allocation was linked before the first room charge was posted.

    return room, folio