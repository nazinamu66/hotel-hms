from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from billing.models import Charge, Folio, FolioRoomHistory
from billing.services.charge_allocations import charge_outstanding


def validate_checkout(folio):

    if folio.is_closed:
        raise ValidationError(
            "Folio is already closed."
        )


def can_authorise_outstanding_checkout(user):
    """Only management or the designated Head of Frontdesk may approve debt-bearing checkout."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.role in {"MANAGER", "DIRECTOR", "ADMIN"}:
        return True
    return bool(
        user.role == "FRONTDESK"
        and user.is_department_head
        and user.department_id
        and user.department.department_type == "FRONTDESK"
    )


def validate_unpaid_restaurant_pos_charges(folio):
    """
    A Restaurant POS room charge must be settled before checkout.
    General debt-checkout authorization must not bypass this operational control.
    """
    # A zero folio balance means the guest has settled the total occupant balance.
    # This also preserves compatibility with historical, non-allocated receipts.
    if folio.balance <= 0:
        return

    charges = (
        Charge.objects.filter(
            folio=folio,
            department__department_type="RESTAURANT",
            reference__startswith="POS-",
            amount__gt=0,
            billing_party="INDIVIDUAL",
        )
        .select_related("department")
    )
    for charge in charges:
        if not charge.allocation_enabled:
            raise ValidationError(
                "A historical Restaurant POS charge must be reconciled before checkout."
            )
        outstanding = charge_outstanding(charge)
        if outstanding > 0:
            raise ValidationError(
                f"Outstanding Restaurant POS bill {charge.reference}: "
                f"₦{outstanding:,.2f}. Settle or correct this bill before checkout."
            )


def validate_balance(folio, user, reason=""):
    if folio.balance <= 0:
        return False
    if not can_authorise_outstanding_checkout(user):
        raise ValidationError(
            "Outstanding balance. Manager, Director, Admin or Head of Frontdesk approval required."
        )
    if not (reason or "").strip():
        raise ValidationError(
            "A reason is required to authorise checkout with an outstanding balance."
        )
    return True


def close_folio(folio):
    # Room nights are charged at check-in, through Night Audit, or when a
    # stay is extended. Checkout records the actual departure time only;
    # it must never create another room-night charge.
    folio.check_out_at = timezone.now()
    folio.is_closed = True

    folio.save(
        update_fields=[
            "check_out_at",
            "is_closed",
        ]
    )

def update_room_status(room):

    room.status = "VACANT_DIRTY"

    room.save(
        update_fields=[
            "status",
        ]
    )

@transaction.atomic
def checkout_guest(room, user, reason=""):
    from accounts.services.access import user_can_access_hotel
    if not user_can_access_hotel(user, room.hotel):
        raise ValidationError("You do not have access to this hotel's checkout workflow.")

    # Serialize checkout against another checkout or room-level operation.
    room = room.__class__.objects.select_for_update().get(pk=room.pk)
    folio = (
        Folio.objects.select_for_update()
        .filter(
            folio_type="ROOM",
            room=room,
            hotel=room.hotel,
            is_closed=False,
        )
        .first()
    )
    if folio is None:
        raise ValidationError("No active stay found.")

    validate_checkout(folio)

    # Restaurant POS room charges are never bypassed by the general
    # outstanding-balance checkout authorization.
    validate_unpaid_restaurant_pos_charges(folio)

    # Company-billed room nights are excluded from folio.balance; only the
    # occupant-responsible balance is subject to the normal checkout rule.
    requires_authorization = validate_balance(folio, user, reason)
    if requires_authorization:
        from billing.models import FolioCheckoutAuthorization
        authorization = FolioCheckoutAuthorization(
            folio=folio,
            outstanding_balance=folio.balance,
            reason=reason.strip(),
            approved_by=user,
        )
        authorization.full_clean()
        authorization.save()

    close_folio(folio)

    from wifi.services.vouchers import revoke_room_stay_wifi_voucher
    revoke_room_stay_wifi_voucher(folio=folio, hotel=room.hotel)

    close_room_history(folio)

    from billing.services.group_reservations import mark_group_allocation_checked_out
    mark_group_allocation_checked_out(folio)

    ordinary_allocation = (
        getattr(folio, "ordinary_reservation_allocation", None)
    )
    if ordinary_allocation is not None:
        ordinary_allocation.status = "CHECKED_OUT"
        ordinary_allocation.save(update_fields=["status"])
        from frontdesk.workflows.reservation_allocations import sync_ordinary_reservation_status
        sync_ordinary_reservation_status(ordinary_allocation.reservation)

    update_room_status(room)

    return folio

def close_room_history(folio):

    history = (
        folio.room_history
        .filter(
            ended_at__isnull=True,
        )
        .order_by("-assigned_at")
        .first()
    )

    if history:
        history.ended_at = folio.check_out_at

        history.save(
            update_fields=[
                "ended_at",
            ]
        )