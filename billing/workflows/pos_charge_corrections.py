from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from billing.models import Charge, ChargePaymentAllocation, Folio, Payment, POSChargeCorrectionRequest
from restaurant.models import POSOrder


@transaction.atomic
def create_pos_charge_correction_request(*, order, destination_type, destination_room, reason, user):
    order = POSOrder.objects.select_for_update().select_related("folio", "department__hotel").get(pk=order.pk)
    if order.status != "CHARGED" or order.is_refunded or order.is_complimentary_breakfast:
        raise ValidationError("Only an outstanding, non-refunded Restaurant room charge can be corrected.")
    if order.folio.folio_type != "ROOM":
        raise ValidationError("Only an existing room charge can be reassigned.")
    if not reason.strip():
        raise ValidationError("Enter a reason for this correction.")
    if destination_type not in ("ROOM", "WALKIN"):
        raise ValidationError("Choose a valid destination.")
    if destination_type == "ROOM":
        if not destination_room or destination_room.hotel_id != order.department.hotel_id:
            raise ValidationError("Choose a room in the same hotel.")
        if not Folio.objects.filter(room=destination_room, hotel_id=order.department.hotel_id, folio_type="ROOM", is_closed=False).exists():
            raise ValidationError("The selected room does not have an active guest folio.")
    else:
        destination_room = None

    charge = Charge.objects.select_for_update().filter(
        folio=order.folio, reference=f"POS-{order.pk}", department=order.department,
    ).first()
    if not charge or charge.amount != order.total_amount:
        raise ValidationError("The original POS charge could not be verified.")
    if not charge.allocation_enabled or charge.billing_party != "INDIVIDUAL":
        raise ValidationError("This charge is not eligible for safe POS reassignment.")

    from billing.services.charge_allocations import charge_outstanding
    outstanding = charge_outstanding(charge)
    if outstanding <= 0:
        raise ValidationError("This POS charge is already fully settled; there is no outstanding balance to move.")
    allocated = charge.amount - outstanding
    allocations = ChargePaymentAllocation.objects.filter(charge=charge)
    allocated_total = sum(allocations.values_list("amount", flat=True), start=charge.amount * 0)
    if allocated_total != allocated:
        raise ValidationError("The payment allocation history does not reconcile with this charge. Management must investigate it before correction.")
    # Any receipt allocated to this charge must be fully applied. Do not
    # transfer a bill while part of a receipt is sitting as unallocated guest
    # credit on the original folio.
    receipts = Payment.objects.filter(
        charge_allocations__charge=charge, amount__gt=0,
    ).distinct()
    for receipt in receipts:
        receipt_allocated = sum(
            ChargePaymentAllocation.objects.filter(payment=receipt).values_list("amount", flat=True),
            start=receipt.amount * 0,
        )
        if receipt_allocated != receipt.amount:
            raise ValidationError(
                "A receipt allocated to this POS bill still has unallocated credit. Management must reconcile the receipt before correcting this charge."
            )
    # Also catch legacy POS-reference receipts that have not been allocated at all.
    for receipt in Payment.objects.filter(
        folio=order.folio, reference=f"POS-{order.pk}", amount__gt=0,
    ):
        receipt_allocated = sum(
            ChargePaymentAllocation.objects.filter(payment=receipt).values_list("amount", flat=True),
            start=receipt.amount * 0,
        )
        if receipt_allocated != receipt.amount:
            raise ValidationError(
                "A POS receipt has an unallocated amount on the original folio. Management must reconcile the receipt before correcting this charge."
            )
    if POSChargeCorrectionRequest.objects.filter(pos_order=order, status__in=("PENDING", "APPROVED", "COMPLETED")).exists():
        raise ValidationError("There is already an open or completed correction request for this order.")

    return POSChargeCorrectionRequest.objects.create(
        pos_order=order,
        original_charge=charge,
        from_folio=order.folio,
        destination_type=destination_type,
        destination_room=destination_room,
        reason=reason.strip(),
        requested_by=user,
    )


@transaction.atomic
def review_pos_charge_correction(request_obj, user, approve, rejection_reason=""):
    request_obj = POSChargeCorrectionRequest.objects.select_for_update().get(pk=request_obj.pk)
    if request_obj.status != "PENDING":
        raise ValidationError("Only pending correction requests can be reviewed.")
    if not approve and not rejection_reason.strip():
        raise ValidationError("Provide a reason for rejecting this request.")
    request_obj.reviewed_by = user
    request_obj.reviewed_at = timezone.now()
    request_obj.status = "APPROVED" if approve else "REJECTED"
    request_obj.rejection_reason = "" if approve else rejection_reason.strip()
    request_obj.save(update_fields=["status", "reviewed_by", "reviewed_at", "rejection_reason"])
    return request_obj


@transaction.atomic
def execute_pos_charge_correction(request_obj, user):
    request_obj = POSChargeCorrectionRequest.objects.select_for_update().select_related(
        "pos_order__department__hotel", "from_folio", "original_charge", "destination_room",
    ).get(pk=request_obj.pk)
    if request_obj.status != "APPROVED":
        raise ValidationError("Only approved correction requests can be executed.")

    order = POSOrder.objects.select_for_update().get(pk=request_obj.pos_order_id)
    charge = Charge.objects.select_for_update().get(pk=request_obj.original_charge_id)
    if order.status != "CHARGED" or order.is_refunded:
        raise ValidationError("The POS order is no longer an outstanding charge.")
    if order.folio_id != request_obj.from_folio_id or charge.folio_id != request_obj.from_folio_id:
        raise ValidationError("The original folio has changed since this request was submitted.")
    if charge.reference != f"POS-{order.pk}" or charge.amount != order.total_amount:
        raise ValidationError("The original POS charge no longer matches the order.")
    if not charge.allocation_enabled or charge.billing_party != "INDIVIDUAL":
        raise ValidationError("The charge is no longer eligible for reassignment.")

    from billing.services.charge_allocations import charge_outstanding
    outstanding = charge_outstanding(charge)
    if outstanding <= 0 or outstanding > charge.amount:
        raise ValidationError("There is no valid outstanding balance to transfer.")

    allocations = ChargePaymentAllocation.objects.filter(charge=charge)
    paid_amount = charge.amount - outstanding
    allocated_total = sum(allocations.values_list("amount", flat=True), start=charge.amount * 0)
    if allocated_total != paid_amount:
        raise ValidationError("Payment allocations changed or no longer reconcile. Do not move this charge until it has been investigated.")
    for receipt in Payment.objects.filter(
        charge_allocations__charge=charge, amount__gt=0,
    ).distinct():
        receipt_allocated = sum(
            ChargePaymentAllocation.objects.filter(payment=receipt).values_list("amount", flat=True),
            start=receipt.amount * 0,
        )
        if receipt_allocated != receipt.amount:
            raise ValidationError("A receipt still has unapplied credit on the original folio. Reconcile it before executing this correction.")
    for receipt in Payment.objects.filter(
        folio=request_obj.from_folio, reference=f"POS-{order.pk}", amount__gt=0,
    ):
        receipt_allocated = sum(
            ChargePaymentAllocation.objects.filter(payment=receipt).values_list("amount", flat=True),
            start=receipt.amount * 0,
        )
        if receipt_allocated != receipt.amount:
            raise ValidationError("A POS receipt has not been fully allocated. Reconcile it before executing this correction.")

    if request_obj.destination_type == "ROOM":
        room = request_obj.destination_room
        if not room or room.hotel_id != order.department.hotel_id:
            raise ValidationError("The destination room is invalid for this hotel.")
        destination = Folio.objects.select_for_update().filter(
            room=room, hotel_id=order.department.hotel_id, folio_type="ROOM", is_closed=False,
        ).first()
        if not destination:
            raise ValidationError("The destination room no longer has an active guest folio.")
    else:
        destination = Folio.objects.create(folio_type="WALKIN", hotel_id=order.department.hotel_id)

    if destination.hotel_id != order.department.hotel_id or destination.pk == request_obj.from_folio_id:
        raise ValidationError("The destination folio is invalid.")

    if paid_amount > 0:
        # Keep the paid portion and all of its immutable payment allocations on
        # the original folio. Transfer only the unpaid receivable to destination.
        charge.amount = paid_amount
        charge.save(update_fields=["amount"])
        destination_charge = Charge.objects.create(
            folio=destination,
            description=charge.description,
            department=charge.department,
            amount=outstanding,
            reference=charge.reference,
            allocation_enabled=charge.allocation_enabled,
            billing_party=charge.billing_party,
        )
    else:
        # No payment has been allocated: the original charge itself can move.
        charge.folio = destination
        charge.save(update_fields=["folio"])
        destination_charge = charge

    order.folio = destination
    order.save(update_fields=["folio"])
    request_obj.to_folio = destination
    request_obj.destination_charge = destination_charge
    request_obj.status = "COMPLETED"
    request_obj.executed_by = user
    request_obj.executed_at = timezone.now()
    request_obj.save(update_fields=[
        "to_folio", "destination_charge", "status", "executed_by", "executed_at",
    ])
    return request_obj
