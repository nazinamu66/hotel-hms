from datetime import datetime, time, timedelta
from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone

from billing.models import Charge, Department, Folio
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