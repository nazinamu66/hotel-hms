from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from billing.models import Charge, ChargePaymentAllocation, Folio, Payment, POSChargeCorrectionRequest
from restaurant.models import POSOrder


@transaction.atomic
def create_pos_charge_correction_request(*, order, destination_type, destination_room, reason, user):
    order = POSOrder.objects.select_for_update().select_related("folio", "department__hotel").get(pk=order.pk)
    if order.status != "CHARGED" or order.is_refunded or order.is_complimentary_breakfast:
        raise ValidationError("Only an unpaid, non-refunded Restaurant room charge can be corrected.")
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
    charge = Charge.objects.select_for_update().filter(folio=order.folio, reference=f"POS-{order.pk}", department=order.department, amount=order.total_amount).first()
    if not charge:
        raise ValidationError("The original POS charge could not be verified.")
    if not charge.allocation_enabled or charge.billing_party != "INDIVIDUAL":
        raise ValidationError("This charge is not eligible for safe POS reassignment.")
    from billing.services.charge_allocations import charge_outstanding
    if charge_outstanding(charge) != charge.amount:
        raise ValidationError("The original charge is not fully unpaid.")
    if ChargePaymentAllocation.objects.filter(charge=charge).exists():
        raise ValidationError("This charge has payment allocations and cannot be reassigned.")
    if Payment.objects.filter(folio=order.folio, reference=f"POS-{order.pk}", amount__gt=0).exists():
        raise ValidationError("A payment has already been recorded against this order.")
    if POSChargeCorrectionRequest.objects.filter(pos_order=order, status__in=("PENDING", "APPROVED", "COMPLETED")).exists():
        raise ValidationError("There is already an open correction request for this order.")
    return POSChargeCorrectionRequest.objects.create(pos_order=order, original_charge=charge, from_folio=order.folio, destination_type=destination_type, destination_room=destination_room, reason=reason.strip(), requested_by=user)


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
    request_obj = POSChargeCorrectionRequest.objects.select_for_update().select_related("pos_order__department__hotel", "from_folio", "original_charge", "destination_room").get(pk=request_obj.pk)
    if request_obj.status != "APPROVED":
        raise ValidationError("Only approved correction requests can be executed.")
    order = POSOrder.objects.select_for_update().get(pk=request_obj.pos_order_id)
    charge = Charge.objects.select_for_update().get(pk=request_obj.original_charge_id)
    if order.status != "CHARGED" or order.is_refunded:
        raise ValidationError("The POS order is no longer an unpaid charge.")
    if order.folio_id != request_obj.from_folio_id or charge.folio_id != request_obj.from_folio_id:
        raise ValidationError("The original folio has changed since this request was submitted.")
    if charge.reference != f"POS-{order.pk}" or charge.amount != order.total_amount:
        raise ValidationError("The original POS charge no longer matches the order.")
    from billing.services.charge_allocations import charge_outstanding
    if not charge.allocation_enabled or charge.billing_party != "INDIVIDUAL" or charge_outstanding(charge) != charge.amount:
        raise ValidationError("The charge is no longer fully unpaid or is not eligible for reassignment.")
    if ChargePaymentAllocation.objects.filter(charge=charge).exists() or Payment.objects.filter(folio=request_obj.from_folio, reference=f"POS-{order.pk}", amount__gt=0).exists():
        raise ValidationError("Payment activity now exists; this charge can no longer be reassigned.")
    if request_obj.destination_type == "ROOM":
        room = request_obj.destination_room
        if not room or room.hotel_id != order.department.hotel_id:
            raise ValidationError("The destination room is invalid for this hotel.")
        destination = Folio.objects.select_for_update().filter(room=room, hotel_id=order.department.hotel_id, folio_type="ROOM", is_closed=False).first()
        if not destination:
            raise ValidationError("The destination room no longer has an active guest folio.")
    else:
        destination = Folio.objects.create(folio_type="WALKIN", hotel_id=order.department.hotel_id)
    if destination.hotel_id != order.department.hotel_id or destination.pk == request_obj.from_folio_id:
        raise ValidationError("The destination folio is invalid.")
    order.folio = destination
    order.save(update_fields=["folio"])
    charge.folio = destination
    charge.save(update_fields=["folio"])
    request_obj.to_folio = destination
    request_obj.status = "COMPLETED"
    request_obj.executed_by = user
    request_obj.executed_at = timezone.now()
    request_obj.save(update_fields=["to_folio", "status", "executed_by", "executed_at"])
    return request_obj