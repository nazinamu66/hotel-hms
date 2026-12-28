from django.db import transaction
from django.core.exceptions import ValidationError

from billing.models import (
    Guest,
    Reservation,
)

from rooms.models import RoomCategory

from frontdesk.services import get_available_rooms


def validate_reservation_data(
    guest_id,
    category_id,
    room,
    number_of_rooms,
    check_in,
    check_out,
):
    
    if not check_in or not check_out:
        raise ValidationError(
            "Check-in and check-out dates are required."
        )

    # Convert form date strings into real Python date objects.
    from datetime import datetime

    try:
        if isinstance(check_in, str):
            check_in = datetime.strptime(
                check_in,
                "%Y-%m-%d",
            ).date()

        if isinstance(check_out, str):
            check_out = datetime.strptime(
                check_out,
                "%Y-%m-%d",
            ).date()

    except ValueError:
        raise ValidationError(
            "Invalid check-in or check-out date."
        )

    if check_out <= check_in:
        raise ValidationError(
            "Check-out date must be after check-in date."
        )

    if not guest_id:
        raise ValidationError(
            "Guest is required."
        )

    if category_id is None and room is None:
        raise ValidationError(
            "Room category is required."
        )

    try:
        number_of_rooms = int(number_of_rooms)
    except (TypeError, ValueError):
        raise ValidationError(
            "Number of rooms must be a valid whole number."
        )

    if number_of_rooms < 1:
        raise ValidationError(
            "Number of rooms must be at least 1."
        )

    return number_of_rooms, check_in, check_out


def get_guest(
    hotel,
    guest_id,
):

    return Guest.objects.get(
        id=guest_id,
        hotel=hotel,
    )


def get_room_category(
    category_id,
    hotel,
):

    return RoomCategory.objects.get(
        id=category_id,
        hotel=hotel,
        is_active=True,
    )



def validate_availability(
    hotel,
    category,
    check_in,
    check_out,
    number_of_rooms,
    room=None,
):
    available_rooms = get_available_rooms(
        hotel,
        category,
        check_in,
        check_out,
    )

    # When a specific room was selected from the calendar,
    # it must be available for the entire requested stay.
    if room is not None:
        if room.hotel_id != hotel.id or room.category_id != category.id:
            raise ValidationError(
                "The selected room does not belong to this hotel "
                "and room category."
            )

        if not available_rooms.filter(pk=room.pk).exists():
            raise ValidationError(
                f"Room {room.room_number} is unavailable for the "
                "selected dates. Please choose another room or dates."
            )

        return

    available_count = available_rooms.count()

    if available_count < number_of_rooms:
        raise ValidationError(
            f"Only {available_count} room(s) are available "
            f"for the selected dates."
        )



def create_reservation_record(
    hotel,
    guest,
    category,
    room,
    number_of_rooms,
    check_in,
    check_out,
    user,
    discount_percent="0",
    discount_reason="",
    negotiated_rate=None,
    negotiated_rate_reason="",
):

    from decimal import Decimal
    try:
        discount_percent = Decimal(str(discount_percent or "0"))
        negotiated_rate = (
            Decimal(str(negotiated_rate))
            if negotiated_rate not in (None, "")
            else None
        )
    except Exception:
        raise ValidationError("Invalid room discount selection.")
    if discount_percent not in (Decimal("0"), Decimal("5"), Decimal("10"), Decimal("15")):
        raise ValidationError("Room discount must be 0%, 5%, 10% or 15%.")
    if discount_percent and not (discount_reason or "").strip():
        raise ValidationError("A reason is required when applying a room discount.")
    if negotiated_rate is not None:
        if negotiated_rate <= 0:
            raise ValidationError("Negotiated nightly rate must be greater than zero.")
        if not (negotiated_rate_reason or "").strip():
            raise ValidationError("A reason is required for an individually negotiated nightly rate.")
        standard_rate = getattr(category, "rate", None)
        if not standard_rate or not standard_rate.is_active:
            raise ValidationError("No active rate is configured for this room category.")
        if negotiated_rate >= standard_rate.price_per_night:
            raise ValidationError("Negotiated rate must be below the current standard room rate.")
    if negotiated_rate is not None and discount_percent:
        raise ValidationError("A negotiated nightly rate cannot be combined with a receptionist discount.")

    standard_rate = getattr(category, "rate", None)
    booked_nightly_rate = (
        standard_rate.price_per_night
        if standard_rate and standard_rate.is_active
        else None
    )

    reservation = Reservation.objects.create(
        guest=guest,
        hotel=hotel,
        room=room,
        room_category=category,
        check_in_date=check_in,
        number_of_rooms=number_of_rooms,
        check_out_date=check_out,
        booked_nightly_rate=booked_nightly_rate,
        created_by=user,
        negotiated_nightly_rate=negotiated_rate,
        negotiated_rate_reason=(negotiated_rate_reason or "").strip(),
        negotiated_rate_applied_by=user if negotiated_rate is not None else None,
        room_discount_percent=discount_percent,
        room_discount_reason=(discount_reason or "").strip(),
        room_discount_applied_by=user if discount_percent else None,
    )

    from frontdesk.workflows.reservation_allocations import ensure_ordinary_allocations
    ensure_ordinary_allocations(reservation)
    return reservation


@transaction.atomic
def create_reservation(
    hotel,
    user,
    guest_id,
    category_id=None,
    room=None,
    number_of_rooms=1,
    check_in=None,
    check_out=None,
    discount_percent="0",
    discount_reason="",
    negotiated_rate=None,
    negotiated_rate_reason="",
):

    number_of_rooms, check_in, check_out = validate_reservation_data(
        guest_id,
        category_id,
        room,
        number_of_rooms,
        check_in,
        check_out,
    )

    guest = get_guest(
        hotel,
        guest_id,
    )

    if room is not None:

        category = room.category

    else:

        category = get_room_category(
            category_id,
            hotel,
        )

    validate_availability(
        hotel,
        category,
        check_in,
        check_out,
        number_of_rooms,
        room=room,
    )

    reservation = create_reservation_record(
        hotel,
        guest,
        category,
        room,
        number_of_rooms,
        check_in,
        check_out,
        user,
        discount_percent=discount_percent,
        discount_reason=discount_reason,
        negotiated_rate=negotiated_rate,
        negotiated_rate_reason=negotiated_rate_reason,
    )

    from billing.services.reservation_deposit import (
        create_reservation_guarantee,
    )

    try:
        create_reservation_guarantee(
            reservation=reservation,
            user=user,
        )

    except ValidationError:
        # Reservation remains valid.
        # It simply has no guarantee yet.
        pass

    return reservation