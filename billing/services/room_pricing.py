from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError

from billing.models import Charge, GroupReservationRate, GroupReservationRoom


def get_room_night_pricing(folio):
    """
    Return (allocation, amount, source, billing_party).

    Occupant-specific rate overrides group/category rate. The ordinary
    category rate remains the fallback for existing and unpriced bookings.
    """
    allocation = None
    try:
        allocation = folio.group_allocation
    except GroupReservationRoom.DoesNotExist:
        # Ordinary individual folio; no corporate allocation is linked.
        allocation = None

    if allocation is not None:
        if allocation.negotiated_nightly_rate is not None:
            return (
                allocation,
                Decimal(allocation.negotiated_nightly_rate),
                "OVERRIDE",
                allocation.group_reservation.room_billing_party,
            )

        negotiated = GroupReservationRate.objects.filter(
            group_reservation=allocation.group_reservation,
            room_category=allocation.room_category,
        ).first()
        if negotiated is not None:
            return (
                allocation,
                Decimal(negotiated.nightly_rate),
                "GROUP",
                allocation.group_reservation.room_billing_party,
            )

    # Ordinary reservations retain the standard category rate agreed
    # at booking. Later management rate changes must affect new bookings,
    # not silently reprice an existing guest's reservation.
    reservation_rate = (
        getattr(folio.reservation, "booked_nightly_rate", None)
        if allocation is None and folio.reservation_id
        else None
    )
    if reservation_rate is not None:
        return allocation, Decimal(reservation_rate), "STANDARD", "INDIVIDUAL"

    standard_rate = getattr(folio.room.category, "rate", None)
    if not standard_rate or not standard_rate.is_active:
        raise ValidationError("No active rate for this room category.")

    billing_party = (
        allocation.group_reservation.room_billing_party
        if allocation is not None
        else "INDIVIDUAL"
    )
    return allocation, Decimal(standard_rate.price_per_night), "STANDARD", billing_party


def create_room_night_charge(*, folio, charge_date, charged_by=None):
    """Create and post one room-night charge with immutable pricing metadata."""
    if not folio.room or not folio.room.category:
        raise ValidationError("Room or category missing.")

    allocation, original_rate, source, billing_party = get_room_night_pricing(folio)
    discount_percent = Decimal(getattr(folio, "room_discount_percent", 0) or 0)
    negotiated_rate = getattr(folio, "negotiated_nightly_rate", None)

    # A custom individual rate is considered only when there is no group
    # allocation. The corporate/group calculation above remains authoritative.
    if allocation is None and negotiated_rate is not None:
        try:
            negotiated_rate = Decimal(str(negotiated_rate))
        except Exception:
            raise ValidationError("Invalid negotiated nightly rate.")
        if negotiated_rate <= 0:
            raise ValidationError("Negotiated nightly rate must be greater than zero.")
        if not getattr(folio, "negotiated_rate_reason", "").strip():
            raise ValidationError("A reason is required for an individually negotiated nightly rate.")
        if negotiated_rate >= original_rate:
            raise ValidationError("Negotiated rate must be below the current standard room rate.")
        original_rate = original_rate
        source = "OVERRIDE"

    if negotiated_rate is not None and allocation is not None:
        # Group allocations retain their own negotiated-rate source and controls.
        negotiated_rate = None

    if negotiated_rate is not None and discount_percent:
        raise ValidationError("A negotiated nightly rate cannot be combined with a receptionist discount.")

    if discount_percent not in (
        Decimal("0.00"), Decimal("5.00"), Decimal("10.00"), Decimal("15.00")
    ):
        raise ValidationError("Room discount must be 0%, 5%, 10% or 15%.")

    if allocation is not None and discount_percent:
        raise ValidationError("Receptionist discounts cannot be combined with negotiated group or occupant rates.")

    if discount_percent and not getattr(folio, "room_discount_reason", "").strip():
        raise ValidationError("A reason is required when applying a room discount.")

    discount_amount = (original_rate * discount_percent / Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    amount = (
        negotiated_rate
        if allocation is None and negotiated_rate is not None
        else original_rate - discount_amount
    )
    if amount <= 0:
        raise ValidationError("Room-night rate must be greater than zero.")

    from inventory.models import Department
    department = Department.objects.filter(
        hotel=folio.hotel,
        department_type="FRONTDESK",
        is_active=True,
    ).first()
    if department is None:
        raise ValidationError("No active Frontdesk department is configured for this hotel.")

    charge = Charge.objects.create(
        folio=folio,
        description=f"Room charge – {charge_date}",
        department=department,
        amount=amount,
        reference=f"ROOM-{folio.room.room_number}-{charge_date}",
        billing_party=billing_party,
        group_room_allocation=allocation,
        room_night_date=charge_date,
        room_rate=amount,
        room_rate_source=source,
        original_room_rate=original_rate,
        discount_percentage=discount_percent,
    )

    from accounting.services.postings.room_charge import post_room_charge
    post_room_charge(
        folio,
        charge.amount,
        charged_by,
        reference=f"ROOM-CHARGE-{charge.pk}",
    )

    # Log discounted individual stays against the exact room-night charge.
    # Corporate/group allocations are deliberately excluded.
    if allocation is None and (discount_percent > 0 or negotiated_rate is not None):
        from billing.models import IndividualRoomRateException
        applied_by = (
            folio.negotiated_rate_applied_by
            if negotiated_rate is not None
            else folio.room_discount_applied_by
        ) or charged_by
        reason = (
            folio.negotiated_rate_reason
            if negotiated_rate is not None
            else folio.room_discount_reason
        )
        if applied_by is None:
            raise ValidationError("A staff user is required to audit an individual room-rate exception.")
        if not (reason or "").strip():
            raise ValidationError("A reason is required for an individual room-rate exception.")
        IndividualRoomRateException.objects.create(
            hotel=folio.hotel,
            reservation=folio.reservation,
            folio=folio,
            charge=charge,
            guest=folio.guest,
            room=folio.room,
            applied_by=applied_by,
            standard_rate=original_rate,
            agreed_rate=amount,
            discount_percent=discount_percent,
            reason=reason.strip(),
        )
    return charge
