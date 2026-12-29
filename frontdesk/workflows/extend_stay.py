from datetime import datetime, time, timedelta
from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.db.models import Q

from billing.models import (
    Charge, Department, Folio, Reservation, ReservationRoomAllocation,
    GroupReservationRoom,
)
from frontdesk.workflows.common import get_active_folio


def validate_extension(
    folio,
    new_checkout,
):
    if not new_checkout:
        raise ValidationError(
            "Checkout date required."
        )

    if not folio.check_out_at:
        raise ValidationError(
            "Current checkout date is not set."
        )


def parse_checkout_date(
    new_checkout,
):
    try:
        checkout_date = datetime.strptime(
            new_checkout,
            "%Y-%m-%d",
        ).date()
    except (TypeError, ValueError):
        raise ValidationError(
            "Invalid checkout date."
        )

    return checkout_date


def build_checkout_datetime(
    checkout_date,
):
    return timezone.make_aware(
        datetime.combine(
            checkout_date,
            time(hour=12, minute=0),
        )
    )


def get_additional_nights(
    folio,
    new_checkout_date,
):
    current_checkout = folio.check_out_at

    if timezone.is_naive(current_checkout):
        current_checkout = timezone.make_aware(
            current_checkout
        )

    current_checkout_date = timezone.localdate(
        current_checkout
    )

    additional_nights = (
        new_checkout_date - current_checkout_date
    ).days

    if additional_nights <= 0:
        raise ValidationError(
            "New checkout date must be later than the current checkout date."
        )

    return additional_nights, current_checkout_date



def validate_extension_room_availability(folio, new_checkout_date):
    """
    Reject an extension that would consume a room-night already promised to
    another guaranteed reservation or corporate room allocation.

    Checkout is exclusive: a booking departing on the current checkout date
    does not conflict, while an arrival on that date does.
    """
    room = folio.room
    extension_start = timezone.localdate(folio.check_out_at)

    ordinary_allocations = ReservationRoomAllocation.objects.filter(
        room=room,
        reservation__hotel=folio.hotel,
        reservation__status__in=["RESERVED", "CHECKED_IN"],
        check_in_date__lt=new_checkout_date,
        check_out_date__gt=extension_start,
    ).exclude(status__in=["CANCELLED", "NO_SHOW", "CHECKED_OUT"])

    own_ordinary_allocation = getattr(
        folio, "ordinary_reservation_allocation", None
    )
    if own_ordinary_allocation is not None:
        ordinary_allocations = ordinary_allocations.exclude(
            pk=own_ordinary_allocation.pk
        )

    if ordinary_allocations.exists():
        raise ValidationError(
            "This room cannot be extended because another reservation is "
            "scheduled during the requested extension."
        )

    # Legacy reservations may assign a room directly on the parent record
    # without creating per-room allocation rows.
    allocated_reservation_ids = ReservationRoomAllocation.objects.filter(
        reservation__hotel=folio.hotel
    ).values_list("reservation_id", flat=True)
    direct_reservations = Reservation.objects.filter(
        hotel=folio.hotel,
        room=room,
        status__in=["RESERVED", "CHECKED_IN"],
        check_in_date__lt=new_checkout_date,
        check_out_date__gt=extension_start,
    ).filter(
        Q(status="CHECKED_IN")
        | Q(reservation_deposit__status="GUARANTEED")
    ).exclude(pk__in=allocated_reservation_ids)

    if folio.reservation_id:
        direct_reservations = direct_reservations.exclude(
            pk=folio.reservation_id
        )

    if direct_reservations.exists():
        raise ValidationError(
            "This room cannot be extended because another reservation is "
            "scheduled during the requested extension."
        )

    group_allocations = GroupReservationRoom.objects.filter(
        group_reservation__hotel=folio.hotel,
        room=room,
        status__in=["RESERVED", "CHECKED_IN"],
        check_in_date__lt=new_checkout_date,
        check_out_date__gt=extension_start,
    )
    own_group_allocation = getattr(folio, "group_allocation", None)
    if own_group_allocation is not None:
        group_allocations = group_allocations.exclude(
            pk=own_group_allocation.pk
        )

    if group_allocations.exists():
        raise ValidationError(
            "This room cannot be extended because another group occupant "
            "is scheduled during the requested extension."
        )

    conflicting_folios = Folio.objects.filter(
        hotel=folio.hotel,
        room=room,
        folio_type="ROOM",
        is_closed=False,
        check_in_at__date__lt=new_checkout_date,
    ).filter(
        Q(check_out_at__isnull=True)
        | Q(check_out_at__date__gt=extension_start)
    ).exclude(pk=folio.pk)

    if conflicting_folios.exists():
        raise ValidationError(
            "This room has another active stay and cannot be extended."
        )


def create_extension_charges(
    folio,
    first_charge_date,
    additional_nights,
    charged_by=None,
):
    from billing.services.room_pricing import create_room_night_charge

    for night_number in range(additional_nights):
        charge_date = first_charge_date + timedelta(days=night_number)
        create_room_night_charge(
            folio=folio,
            charge_date=charge_date,
            charged_by=charged_by,
        )


def update_checkout_date(
    folio,
    new_checkout,
):
    folio.check_out_at = new_checkout

    folio.save(
        update_fields=[
            "check_out_at",
        ]
    )


@transaction.atomic
def extend_guest_stay(
    room,
    new_checkout,
    charged_by=None,
):
    active_folio = get_active_folio(room)
    # Lock the folio so an extension cannot race Night Audit or another
    # extension and leave the room-night cursor out of sync.
    try:
        folio = Folio.objects.select_for_update().get(
            pk=active_folio.pk,
            is_closed=False,
        )
    except Folio.DoesNotExist:
        raise ValidationError("No active stay found.")

    validate_extension(
        folio,
        new_checkout,
    )

    new_checkout_date = parse_checkout_date(
        new_checkout,
    )

    (
        additional_nights,
        current_checkout_date,
    ) = get_additional_nights(
        folio,
        new_checkout_date,
    )

    new_checkout_datetime = build_checkout_datetime(
        new_checkout_date,
    )

    # Validate before creating any charges. The transaction guarantees that
    # a rejected extension leaves both the folio and its ledger unchanged.
    validate_extension_room_availability(
        folio,
        new_checkout_date,
    )

    create_extension_charges(
        folio=folio,
        first_charge_date=current_checkout_date,
        additional_nights=additional_nights,
        charged_by=charged_by,
    )

    # Extension nights are charged immediately. Advance the cursor through
    # the final night now charged so the next Night Audit cannot charge them
    # a second time.
    folio.last_room_charge_date = (
        current_checkout_date + timedelta(days=additional_nights - 1)
    )
    folio.save(update_fields=["last_room_charge_date"])

    update_checkout_date(
        folio,
        new_checkout_datetime,
    )

    from wifi.services.vouchers import extend_room_stay_wifi_voucher
    extend_room_stay_wifi_voucher(folio=folio)

    # Keep the date used by future availability checks aligned with the
    # latest scheduled checkout. A multi-room parent Reservation is shared
    # by its allocations, so only update its date for a one-room booking.
    if folio.reservation_id and folio.reservation.number_of_rooms == 1:
        reservation = folio.reservation.__class__.objects.select_for_update().get(
            pk=folio.reservation_id
        )
        reservation.check_out_date = new_checkout_date
        reservation.save(update_fields=["check_out_date"])

    ordinary_allocation = getattr(folio, "ordinary_reservation_allocation", None)
    if ordinary_allocation is not None:
        ordinary_allocation = ordinary_allocation.__class__.objects.select_for_update().get(
            pk=ordinary_allocation.pk
        )
        ordinary_allocation.check_out_date = new_checkout_date
        ordinary_allocation.save(update_fields=["check_out_date"])

    group_allocation = getattr(folio, "group_allocation", None)
    if group_allocation is not None:
        group_allocation = group_allocation.__class__.objects.select_for_update().get(
            pk=group_allocation.pk
        )
        group_allocation.check_out_date = new_checkout_date
        group_allocation.save(update_fields=["check_out_date"])

    return folio 