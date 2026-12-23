from django.core.exceptions import ValidationError
from django.db import transaction
from django.db import models
from decimal import Decimal
from django.utils import timezone
from accounting.services.journal import (
    get_account,
    post_journal_entry,
    record_transaction
)

from billing.models import RefundRequest, RefundExecution


def validate_refund_request_source(refund_request):
    if refund_request.source_type == "POS_ORDER":
        if not refund_request.pos_order_id:
            raise ValidationError(
                "Restaurant refund request must have a POS order."
            )

        if refund_request.charge_id:
            raise ValidationError(
                "Restaurant refund request cannot also reference a charge."
            )

    elif refund_request.source_type == "CHARGE":
        if not refund_request.charge_id:
            raise ValidationError(
                "Charge refund request must have a charge."
            )

        if refund_request.pos_order_id:
            raise ValidationError(
                "Charge refund request cannot also reference a POS order."
            )

    else:
        raise ValidationError("Invalid refund request source.")


def validate_requester(refund_request):
    user = refund_request.requested_by

    if not user:
        raise ValidationError("Refund request must have a requester.")

    if not user.is_active:
        raise ValidationError("Refund requester is inactive.")


def validate_pending(refund_request):
    if refund_request.status != "PENDING":
        raise ValidationError(
            "Only pending refund requests can be processed."
        )


@transaction.atomic
def create_refund_request(
    *,
    source_type,
    requested_by,
    reason,
    pos_order=None,
    charge=None,
):
    if not reason or not reason.strip():
        raise ValidationError("Refund reason is required.")
    
    if source_type == "POS_ORDER" and pos_order:
        existing_request = (
            RefundRequest.objects
            .filter(
                source_type="POS_ORDER",
                pos_order=pos_order,
                status__in=[
                    "PENDING",
                    "APPROVED",
                    "KITCHEN_CONFIRMATION",
                    "COMPLETED",
                ],
            )
            .first()
        )

        if existing_request:
            raise ValidationError(
                f"A refund request already exists for this order "
                f"(Request #{existing_request.id}, "
                f"status: {existing_request.get_status_display()})."
            )

    if source_type == "CHARGE" and charge:
        existing_request = (
            RefundRequest.objects
            .filter(
                source_type="CHARGE",
                charge=charge,
                status__in=[
                    "PENDING",
                    "APPROVED",
                    "COMPLETED",
                ],
            )
            .first()
        )

        if existing_request:
            raise ValidationError(
                f"A refund request already exists for this charge "
                f"(Request #{existing_request.id}, "
                f"status: {existing_request.get_status_display()})."
            )

    refund_request = RefundRequest.objects.create(
        source_type=source_type,
        pos_order=pos_order,
        charge=charge,
        requested_by=requested_by,
        reason=reason.strip(),
        status="PENDING",
    )

    validate_refund_request_source(refund_request)
    validate_requester(refund_request)

    return refund_request


@transaction.atomic
def approve_refund_request(refund_request, manager):
    validate_pending(refund_request)

    if not manager:
        raise ValidationError("Manager is required.")

    if not manager.is_active:
        raise ValidationError("Approving manager is inactive.")

    refund_request.status = "APPROVED"
    refund_request.approved_by = manager
    refund_request.approved_at = timezone.now()
    refund_request.rejection_reason = ""

    refund_request.save(
        update_fields=[
            "status",
            "approved_by",
            "approved_at",
            "rejection_reason",
        ]
    )

    return refund_request


@transaction.atomic
def reject_refund_request(
    refund_request,
    manager,
    rejection_reason,
):
    validate_pending(refund_request)

    if not manager:
        raise ValidationError("Manager is required.")

    if not manager.is_active:
        raise ValidationError("Rejecting manager is inactive.")

    if not rejection_reason or not rejection_reason.strip():
        raise ValidationError("Rejection reason is required.")

    refund_request.status = "REJECTED"
    refund_request.approved_by = manager
    refund_request.approved_at = timezone.now()
    refund_request.rejection_reason = rejection_reason.strip()

    refund_request.save(
        update_fields=[
            "status",
            "approved_by",
            "approved_at",
            "rejection_reason",
        ]
    )

    return refund_request

def get_refund_hotel(refund_request):
    if refund_request.source_type == "POS_ORDER":
        return refund_request.pos_order.department.hotel

    if refund_request.source_type == "CHARGE":
        return refund_request.charge.folio.hotel

    raise ValidationError("Invalid refund source.")


def validate_execution(refund_request, director):
    if refund_request.status != "APPROVED":
        raise ValidationError(
            "Only approved refund requests can be executed."
        )

    if not director:
        raise ValidationError("Director is required.")

    if not director.is_active:
        raise ValidationError(
            "Executing director is inactive."
        )

    validate_refund_request_source(refund_request)


def reverse_charge_accounting(
    charge,
    director,
):
    """
    Reverse accounting for a Charge where an original
    revenue posting exists.

    Room charges currently post:

        Dr Accounts Receivable
        Cr Room Revenue

    Therefore the refund posts:

        Dr Room Revenue
        Cr Accounts Receivable
    """

    if not charge.reference.startswith("ROOM-"):
        return

    hotel = charge.folio.hotel

    record_transaction(
        debit_system_key="room_revenue",
        credit_system_key="accounts_receivable",
        amount=charge.amount,
        description=f"Refund for Charge #{charge.id}",
        hotel=hotel,
        created_by=director,
        entry_type="REFUND",
        reference=f"CHARGE-REFUND-{charge.id}",
    )


def reverse_charge_payments(
    charge,
    director,
    payout_account,
):
    """
    Reverse payments that have been applied to the folio.

    Normal payment accounting is:

        Dr Original payment account
        Cr Accounts Receivable

    Refund accounting is:

        Dr Accounts Receivable
        Cr Selected refund bank account
    """

    from billing.models import Payment

    payments = (
        Payment.objects
        .select_for_update()
        .filter(
            folio=charge.folio,
            amount__gt=0,
        )
        .order_by("collected_at", "id")
    )

    remaining = charge.amount

    for payment in payments:
        if remaining <= 0:
            break

        refund_amount = min(
            remaining,
            payment.amount,
        )

        hotel = charge.folio.hotel

        if payout_account is None or payout_account.hotel_id != hotel.id:
            raise ValidationError("Choose a valid bank account for this refund.")
        if payout_account.account_type != "bank" or not payout_account.is_active or not payout_account.allow_posting:
            raise ValidationError("The selected refund account must be an active, postable bank account.")

        receivable = get_account(
            hotel,
            "1100",
        )

        post_journal_entry(
            hotel=hotel,
            description=(
                f"Refund payment for Charge #{charge.id}"
            ),
            reference=(
                f"CHARGE-PAYMENT-REFUND-"
                f"{charge.id}-{payment.id}"
            ),
            created_by=director,
            lines=[
                {
                    "account": receivable,
                    "debit": refund_amount,
                },
                {
                    "account": payout_account,
                    "credit": refund_amount,
                },
            ],
        )

        Payment.objects.create(
            folio=charge.folio,
            amount=-refund_amount,
            method="TRANSFER",
            account=payout_account,
            collected_by=director,
            reference=(
                f"CHARGE-PAYMENT-REFUND-"
                f"{charge.id}-{payment.id}"
            ),
            note=(
                f"Refund of payment #{payment.id} "
                f"for Charge #{charge.id}"
            ),
        )

        remaining -= refund_amount

    return charge.amount - remaining


def execute_charge_refund(
    refund_request,
    director,
):
    from billing.models import Charge

    charge = (
        Charge.objects
        .select_for_update()
        .select_related(
            "folio",
            "department",
        )
        .get(
            pk=refund_request.charge_id,
        )
    )

    if charge.amount <= 0:
        raise ValidationError(
            "Only positive charges can be refunded."
        )
    payout_account = refund_request.execution_account
    if (
        not payout_account
        or payout_account.hotel_id != charge.folio.hotel_id
        or payout_account.account_type != "bank"
        or not payout_account.is_active
        or not payout_account.allow_posting
    ):
        raise ValidationError("Choose an active, postable bank account belonging to this hotel.")

    # Reverse accounting for charge types that have
    # an existing revenue posting.
    reverse_charge_accounting(
        charge,
        director,
    )

    # Reverse any payments actually collected against
    # this folio, up to the amount of this charge.
    refunded_payment_amount = reverse_charge_payments(
        charge,
        director,
        refund_request.execution_account,
    )

    # Reverse the folio charge itself.
    Charge.objects.create(
        folio=charge.folio,
        description=(
            f"Refund for Charge #{charge.id}"
        ),
        department=charge.department,
        amount=-charge.amount,
        reference=f"CHARGE-REFUND-{charge.id}",
    )

    return {
        "charge": charge,
        "refunded_payment_amount": refunded_payment_amount,
    }


def _create_pos_refund_payout(refund_request, director):
    from decimal import Decimal
    from billing.models import Payment
    order = refund_request.pos_order
    amount = refund_request.execution_amount
    if refund_request.execution_method != "TRANSFER":
        return
    if amount <= 0 or amount > order.total_amount:
        raise ValidationError("The approved refund amount is invalid.")
    if RefundExecution.objects.filter(refund_request=refund_request).exists():
        raise ValidationError("A payout record already exists for this refund.")
    original_collected = sum(
        Payment.objects.select_for_update().filter(
            folio=order.folio, reference=f"POS-{order.id}", amount__gt=0
        ).values_list("amount", flat=True),
        Decimal("0.00"),
    )
    if amount > original_collected:
        raise ValidationError("The refund cannot exceed the amount actually collected for this POS order.")
    RefundExecution.objects.create(
        refund_request=refund_request,
        amount=amount,
        forfeited_amount=max(order.total_amount - amount, Decimal("0.00")),
        account=refund_request.execution_account,
        reference=refund_request.execution_reference,
        note=refund_request.execution_note,
        executed_by=director,
    )


@transaction.atomic
def execute_refund_request(refund_request, director):
    validate_execution(refund_request, director)

    # A charge created by Restaurant POS is backed by its POSOrder. Route an
    # unpaid POS charge through the existing stock/COGS-aware reversal service
    # instead of trying to infer payment ownership from every receipt on the
    # guest's folio.
    if refund_request.source_type == "CHARGE":
        from billing.models import Charge, ChargePaymentAllocation
        from restaurant.models import POSOrder

        charge = (
            Charge.objects.select_for_update()
            .select_related("folio__hotel", "department__hotel")
            .get(pk=refund_request.charge_id)
        )
        if charge.amount <= 0:
            raise ValidationError("Only positive original charges can be reversed.")

        if charge.reference.startswith("POS-"):
            try:
                order_id = int(charge.reference.removeprefix("POS-"))
            except (TypeError, ValueError):
                raise ValidationError("The POS charge reference is invalid.")
            order = POSOrder.objects.select_for_update().filter(
                pk=order_id, folio_id=charge.folio_id,
                department_id=charge.department_id,
            ).first()
            if not order:
                raise ValidationError("The original POS order for this charge could not be found.")
            if order.status == "PAID":
                raise ValidationError(
                    "This POS order has been paid. Use the paid-order refund workflow; "
                    "the system will not guess which folio receipt belongs to this charge."
                )
            if order.status != "CHARGED":
                raise ValidationError("Only an unpaid charged POS order can be reversed here.")
            from billing.models import Payment
            allocated_to_charge = ChargePaymentAllocation.objects.filter(
                charge=charge
            ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")
            matching_receipts = Payment.objects.filter(
                folio=charge.folio,
                reference=f"POS-{order.pk}",
                amount__gt=0,
            ).exists()
            if allocated_to_charge > 0 or matching_receipts:
                raise ValidationError(
                    "This POS charge has payment activity. Use the payment-traced refund workflow; "
                    "it cannot be reversed as an unpaid charge."
                )

            has_food = any(
                item.menu_item.product.product_type == "FOOD"
                for item in order.items.select_related("menu_item__product")
            )
            if has_food and hasattr(order, "kitchen_ticket"):
                refund_request.pos_order = order
                refund_request.source_type = "POS_ORDER"
                refund_request.charge = None
                refund_request.save(update_fields=["pos_order", "source_type", "charge"])
                refund_request.status = "KITCHEN_CONFIRMATION"
                refund_request.director_authorized_by = director
                refund_request.director_authorized_at = timezone.now()
                refund_request.save(update_fields=[
                    "status", "director_authorized_by", "director_authorized_at"
                ])
                return refund_request

            from restaurant.workflows.refund_order import refund_order
            refund_order(
                order=order, user=director, reason=refund_request.reason,
                kitchen_outcome="UNPREPARED_RESTOCK",
            )
            refund_request.status = "COMPLETED"
            refund_request.executed_by = director
            refund_request.executed_at = timezone.now()
            refund_request.execution_method = "ROOM_REVERSAL"
            refund_request.execution_amount = charge.amount
            refund_request.save(update_fields=[
                "status", "executed_by", "executed_at",
                "execution_method", "execution_amount",
            ])
            return refund_request

        # Non-POS revenue reversal is currently supported only for room-night
        # charges, whose original revenue journal mapping is explicit.
        if not charge.reference.startswith("ROOM-"):
            raise ValidationError(
                "This charge type does not yet have a verified accounting reversal mapping."
            )

        # For non-POS room charges, a void is allowed only when no payment has
        # been allocated to this exact charge. Folio-wide receipts are never guessed.
        allocated = ChargePaymentAllocation.objects.filter(
            charge=charge
        ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")
        if allocated:
            raise ValidationError(
                "This charge has allocated payments. Use a payment-traced refund; "
                "it cannot be treated as an unpaid charge reversal."
            )

        reverse_charge_accounting(charge, director)
        Charge.objects.create(
            folio=charge.folio,
            description=f"Reversal of Charge #{charge.pk}",
            department=charge.department,
            amount=-charge.amount,
            reference=f"CHARGE-REVERSAL-{charge.pk}",
        )
        refund_request.status = "COMPLETED"
        refund_request.executed_by = director
        refund_request.executed_at = timezone.now()
        refund_request.execution_method = "ROOM_REVERSAL"
        refund_request.execution_amount = charge.amount
        refund_request.save(update_fields=[
            "status", "executed_by", "executed_at",
            "execution_method", "execution_amount",
        ])
        return refund_request

    if refund_request.source_type != "POS_ORDER":
        raise ValidationError("Unsupported refund source.")

    order = refund_request.pos_order
    paid = getattr(order, "status", None) == "PAID"
    if paid:
        payout_account = refund_request.execution_account
        hotel = order.department.hotel
        if refund_request.execution_method != "TRANSFER" or not refund_request.execution_reference:
            raise ValidationError("A bank transfer method and transfer reference are required for paid Restaurant refunds.")
        if not payout_account or payout_account.hotel_id != hotel.id or payout_account.account_type != "bank" or not payout_account.is_active or not payout_account.allow_posting:
            raise ValidationError("Choose an active, postable bank account belonging to this hotel.")
        if refund_request.execution_amount <= 0 or refund_request.execution_amount > order.total_amount:
            raise ValidationError("Enter a valid refund amount not exceeding the original POS charge.")

    has_food = any(
        item.menu_item.product.product_type == "FOOD"
        for item in order.items.select_related("menu_item__product")
    )
    if has_food and hasattr(order, "kitchen_ticket"):
        refund_request.status = "KITCHEN_CONFIRMATION"
        refund_request.director_authorized_by = director
        refund_request.director_authorized_at = timezone.now()
        refund_request.save(update_fields=["status", "director_authorized_by", "director_authorized_at"])
        return refund_request

    from restaurant.workflows.refund_order import refund_order
    refund_order(
        order=order, user=director, reason=refund_request.reason,
        kitchen_outcome="UNPREPARED_RESTOCK",
        refund_amount=refund_request.execution_amount if paid else None,
        refund_method=refund_request.execution_method or "TRANSFER",
        refund_account=refund_request.execution_account,
        refund_reference=refund_request.execution_reference,
        refund_note=refund_request.execution_note,
    )
    if paid:
        _create_pos_refund_payout(refund_request, director)
    refund_request.status = "COMPLETED"
    refund_request.executed_by = director
    refund_request.executed_at = timezone.now()
    refund_request.save(update_fields=["status", "executed_by", "executed_at"])
    return refund_request


@transaction.atomic
def confirm_kitchen_refund(refund_request, kitchen_user, outcome, note=""):
    """Complete a Director-authorized Restaurant refund after Kitchen confirms disposition."""
    locked = RefundRequest.objects.select_for_update().select_related(
        "pos_order__department__hotel",
        "director_authorized_by",
    ).get(pk=refund_request.pk)

    if locked.status != "KITCHEN_CONFIRMATION":
        raise ValidationError("This refund is not awaiting Kitchen confirmation.")
    if locked.source_type != "POS_ORDER" or not locked.pos_order_id:
        raise ValidationError("Kitchen confirmation is only valid for Restaurant orders.")
    if outcome not in {"UNPREPARED_RESTOCK", "PREPARED_WASTE"}:
        raise ValidationError("Choose a valid physical outcome.")
    if not kitchen_user or not kitchen_user.is_active:
        raise ValidationError("An active Kitchen user is required.")

    order = locked.pos_order
    department = getattr(kitchen_user, "department", None)
    if (
        not department
        or department.department_type != "KITCHEN"
        or department.hotel_id != order.department.hotel_id
    ):
        raise ValidationError("Kitchen staff can only confirm refunds for their own hotel's Kitchen.")

    # Preserve the original settlement state; refund_order changes status to CANCELLED.
    was_paid = order.status == "PAID"

    from restaurant.workflows.refund_order import refund_order
    refund_order(
        order=order,
        user=locked.director_authorized_by or kitchen_user,
        reason=locked.reason,
        kitchen_outcome=outcome,
        refund_amount=locked.execution_amount if was_paid else None,
        refund_method=locked.execution_method or "TRANSFER",
        refund_account=locked.execution_account,
        refund_reference=locked.execution_reference,
        refund_note=locked.execution_note,
    )

    if was_paid:
        _create_pos_refund_payout(locked, locked.director_authorized_by or kitchen_user)

    locked.status = "COMPLETED"
    locked.kitchen_outcome = outcome
    locked.kitchen_confirmed_by = kitchen_user
    locked.kitchen_confirmed_at = timezone.now()
    locked.kitchen_confirmation_note = (note or "").strip()
    locked.executed_by = locked.director_authorized_by or kitchen_user
    locked.executed_at = timezone.now()
    locked.save(update_fields=[
        "status", "kitchen_outcome", "kitchen_confirmed_by",
        "kitchen_confirmed_at", "kitchen_confirmation_note",
        "executed_by", "executed_at",
    ])
    return locked
