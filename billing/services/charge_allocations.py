from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from billing.models import Charge, ChargePaymentAllocation, Folio, Payment


ZERO = Decimal("0.00")


def _allocated_to_charge(charge):
    return (
        ChargePaymentAllocation.objects.filter(charge=charge)
        .aggregate(total=Sum("amount"))["total"] or ZERO
    )


def _allocated_from_payment(payment):
    return (
        ChargePaymentAllocation.objects.filter(payment=payment)
        .aggregate(total=Sum("amount"))["total"] or ZERO
    )


def charge_outstanding(charge):
    """Outstanding amount covered by the new allocation ledger."""
    if charge.amount <= 0 or not charge.allocation_enabled or charge.billing_party != "INDIVIDUAL":
        return ZERO
    return max(charge.amount - _allocated_to_charge(charge), ZERO)


def payment_unallocated(payment):
    """Unallocated portion of a positive receipt; negative payments are excluded."""
    if payment.amount <= 0:
        return ZERO
    return max(payment.amount - _allocated_from_payment(payment), ZERO)


def _sync_pos_order_status_for_charge(charge):
    """
    Keep the stored Restaurant POS status aligned with the allocation ledger.

    Front Desk can allocate a combined folio receipt across room and POS
    charges. A POS order must therefore be synchronized by the shared
    allocation service, not only by the Restaurant's direct-payment view.
    """
    reference = charge.reference or ""
    if not reference.startswith("POS-"):
        return

    order_id = reference[4:]
    if not order_id.isdigit():
        return

    # Import lazily to avoid a billing <-> restaurant model import cycle.
    from restaurant.models import POSOrder

    order = POSOrder.objects.select_for_update().filter(
        pk=int(order_id),
        folio_id=charge.folio_id,
        department_id=charge.department_id,
    ).first()
    if not order or order.status in ("OPEN", "CANCELLED"):
        return

    target_status = "PAID" if charge_outstanding(charge) <= ZERO else "CHARGED"
    if order.status != target_status:
        order.status = target_status
        order.save(update_fields=["status"])


@transaction.atomic
def allocate_payment_fifo(payment, allocation_limit=None):
    """
    Allocate a newly received general folio payment to the oldest positive
    outstanding charges. Historical payments are deliberately not backfilled.
    """
    payment = Payment.objects.select_for_update().select_related("folio").get(pk=payment.pk)
    if payment.amount <= 0:
        raise ValidationError("Only positive payments can be allocated.")
    folio = Folio.objects.select_for_update().get(pk=payment.folio_id)
    remaining = payment_unallocated(payment)
    if allocation_limit is not None:
        remaining = min(remaining, max(Decimal(str(allocation_limit)), ZERO))
    if remaining <= 0:
        return []

    charges = (
        Charge.objects.select_for_update()
        .filter(
            folio=folio,
            amount__gt=0,
            allocation_enabled=True,
            billing_party="INDIVIDUAL",
        )
        .order_by("created_at", "id")
    )
    created = []
    for charge in charges:
        if remaining <= 0:
            break
        outstanding = charge_outstanding(charge)
        if outstanding <= 0:
            continue
        amount = min(remaining, outstanding)
        allocation = ChargePaymentAllocation.objects.create(
            charge=charge,
            payment=payment,
            amount=amount,
            allocation_type="FIFO",
            created_by=payment.collected_by,
        )
        created.append(allocation)
        _sync_pos_order_status_for_charge(charge)
        remaining -= amount
    return created


@transaction.atomic
def allocate_payment_to_charge(payment, charge):
    """Allocate a POS receipt only to the charge created for that POS order."""
    payment = Payment.objects.select_for_update().select_related("folio").get(pk=payment.pk)
    charge = Charge.objects.select_for_update().select_related("folio").get(pk=charge.pk)

    if payment.amount <= 0:
        raise ValidationError("Only positive payments can be allocated.")
    if payment.folio_id != charge.folio_id:
        raise ValidationError("Payment and charge must belong to the same folio.")
    if payment.folio.hotel_id != charge.folio.hotel_id:
        raise ValidationError("Payment and charge must belong to the same hotel.")
    if charge.amount <= 0:
        raise ValidationError("Only positive charges can receive allocations.")
    if charge.billing_party != "INDIVIDUAL":
        raise ValidationError("Company-billed charges cannot receive occupant payment allocations.")
    if not charge.allocation_enabled:
        raise ValidationError("This historical charge must be reconciled before it can receive an allocation.")

    remaining_payment = payment_unallocated(payment)
    remaining_charge = charge_outstanding(charge)
    if remaining_payment <= 0:
        raise ValidationError("This payment has no unallocated balance.")
    if remaining_charge <= 0:
        raise ValidationError("This charge is already fully allocated.")
    if remaining_payment > remaining_charge:
        raise ValidationError("POS payment exceeds the outstanding amount of its matching charge.")

    allocation = ChargePaymentAllocation.objects.create(
        charge=charge,
        payment=payment,
        amount=remaining_payment,
        allocation_type="POS_DIRECT",
        created_by=payment.collected_by,
    )
    _sync_pos_order_status_for_charge(charge)
    return allocation


def get_charge_allocation_status(charge):
    allocated = _allocated_to_charge(charge)
    return {
        "reconciled": charge.allocation_enabled,
        "allocated": allocated,
        "outstanding": max(charge.amount - allocated, ZERO) if charge.allocation_enabled else None,
    }
