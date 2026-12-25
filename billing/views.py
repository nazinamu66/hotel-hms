from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.core.exceptions import ValidationError, PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.services.access import (
    get_accessible_hotels,
    user_can_access_department,
    user_can_access_hotel,
)
from accounts.services.decorators import role_required
from billing.models import Charge, Payment, RefundRequest, RefundExecution, Folio, POSChargeCorrectionRequest
from accounting.models import BankAccount
from billing.workflows.refunds import (
    approve_refund_request,
    create_refund_request,
    execute_refund_request,
    confirm_kitchen_refund,
    reject_refund_request,
)
from restaurant.models import POSOrder
from rooms.models import Room
from billing.workflows.pos_charge_corrections import (
    create_pos_charge_correction_request,
    review_pos_charge_correction,
    execute_pos_charge_correction,
)



def _refund_hotel(refund_request):
    if refund_request.source_type == "POS_ORDER":
        return refund_request.pos_order.department.hotel

    if refund_request.source_type == "CHARGE":
        return refund_request.charge.folio.hotel

    return None


@role_required("MANAGER", "DIRECTOR", "ADMIN")

def request_pos_refund(request, order_id):
    order = get_object_or_404(
        POSOrder.objects.select_related(
            "department__hotel",
        ),
        id=order_id,
    )

    # if request.user.role != "RESTAURANT":
    #     raise PermissionDenied(
    #         "Only Restaurant staff can request POS refunds."
    #     )

    if not user_can_access_department(
        request.user,
        order.department,
    ):
        raise PermissionDenied

    if request.method != "POST":
        return render(
            request,
            "billing/refund_request.html",
            {
                "source": order,
                "source_type": "POS_ORDER",
            },
        )

    reason = request.POST.get(
        "reason",
        "",
    )

    try:
        refund_request = create_refund_request(
            source_type="POS_ORDER",
            requested_by=request.user,
            reason=reason,
            pos_order=order,
        )

        messages.success(
            request,
            f"Refund request #{refund_request.id} submitted.",
        )

        return redirect(
            "restaurant_order_detail",
            order_id=order.id,
        )

    except (ValidationError, ValueError) as exc:
        messages.error(
            request,
            str(exc),
        )

    return render(
        request,
        "billing/refund_request.html",
        {
            "source": order,
            "source_type": "POS_ORDER",
        },
    )


@role_required("MANAGER", "DIRECTOR", "ADMIN")
def request_charge_refund(
    request,
    charge_id,
):
    charge = get_object_or_404(
        Charge.objects.select_related(
            "department__hotel",
            "folio__hotel",
        ),
        id=charge_id,
    )

    if not user_can_access_hotel(
        request.user,
        charge.folio.hotel,
    ):
        raise PermissionDenied

    if request.method != "POST":
        return render(
            request,
            "billing/refund_request.html",
            {
                "source": charge,
                "source_type": "CHARGE",
            },
        )

    reason = request.POST.get(
        "reason",
        "",
    )

    try:
        refund_request = create_refund_request(
            source_type="CHARGE",
            requested_by=request.user,
            reason=reason,
            charge=charge,
        )

        messages.success(
            request,
            f"Refund request #{refund_request.id} submitted.",
        )

        return redirect("refund_list")

    except (ValidationError, ValueError) as exc:
        messages.error(
            request,
            str(exc),
        )

    return render(
        request,
        "billing/refund_request.html",
        {
            "source": charge,
            "source_type": "CHARGE",
        },
    )


@role_required(
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
    "ACCOUNTANT",
)
def refund_list(request):
    hotels = get_accessible_hotels(request.user)

    requests = (
        RefundRequest.objects
        .select_related(
            "requested_by",
            "approved_by",
            "executed_by",
            "pos_order__department__hotel",
            "charge__department__hotel",
            "charge__folio",
        )
        .order_by("-requested_at")
    )

    visible = []

    for refund_request in requests:
        hotel = _refund_hotel(refund_request)

        if hotel and hotel.id in hotels.values_list(
            "id",
            flat=True,
        ):
            visible.append(refund_request)

    return render(
        request,
        "billing/refund_list.html",
        {
            "refund_requests": visible,
        },
    )


@role_required(
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
)
@require_POST
def approve_refund(request, request_id):
    refund_request = get_object_or_404(
        RefundRequest,
        id=request_id,
    )

    hotel = _refund_hotel(refund_request)

    if not user_can_access_hotel(
        request.user,
        hotel,
    ):
        raise PermissionDenied

    try:
        approve_refund_request(
            refund_request,
            request.user,
        )

        messages.success(
            request,
            f"Refund request #{refund_request.id} approved.",
        )

    except (ValidationError, ValueError) as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect("refund_list")


@role_required(
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
)
@require_POST
def reject_refund(request, request_id):
    refund_request = get_object_or_404(
        RefundRequest,
        id=request_id,
    )

    hotel = _refund_hotel(refund_request)

    if not user_can_access_hotel(
        request.user,
        hotel,
    ):
        raise PermissionDenied

    rejection_reason = request.POST.get(
        "rejection_reason",
        "",
    )

    try:
        reject_refund_request(
            refund_request,
            request.user,
            rejection_reason,
        )

        messages.success(
            request,
            f"Refund request #{refund_request.id} rejected.",
        )

    except (ValidationError, ValueError) as exc:
        messages.error(
            request,
            str(exc),
        )

    return redirect("refund_list")


@role_required(
    "MANAGER",
    "DIRECTOR",
    "ADMIN",
)
def execute_refund(request, request_id):
    refund_request = get_object_or_404(
        RefundRequest.objects.select_related(
            "pos_order__department__hotel",
            "charge__folio__hotel",
            "execution_account",
        ),
        id=request_id,
    )
    hotel = _refund_hotel(refund_request)
    if not user_can_access_hotel(request.user, hotel):
        raise PermissionDenied
    if refund_request.status != "APPROVED":
        messages.error(request, "Only approved refund requests can be executed.")
        return redirect("refund_list")

    order = refund_request.pos_order if refund_request.source_type == "POS_ORDER" else None
    if refund_request.source_type == "CHARGE" and refund_request.charge.reference.startswith("POS-"):
        try:
            pos_order_id = int(refund_request.charge.reference.removeprefix("POS-"))
        except (TypeError, ValueError):
            pos_order_id = None
        if pos_order_id:
            order = POSOrder.objects.filter(
                pk=pos_order_id,
                folio_id=refund_request.charge.folio_id,
                department_id=refund_request.charge.department_id,
            ).first()
    is_paid_pos = bool(order and order.status == "PAID")
    requires_payout = is_paid_pos
    # Every actual cash refund is paid by bank transfer only. An unpaid
    # Restaurant room charge is a receivable reversal, not a payout.
    bank_accounts = BankAccount.objects.filter(
        hotel=hotel, is_active=True, account__is_active=True,
        account__allow_posting=True,
    ).select_related("account").order_by("bank_name", "account_name")
    original_payment = None
    max_refund_amount = Decimal("0.00")
    if order:
        original_payment = Payment.objects.filter(
            folio=order.folio, reference=f"POS-{order.id}", amount__gt=0,
        ).select_related("account").order_by("collected_at", "id").first()
        collected = sum(
            Payment.objects.filter(folio=order.folio, reference=f"POS-{order.id}", amount__gt=0).values_list("amount", flat=True),
            Decimal("0.00"),
        )
        prior_refunds = sum(
            RefundExecution.objects.filter(refund_request__pos_order=order).values_list("amount", flat=True),
            Decimal("0.00"),
        )
        max_refund_amount = min(order.total_amount, collected) - prior_refunds
        max_refund_amount = max(max_refund_amount, Decimal("0.00"))

    if request.method == "GET":
        return render(request, "billing/refund_execute.html", {
            "refund": refund_request, "order": order, "is_paid_pos": is_paid_pos,
            "bank_accounts": bank_accounts, "original_payment": original_payment,
            "max_refund_amount": max_refund_amount, "requires_payout": requires_payout,
        })

    method = ""
    payout_account = None
    reference = request.POST.get("execution_reference", "").strip()
    note = request.POST.get("execution_note", "").strip()
    try:
        refund_amount = Decimal("0.00")
        if order and order.status == "CHARGED":
            method = "ROOM_REVERSAL"
        elif is_paid_pos:
            raw_amount = request.POST.get("execution_amount", "").strip()
            try:
                refund_amount = Decimal(raw_amount)
            except (InvalidOperation, TypeError):
                raise ValidationError("Enter a valid refund amount.")
            if not refund_amount.is_finite() or refund_amount <= 0 or refund_amount > max_refund_amount:
                raise ValidationError(f"Refund amount must be greater than zero and no more than ₦{max_refund_amount:,.2f}.")
            bank_account_id = request.POST.get("execution_account", "").strip()
            bank_account = BankAccount.objects.filter(
                pk=bank_account_id, hotel=hotel, is_active=True,
                account__is_active=True, account__allow_posting=True,
            ).select_related("account").first()
            if not bank_account:
                raise ValidationError("Choose an active bank account belonging to this hotel.")
            if not reference:
                raise ValidationError("Enter the bank transfer reference.")
            method = "TRANSFER"
            payout_account = bank_account.account

        refund_request.execution_amount = refund_amount
        refund_request.execution_method = method
        refund_request.execution_account = payout_account
        refund_request.execution_reference = reference
        refund_request.execution_note = note
        refund_request.external_refund_confirmed = False
        refund_request.save(update_fields=[
            "execution_amount", "execution_method", "execution_account", "execution_reference",
            "execution_note", "external_refund_confirmed",
        ])
        execute_refund_request(refund_request, request.user)
        if refund_request.status == "KITCHEN_CONFIRMATION":
            messages.success(request, f"Director authorization recorded for refund #{refund_request.id}; Kitchen confirmation is still required.")
        else:
            messages.success(request, f"Refund request #{refund_request.id} completed.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
        return render(request, "billing/refund_execute.html", {
            "refund": refund_request, "order": order, "is_paid_pos": is_paid_pos,
            "bank_accounts": bank_accounts, "original_payment": original_payment,
            "max_refund_amount": max_refund_amount,
            "requires_payout": requires_payout,
            "form_error": str(exc),
        })
    return redirect("refund_list")


@role_required("KITCHEN")
def kitchen_refund_queue(request):
    department = request.user.department
    if not department or department.department_type != "KITCHEN":
        raise PermissionDenied("You must be assigned to a Kitchen department.")

    refunds = RefundRequest.objects.filter(
        source_type="POS_ORDER",
        status="KITCHEN_CONFIRMATION",
        pos_order__department__hotel_id=department.hotel_id,
    ).select_related(
        "pos_order__department__hotel",
        "director_authorized_by",
        "requested_by",
    ).prefetch_related("pos_order__items__menu_item__product").order_by("director_authorized_at")

    return render(request, "billing/kitchen_refund_queue.html", {"refund_requests": refunds})


@role_required("KITCHEN")
@require_POST
def confirm_kitchen_refund_view(request, request_id):
    department = request.user.department
    if not department or department.department_type != "KITCHEN":
        raise PermissionDenied("You must be assigned to a Kitchen department.")

    refund_request = get_object_or_404(
        RefundRequest.objects.select_related("pos_order__department__hotel"),
        pk=request_id,
        source_type="POS_ORDER",
        status="KITCHEN_CONFIRMATION",
        pos_order__department__hotel_id=department.hotel_id,
    )
    try:
        confirm_kitchen_refund(
            refund_request,
            request.user,
            request.POST.get("kitchen_outcome", ""),
            request.POST.get("kitchen_confirmation_note", ""),
        )
        messages.success(request, f"Refund #{refund_request.pk} confirmed and completed.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("kitchen_refund_queue")



@role_required("RESTAURANT")
def request_pos_charge_correction(request, order_id):
    order = get_object_or_404(
        POSOrder.objects.select_related("department__hotel", "folio"),
        pk=order_id,
        department=request.user.department,
    )
    if order.status != "CHARGED" or order.folio.folio_type != "ROOM":
        messages.error(request, "Only an unpaid room-charged order can be submitted for correction.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    rooms = Room.objects.filter(
        hotel_id=order.department.hotel_id,
        folio__folio_type="ROOM",
        folio__is_closed=False,
    ).exclude(pk=order.folio.room_id).distinct().order_by("room_number")

    if request.method == "POST":
        destination_type = request.POST.get("destination_type", "").strip().upper()
        room_id = request.POST.get("destination_room", "").strip()
        destination_room = None
        if destination_type == "ROOM":
            destination_room = get_object_or_404(rooms, pk=room_id)
        try:
            correction = create_pos_charge_correction_request(
                order=order,
                destination_type=destination_type,
                destination_room=destination_room,
                reason=request.POST.get("reason", ""),
                user=request.user,
            )
            messages.success(request, f"Charge correction request #{correction.pk} submitted to management.")
            return redirect("restaurant_order_detail", order_id=order.pk)
        except (ValidationError, ValueError) as exc:
            messages.error(request, str(exc))

    from billing.services.charge_allocations import charge_outstanding
    correction_charge = Charge.objects.filter(
        folio=order.folio, reference=f"POS-{order.pk}", department=order.department,
    ).first()
    outstanding_amount = charge_outstanding(correction_charge) if correction_charge else Decimal("0.00")
    paid_amount = max(order.total_amount - outstanding_amount, Decimal("0.00"))

    return render(request, "billing/pos_charge_correction_request.html", {
        "order": order,
        "rooms": rooms,
        "paid_amount": paid_amount,
        "outstanding_amount": outstanding_amount,
    })


@role_required("MANAGER", "DIRECTOR", "ADMIN", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def pos_charge_correction_list(request):
    allowed_hotels = get_accessible_hotels(request.user)
    corrections = list(POSChargeCorrectionRequest.objects.select_related(
        "pos_order__department__hotel",
        "from_folio__room", "from_folio__guest",
        "destination_room", "to_folio__room", "to_folio__guest",
        "original_charge", "destination_charge",
        "requested_by", "reviewed_by", "executed_by",
    ).filter(
        pos_order__department__hotel__in=allowed_hotels,
    ).order_by("-requested_at"))
    from billing.services.charge_allocations import charge_outstanding
    for correction in corrections:
        correction.outstanding_at_review = (
            charge_outstanding(correction.original_charge)
            if correction.original_charge.folio_id == correction.from_folio_id
            else charge_outstanding(correction.destination_charge)
            if correction.destination_charge_id
            else Decimal("0.00")
        )
        correction.paid_at_review = max(
            correction.pos_order.total_amount - correction.outstanding_at_review,
            Decimal("0.00"),
        )
    return render(request, "billing/pos_charge_correction_list.html", {
        "corrections": corrections,
        "can_manage": request.user.role in ("MANAGER", "DIRECTOR", "ADMIN"),
    })


@role_required("MANAGER", "DIRECTOR", "ADMIN")
@require_POST
def approve_pos_charge_correction(request, request_id):
    correction = get_object_or_404(
        POSChargeCorrectionRequest.objects.select_related("pos_order__department__hotel"),
        pk=request_id,
    )
    if not user_can_access_hotel(request.user, correction.pos_order.department.hotel):
        raise PermissionDenied
    try:
        review_pos_charge_correction(correction, request.user, True)
        messages.success(request, f"Correction request #{correction.pk} approved.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("pos_charge_correction_list")


@role_required("MANAGER", "DIRECTOR", "ADMIN")
@require_POST
def reject_pos_charge_correction(request, request_id):
    correction = get_object_or_404(
        POSChargeCorrectionRequest.objects.select_related("pos_order__department__hotel"),
        pk=request_id,
    )
    if not user_can_access_hotel(request.user, correction.pos_order.department.hotel):
        raise PermissionDenied
    try:
        review_pos_charge_correction(
            correction, request.user, False,
            request.POST.get("rejection_reason", ""),
        )
        messages.success(request, f"Correction request #{correction.pk} rejected.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("pos_charge_correction_list")


@role_required("MANAGER", "DIRECTOR", "ADMIN")
@require_POST
def execute_pos_charge_correction_view(request, request_id):
    correction = get_object_or_404(
        POSChargeCorrectionRequest.objects.select_related("pos_order__department__hotel"),
        pk=request_id,
    )
    if not user_can_access_hotel(request.user, correction.pos_order.department.hotel):
        raise PermissionDenied
    try:
        completed = execute_pos_charge_correction(correction, request.user)
        messages.success(request, f"Correction #{completed.pk} completed. The original POS sale and inventory history were preserved.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("pos_charge_correction_list")
