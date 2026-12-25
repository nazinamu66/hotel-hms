from django.db.models import Q

from billing.models import (
    Folio,
    GroupReservationRoom,
    Reservation,
    ReservationRoomAllocation,
)
from rooms.models import Room


def get_available_rooms(
    hotel,
    category,
    check_in,
    check_out,
    exclude_reservation_id=None,
    require_operationally_ready=False,
):
    """
    Return rooms with no date overlap for the requested stay.

    Future-dated availability is independent of today's room status: an
    occupied or dirty room can be booked after its existing stay ends.
    Immediate check-in callers may request operational readiness separately.
    Checkout is exclusive, so a stay checking out on a date does not occupy
    the room-night beginning on that date.
    """
    rooms = Room.objects.filter(
        hotel=hotel,
        category=category,
    ).exclude(status="OUT_OF_ORDER")

    if require_operationally_ready:
        rooms = rooms.filter(status="AVAILABLE")

    # Guaranteed individual reservations. Ordinary per-room allocations
    # provide the authoritative room/date interval where present.
    overlapping_reservations = Reservation.objects.filter(
        hotel=hotel,
        room_category=category,
        check_in_date__lt=check_out,
        check_out_date__gt=check_in,
    ).filter(
        Q(status="CHECKED_IN")
        | Q(status="RESERVED", reservation_deposit__status="GUARANTEED")
        | Q(status="CANCELLED", reservation_deposit__management_reviews__status="PENDING")
    ).distinct()

    if exclude_reservation_id is not None:
        overlapping_reservations = overlapping_reservations.exclude(
            pk=exclude_reservation_id
        )

    ordinary_allocations = ReservationRoomAllocation.objects.filter(
        reservation__in=overlapping_reservations,
        check_in_date__lt=check_out,
        check_out_date__gt=check_in,
    ).exclude(status__in=["CANCELLED", "NO_SHOW", "CHECKED_OUT"])

    allocated_parent_ids = set(
        ordinary_allocations.values_list("reservation_id", flat=True)
    )

    reserved_room_ids = list(
        ordinary_allocations.exclude(room_id__isnull=True)
        .values_list("room_id", flat=True)
    )
    reserved_room_ids += list(
        overlapping_reservations.exclude(id__in=allocated_parent_ids)
        .exclude(room_id__isnull=True)
        .values_list("room_id", flat=True)
    )

    # Corporate/company-paid occupants are authoritative at the individual
    # room-allocation level; their availability must not depend on a personal
    # deposit guarantee on the linked Reservation.
    group_allocations = GroupReservationRoom.objects.filter(
        group_reservation__hotel=hotel,
        room_category=category,
        status__in=["RESERVED", "CHECKED_IN"],
        check_in_date__lt=check_out,
        check_out_date__gt=check_in,
    )
    reserved_room_ids += list(
        group_allocations.exclude(room_id__isnull=True)
        .values_list("room_id", flat=True)
    )

    # Active folios occupy nights up to, but not including, their scheduled
    # checkout date. Closed folios do not block future availability.
    active_folios = Folio.objects.filter(
        hotel=hotel,
        folio_type="ROOM",
        is_closed=False,
        check_in_at__date__lt=check_out,
    ).filter(
        Q(check_out_at__isnull=True)
        | Q(check_out_at__date__gt=check_in)
    )
    occupied_room_ids = list(
        active_folios.exclude(room_id__isnull=True).values_list("room_id", flat=True)
    )

    available_rooms = rooms.exclude(
        id__in=set(reserved_room_ids + occupied_room_ids)
    ).order_by("room_number", "id")

    # Unassigned guaranteed reservations consume category capacity, not a
    # particular physical room. Count ordinary allocations individually.
    category_reserved_count = 0
    for reservation in overlapping_reservations:
        if reservation.pk in allocated_parent_ids:
            category_reserved_count += ordinary_allocations.filter(
                reservation_id=reservation.pk,
                room__isnull=True,
            ).count()
        elif reservation.room_id is None:
            category_reserved_count += reservation.number_of_rooms

    category_reserved_count += group_allocations.filter(room__isnull=True).count()

    if category_reserved_count:
        available_room_ids = list(available_rooms.values_list("id", flat=True))
        available_room_ids = available_room_ids[category_reserved_count:]
        available_rooms = rooms.filter(
            id__in=available_room_ids
        ).order_by("room_number", "id")

    return available_rooms
