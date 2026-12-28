from decimal import Decimal, ROUND_DOWN

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounting.services.journal import record_transaction

from billing.models import (
    GuestDeposit,
    Reservation,
    ReservationDeposit,
    GuestDepositTransaction,
    GroupReservationRoom,

)


GUARANTEE_PERCENTAGE = Decimal("0.20")


def calculate_reservation_value(
    nightly_rate,
    number_of_rooms,
    number_of_nights,
):
    if nightly_rate is None or nightly_rate <= 0:
        raise ValidationError(
            "A valid nightly rate is required."
        )

    if number_of_rooms < 1:
        raise ValidationError(
            "Number of rooms must be at least 1."
        )

    if number_of_nights < 1:
        raise ValidationError(
            "Number of nights must be at least 1."
        )

    return (
        nightly_rate
        * number_of_rooms
        * number_of_nights
    ).quantize(
        Decimal("0.01"),
        rounding=ROUND_DOWN,
    )


def calculate_required_guarantee(
    first_night_amount,
):
    """Return the full negotiated first-night amount required to guarantee a booking."""
    if first_night_amount <= 0:
        raise ValidationError(
            "First-night reservation amount must be greater than zero."
        )

    return Decimal(first_night_amount).quantize(
        Decimal("0.01"),
        rounding=ROUND_DOWN,
    )


def get_reservation_cancellation_forfeiture_percentage(check_in_date, at=None):
    """
    Return the forfeiture percentage for a cancellation, using hotel-local time.

    Before 2:00 PM on arrival day: 0%.
    2:00 PM–3:59 PM: 20%.
    4:00 PM–7:59 PM: 30%.
    8:00 PM onward, including later dates: 100%.
    """
    local_at = timezone.localtime(at) if at is not None else timezone.localtime()
    if local_at.date() < check_in_date:
        return Decimal("0.00")
    if local_at.date() > check_in_date:
        return Decimal("1.00")

    minute_of_day = local_at.hour * 60 + local_at.minute
    if minute_of_day < 14 * 60:
        return Decimal("0.00")
    if minute_of_day < 16 * 60:
        return Decimal("0.20")
    if minute_of_day < 20 * 60:
        return Decimal("0.30")
    return Decimal("1.00")


def calculate_cancellation_deadline(
    check_in_date,
):
    """
    Hotel reservation check-in boundary:
        12:00 PM local hotel time.

    Cancellation deadline:
        24 hours before check-in.
    """

    check_in_datetime = timezone.make_aware(
        timezone.datetime.combine(
            check_in_date,
            timezone.datetime.min.time(),
        )
    ).replace(
        hour=12,
        minute=0,
        second=0,
        microsecond=0,
    )

    return check_in_datetime - timezone.timedelta(
        hours=24
    )


def get_active_reservation_allocations(
    guest_deposit,
    exclude_reservation_deposit_id=None,
):
    allocations = (
        ReservationDeposit.objects
        .filter(
            guest_deposit=guest_deposit,
            status="GUARANTEED",
        )
    )

    if exclude_reservation_deposit_id:
        allocations = allocations.exclude(
            id=exclude_reservation_deposit_id
        )

    total = (
        allocations.aggregate_total
        if hasattr(allocations, "aggregate_total")
        else None
    )

    if total is not None:
        return total

    from django.db.models import Sum

    total = allocations.aggregate(
        total=Sum("allocated_amount")
    )["total"]

    return total or Decimal("0.00")

@transaction.atomic
def allocate_pending_reservation_guarantees(
    guest,
    hotel,
    user,
):
    """
    Allocate newly available guest deposit funds to pending
    reservations in oldest-first order.

    This only earmarks existing GuestDeposit.balance.
    It does not move money or create accounting entries.
    """

    guest_deposit = (
        GuestDeposit.objects
        .select_for_update()
        .filter(
            guest=guest,
            hotel=hotel,
        )
        .first()
    )

    if not guest_deposit:
        return []

    from django.db.models import Sum

    pending_reservations = (
        Reservation.objects
        .filter(
            guest=guest,
            hotel=hotel,
            status="RESERVED",
            reservation_deposit__status="PENDING",
        )
        .select_related(
            "room_category",
            "reservation_deposit",
        )
        .order_by(
            "created_at",
            "id",
        )
    )

    guaranteed = []

    for reservation in pending_reservations:

        allocated_elsewhere = (
            ReservationDeposit.objects
            .filter(
                guest_deposit=guest_deposit,
                status="GUARANTEED",
            )
            .aggregate(
                total=Sum("allocated_amount")
            )["total"]
            or Decimal("0.00")
        )

        available_balance = (
            guest_deposit.balance
            - allocated_elsewhere
        )

        if available_balance < (
            reservation.reservation_deposit.required_amount
        ):
            break

        reservation_deposit = (
            reservation.reservation_deposit
        )

        reservation_deposit.allocated_amount = (
            reservation_deposit.required_amount
        )

        reservation_deposit.status = "GUARANTEED"

        reservation_deposit.save(
            update_fields=[
                "allocated_amount",
                "status",
                "updated_at",
            ]
        )

        guaranteed.append(
            reservation_deposit
        )

    return guaranteed


@transaction.atomic
def create_reservation_guarantee(
    reservation,
    user,
):
    """
    Create or update the reservation guarantee allocation.

    The allocation is an earmark only.

    It does NOT:
        - reduce GuestDeposit.balance
        - create a GuestDepositTransaction
        - create an accounting journal

    A reservation becomes GUARANTEED only when the
    guest has the full negotiated first-night amount
    available in their deposit.
    """

    if not reservation:
        raise ValidationError(
            "Reservation is required."
        )

    if reservation.status != "RESERVED":
        raise ValidationError(
            "Only reserved reservations can be guaranteed."
        )

    if not reservation.guest:
        raise ValidationError(
            "Reservation has no guest."
        )

    if reservation.number_of_rooms < 1:
        raise ValidationError(
            "Reservation must contain at least one room."
        )

    if reservation.check_out_date <= reservation.check_in_date:
        raise ValidationError(
            "Reservation check-out date must be after check-in date."
        )

    # Corporate reservations use the agreed rate for guarantee valuation
    # when the occupant, rather than the company, is responsible for the room.
    allocation = None
    try:
        allocation = reservation.group_allocation
    except GroupReservationRoom.DoesNotExist:
        allocation = None

    negotiated_rate_applied = False
    if allocation is not None and allocation.negotiated_nightly_rate is not None:
        nightly_rate = allocation.negotiated_nightly_rate
        negotiated_rate_applied = True
    elif allocation is not None:
        from billing.models import GroupReservationRate
        negotiated = GroupReservationRate.objects.filter(
            group_reservation=allocation.group_reservation,
            room_category=allocation.room_category,
        ).first()
        if negotiated is not None:
            nightly_rate = negotiated.nightly_rate
        else:
            rate = getattr(reservation.room_category, "rate", None)
            if not rate or not rate.is_active:
                raise ValidationError("No active rate for this room category.")
            nightly_rate = rate.price_per_night
    elif reservation.negotiated_nightly_rate is not None:
        nightly_rate = reservation.negotiated_nightly_rate
        negotiated_rate_applied = True
    else:
        nightly_rate = reservation.booked_nightly_rate
        if nightly_rate is None:
            rate = getattr(reservation.room_category, "rate", None)
            if not rate or not rate.is_active:
                raise ValidationError("No active rate for this room category.")
            nightly_rate = rate.price_per_night

    discount_percent = Decimal(getattr(reservation, "room_discount_percent", 0) or 0)
    if discount_percent and not negotiated_rate_applied:
        if allocation is not None:
            raise ValidationError("Receptionist discounts cannot be combined with negotiated group rates.")
        nightly_rate = (
            Decimal(nightly_rate) * (Decimal("100") - discount_percent) / Decimal("100")
        ).quantize(Decimal("0.01"), rounding=ROUND_DOWN)

    number_of_nights = (
        reservation.check_out_date
        - reservation.check_in_date
    ).days

    reservation_value = calculate_reservation_value(
        nightly_rate=nightly_rate,
        number_of_rooms=reservation.number_of_rooms,
        number_of_nights=number_of_nights,
    )

    first_night_amount = calculate_reservation_value(
        nightly_rate=nightly_rate,
        number_of_rooms=reservation.number_of_rooms,
        number_of_nights=1,
    )
    required_amount = calculate_required_guarantee(
        first_night_amount=first_night_amount,
    )

    cancellation_deadline = calculate_cancellation_deadline(
        reservation.check_in_date,
    )

    hotel = reservation.hotel

    if reservation.guest.hotel_id != hotel.id:
        raise ValidationError(
            "Reservation guest does not belong to this hotel."
        )

    guest_deposit = (
        GuestDeposit.objects
        .select_for_update()
        .get_or_create(
            guest=reservation.guest,
            hotel=hotel,
            defaults={
                "balance": Decimal("0.00"),
            },
        )[0]
    )

    reservation_deposit = (
        ReservationDeposit.objects
        .select_for_update()
        .filter(
            reservation=reservation,
        )
        .first()
    )

    if reservation_deposit:
        if reservation_deposit.status not in (
            "PENDING",
            "GUARANTEED",
        ):
            raise ValidationError(
                "This reservation guarantee cannot be modified."
            )

    active_allocations = (
        ReservationDeposit.objects
        .filter(
            guest_deposit=guest_deposit,
            status="GUARANTEED",
        )
    )

    if reservation_deposit:
        active_allocations = active_allocations.exclude(
            id=reservation_deposit.id
        )

    from django.db.models import Sum

    allocated_elsewhere = (
        active_allocations.aggregate(
            total=Sum("allocated_amount")
        )["total"]
        or Decimal("0.00")
    )

    available_balance = (
        guest_deposit.balance
        - allocated_elsewhere
    )

    if available_balance < 0:
        available_balance = Decimal("0.00")

    if available_balance < required_amount:
        if reservation_deposit:
            reservation_deposit.nightly_rate = nightly_rate
            reservation_deposit.number_of_rooms = (
                reservation.number_of_rooms
            )
            reservation_deposit.number_of_nights = (
                number_of_nights
            )
            reservation_deposit.reservation_value = (
                reservation_value
            )
            reservation_deposit.required_amount = (
                required_amount
            )
            reservation_deposit.allocated_amount = (
                Decimal("0.00")
            )
            reservation_deposit.cancellation_deadline = (
                cancellation_deadline
            )
            reservation_deposit.status = "PENDING"

            reservation_deposit.save(
                update_fields=[
                    "nightly_rate",
                    "number_of_rooms",
                    "number_of_nights",
                    "reservation_value",
                    "required_amount",
                    "allocated_amount",
                    "cancellation_deadline",
                    "status",
                    "updated_at",
                ]
            )

        else:
            reservation_deposit = (
                ReservationDeposit.objects.create(
                    reservation=reservation,
                    guest_deposit=guest_deposit,
                    nightly_rate=nightly_rate,
                    number_of_rooms=reservation.number_of_rooms,
                    number_of_nights=number_of_nights,
                    reservation_value=reservation_value,
                    required_amount=required_amount,
                    allocated_amount=Decimal("0.00"),
                    cancellation_deadline=cancellation_deadline,
                    status="PENDING",
                )
            )

        return reservation_deposit

    if reservation_deposit:
        reservation_deposit.nightly_rate = nightly_rate
        reservation_deposit.number_of_rooms = (
            reservation.number_of_rooms
        )
        reservation_deposit.number_of_nights = (
            number_of_nights
        )
        reservation_deposit.reservation_value = (
            reservation_value
        )
        reservation_deposit.required_amount = (
            required_amount
        )
        reservation_deposit.allocated_amount = (
            required_amount
        )
        reservation_deposit.cancellation_deadline = (
            cancellation_deadline
        )
        reservation_deposit.status = "GUARANTEED"

        reservation_deposit.save(
            update_fields=[
                "nightly_rate",
                "number_of_rooms",
                "number_of_nights",
                "reservation_value",
                "required_amount",
                "allocated_amount",
                "cancellation_deadline",
                "status",
                "updated_at",
            ]
        )

    else:
        reservation_deposit = (
            ReservationDeposit.objects.create(
                reservation=reservation,
                guest_deposit=guest_deposit,
                nightly_rate=nightly_rate,
                number_of_rooms=reservation.number_of_rooms,
                number_of_nights=number_of_nights,
                reservation_value=reservation_value,
                required_amount=required_amount,
                allocated_amount=required_amount,
                cancellation_deadline=cancellation_deadline,
                status="GUARANTEED",
            )
        )

    return reservation_deposit

def _cancel_linked_group_allocation(reservation):
    """Release a cancelled corporate occupant's room from the group roster."""
    allocation = (
        GroupReservationRoom.objects.select_for_update()
        .select_related("group_reservation")
        .filter(reservation=reservation)
        .first()
    )
    if allocation is None or allocation.status != "RESERVED":
        return

    allocation.status = "CANCELLED"
    allocation.room = None
    allocation.save(update_fields=["status", "room"])

    reservation.room = None
    reservation.save(update_fields=["room"])

    from billing.services.group_reservations import sync_group_reservation_status
    sync_group_reservation_status(allocation.group_reservation)


@transaction.atomic
def cancel_reservation(
    reservation,
    user,
):
    """
    Cancel a reservation and release its room immediately.

    Only the negotiated first night is subject to cancellation forfeiture.
    The percentage is determined from the cancellation timestamp in hotel-local
    time: 20% from 2 PM, 30% from 4 PM, and 100% from 8 PM on arrival day.
    Before 2 PM the guarantee is released without forfeiture. A cancellation
    after the scheduled arrival date forfeits 100% of the first-night amount.

    A booking that never met the full first-night guarantee threshold has no
    forfeiture. Room inventory is released immediately and is not marked dirty.
    """
    if not reservation:
        raise ValidationError("Reservation is required.")

    reservation = (
        Reservation.objects
        .select_for_update()
        .select_related("guest", "hotel")
        .get(pk=reservation.pk)
    )
    if reservation.status != "RESERVED":
        raise ValidationError("Only RESERVED reservations can be cancelled.")

    reservation_deposit = (
        ReservationDeposit.objects
        .select_for_update()
        .select_related("guest_deposit")
        .filter(reservation=reservation)
        .first()
    )

    forfeited_amount = Decimal("0.00")
    released_amount = Decimal("0.00")
    if reservation_deposit:
        if reservation_deposit.status == "GUARANTEED":
            deposit = GuestDeposit.objects.select_for_update().get(
                pk=reservation_deposit.guest_deposit_id
            )
            first_night_amount = calculate_reservation_value(
                nightly_rate=reservation_deposit.nightly_rate,
                number_of_rooms=reservation_deposit.number_of_rooms,
                number_of_nights=1,
            )
            earmarked_amount = reservation_deposit.allocated_amount or Decimal("0.00")

            # Older records may still carry the previous 20%-of-stay earmark.
            # They are not treated as guaranteed under the new policy unless
            # the full first-night amount is actually available to this booking.
            from django.db.models import Sum
            other_allocations = (
                ReservationDeposit.objects
                .filter(
                    guest_deposit=deposit,
                    status="GUARANTEED",
                )
                .exclude(pk=reservation_deposit.pk)
                .aggregate(total=Sum("allocated_amount"))["total"]
                or Decimal("0.00")
            )
            available_for_this_booking = deposit.balance - other_allocations
            fully_secured = (
                earmarked_amount >= first_night_amount
                and available_for_this_booking >= first_night_amount
            )

            if fully_secured:
                percentage = get_reservation_cancellation_forfeiture_percentage(
                    reservation.check_in_date
                )
                forfeited_amount = (
                    first_night_amount * percentage
                ).quantize(Decimal("0.01"), rounding=ROUND_DOWN)

            if forfeited_amount > 0:
                if deposit.balance < forfeited_amount:
                    raise ValidationError(
                        "Guest deposit balance is below the calculated forfeiture. "
                        "No cancellation financial entry was posted."
                    )
                deposit.balance -= forfeited_amount
                deposit.save(update_fields=["balance", "updated_at"])
                reference = f"RESERVATION-{reservation.pk}-FORFEIT"
                GuestDepositTransaction.objects.create(
                    deposit=deposit,
                    transaction_type="FORFEITED",
                    amount=forfeited_amount,
                    reference=reference,
                    note=(
                        f"Automatic cancellation forfeiture for Reservation "
                        f"#{reservation.pk}; {percentage * 100:.0f}% of the "
                        f"negotiated first-night amount."
                    ),
                    created_by=user,
                    reservation=reservation,
                )
                record_transaction(
                    debit_system_key="guest_deposits",
                    credit_system_key="other_revenue",
                    amount=forfeited_amount,
                    description=(
                        f"Cancellation forfeiture for Reservation #{reservation.pk} "
                        f"({percentage * 100:.0f}% of first night)"
                    ),
                    hotel=reservation.hotel,
                    created_by=user,
                    entry_type="NORMAL",
                    reference=reference,
                )
                reservation_deposit.status = "FORFEITED"
            else:
                released_amount = earmarked_amount
                reservation_deposit.status = "RELEASED"

            reservation_deposit.allocated_amount = Decimal("0.00")
            reservation_deposit.save(update_fields=[
                "status", "allocated_amount", "updated_at",
            ])
        elif reservation_deposit.status == "PENDING":
            reservation_deposit.allocated_amount = Decimal("0.00")
            reservation_deposit.status = "RELEASED"
            reservation_deposit.save(update_fields=[
                "allocated_amount", "status", "updated_at",
            ])
        else:
            raise ValidationError(
                "This reservation guarantee has already been processed."
            )

    reservation.status = "CANCELLED"
    reservation.save(update_fields=["status"])
    reservation.room_allocations.filter(status="RESERVED").update(
        status="CANCELLED"
    )
    _cancel_linked_group_allocation(reservation)

    newly_guaranteed = []
    if reservation_deposit:
        newly_guaranteed = allocate_pending_reservation_guarantees(
            guest=reservation.guest,
            hotel=reservation.hotel,
            user=user,
        )

    return {
        "reservation": reservation,
        "reservation_deposit": reservation_deposit,
        "cancelled": True,
        "forfeiture_review_required": False,
        "forfeited_amount": forfeited_amount,
        "released_amount": released_amount,
        "newly_guaranteed": newly_guaranteed,
    }


@transaction.atomic
def decide_reservation_guarantee_review(review, user, decision, reason):
    """Apply an authorised release/forfeiture decision with accounting audit."""
    from billing.models import ReservationGuaranteeReview

    review = (
        ReservationGuaranteeReview.objects
        .select_for_update()
        .select_related(
            "reservation_deposit__reservation",
            "reservation_deposit__guest_deposit",
            "reservation_deposit__reservation__hotel",
        )
        .get(pk=review.pk)
    )
    if review.status != "PENDING":
        raise ValidationError("This guarantee review has already been decided.")
    if decision not in ("RELEASED", "FORFEITED"):
        raise ValidationError("Select a valid management decision.")
    if not reason or not reason.strip():
        raise ValidationError("Management decision reason is required.")

    allocation = review.reservation_deposit
    deposit = GuestDeposit.objects.select_for_update().get(
        pk=allocation.guest_deposit_id
    )
    amount = Decimal("0.00")

    if decision == "FORFEITED":
        reservation = allocation.reservation
        now = timezone.localtime()
        forfeiture_cutoff_reached = (
            now.date() > reservation.check_in_date
            or (
                now.date() == reservation.check_in_date
                and (now.hour, now.minute) >= (16, 0)
            )
        )
        if not forfeiture_cutoff_reached:
            raise ValidationError(
                "A guarantee cannot be forfeited before 4:00 PM on the "
                "reservation arrival date. It remains protected for review."
            )
        first_night_amount = calculate_reservation_value(
            nightly_rate=allocation.nightly_rate,
            number_of_rooms=allocation.number_of_rooms,
            number_of_nights=1,
        )
        percentage = get_reservation_cancellation_forfeiture_percentage(
            reservation.check_in_date,
            at=review.requested_at,
        )
        if percentage <= 0:
            raise ValidationError(
                "The cancellation occurred before the 2:00 PM forfeiture window."
            )
        amount = (
            first_night_amount * percentage
        ).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        from django.db.models import Sum
        other_allocations = (
            ReservationDeposit.objects
            .filter(guest_deposit=deposit, status="GUARANTEED")
            .exclude(pk=allocation.pk)
            .aggregate(total=Sum("allocated_amount"))["total"]
            or Decimal("0.00")
        )
        if deposit.balance - other_allocations < first_night_amount:
            raise ValidationError(
                "The full negotiated first-night amount is not available for this "
                "reservation; no forfeiture was posted."
            )
        if deposit.balance < amount:
            raise ValidationError(
                "The guest deposit balance is below the proposed forfeiture. "
                "No financial entry has been posted."
            )
        deposit.balance -= amount
        deposit.save(update_fields=["balance", "updated_at"])
        GuestDepositTransaction.objects.create(
            deposit=deposit,
            transaction_type="FORFEITED",
            amount=amount,
            reference=f"RESERVATION-{allocation.reservation_id}-FORFEIT",
            note=(
                f"Management-approved guarantee forfeiture for cancelled "
                f"Reservation #{allocation.reservation_id}. {reason.strip()}"
            ),
            created_by=user,
            reservation=allocation.reservation,
        )
        record_transaction(
            debit_system_key="guest_deposits",
            credit_system_key="other_revenue",
            amount=amount,
            description=(
                f"Management-approved reservation guarantee forfeiture "
                f"for Reservation #{allocation.reservation_id}"
            ),
            hotel=allocation.reservation.hotel,
            created_by=user,
            entry_type="NORMAL",
            reference=f"RESERVATION-{allocation.reservation_id}-FORFEIT",
        )
        allocation.status = "FORFEITED"
    else:
        allocation.status = "RELEASED"

    allocation.allocated_amount = Decimal("0.00")
    allocation.save(update_fields=["status", "allocated_amount", "updated_at"])

    review.status = decision
    review.reviewed_by = user
    review.reviewed_at = timezone.now()
    review.decision_reason = reason.strip()
    review.forfeited_amount = amount
    review.save(update_fields=[
        "status", "reviewed_by", "reviewed_at",
        "decision_reason", "forfeited_amount",
    ])

    allocate_pending_reservation_guarantees(
        guest=allocation.reservation.guest,
        hotel=allocation.reservation.hotel,
        user=user,
    )
    return review

@transaction.atomic
def reverse_reservation_guarantee_forfeiture(original_transaction, user, reason):
    """Credit a previously forfeited guarantee; preserve the original audit record."""
    from billing.models import GuestDepositTransaction

    original = (
        GuestDepositTransaction.objects
        .select_for_update()
        .select_related("deposit__guest", "deposit__hotel", "reservation")
        .get(pk=getattr(original_transaction, "pk", original_transaction))
    )
    if original.transaction_type != "FORFEITED":
        raise ValidationError("Only an original forfeiture transaction can be reversed.")
    if not reason or not reason.strip():
        raise ValidationError("A management reversal reason is required.")
    if GuestDepositTransaction.objects.filter(reverses=original).exists():
        raise ValidationError("This forfeiture has already been reversed.")

    reservation = original.reservation
    if reservation is None:
        prefix, suffix = "RESERVATION-", "-FORFEIT"
        reference = original.reference or ""
        if not (reference.startswith(prefix) and reference.endswith(suffix)):
            raise ValidationError("This historical forfeiture cannot be matched safely to a reservation.")
        reservation_id = reference[len(prefix):-len(suffix)]
        if not reservation_id.isdigit():
            raise ValidationError("This historical forfeiture has an invalid reservation reference.")
        reservation = Reservation.objects.filter(
            pk=int(reservation_id),
            hotel_id=original.deposit.hotel_id,
            guest_id=original.deposit.guest_id,
        ).first()
    if reservation is None:
        raise ValidationError("The original forfeiture has no verifiable matching reservation.")

    allocation = (
        ReservationDeposit.objects.select_for_update()
        .filter(reservation=reservation, guest_deposit=original.deposit, status="FORFEITED")
        .first()
    )
    if allocation is None:
        raise ValidationError("The reservation guarantee is not in a forfeited state; no reversal was posted.")

    amount = Decimal(original.amount or "0.00")
    if amount <= 0:
        raise ValidationError("The original forfeiture amount is invalid.")

    deposit = GuestDeposit.objects.select_for_update().get(pk=original.deposit_id)
    deposit.balance += amount
    deposit.save(update_fields=["balance", "updated_at"])

    reversal_reference = f"{original.reference}-REVERSAL"[:100]
    reversal = GuestDepositTransaction.objects.create(
        deposit=deposit,
        transaction_type="FORFEITURE_REVERSAL",
        amount=amount,
        reservation=reservation,
        reverses=original,
        reference=reversal_reference,
        note=f"Management reversal of forfeiture transaction #{original.pk} for Reservation #{reservation.pk}. {reason.strip()}",
        created_by=user,
    )
    record_transaction(
        debit_system_key="other_revenue",
        credit_system_key="guest_deposits",
        amount=amount,
        description=f"Reversal of reservation guarantee forfeiture for Reservation #{reservation.pk}",
        hotel=reservation.hotel,
        created_by=user,
        entry_type="NORMAL",
        reference=reversal_reference,
    )

    allocation.status = "RELEASED"
    allocation.allocated_amount = Decimal("0.00")
    allocation.save(update_fields=["status", "allocated_amount", "updated_at"])
    allocate_pending_reservation_guarantees(
        guest=reservation.guest,
        hotel=reservation.hotel,
        user=user,
    )
    return reversal

