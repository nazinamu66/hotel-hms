from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.services.access import get_accessible_hotels
from .models import EmployeeSeparationClearance, EmployeeSeparationClearanceEvent, EmployeeSeparationClearanceItem
from .permissions import is_hr_staff, is_roster_hod


def _is_final_approver(user):
    return bool(user.is_active and user.role in {"DIRECTOR", "ADMIN"})


def _can_verify(user, clearance):
    employee = clearance.action.employee

    # A staff member must never verify their own exit, even if they are
    # also a Department Head or an HR employee.
    if employee.linked_user_id and employee.linked_user_id == user.pk:
        return False

    # HR provides the independent fallback when the employee leaving is
    # their own Department Head.
    if is_hr_staff(user):
        return get_accessible_hotels(user).filter(pk=employee.hotel_id).exists()

    return is_roster_hod(user, employee.department)


def _queryset(user):
    qs = EmployeeSeparationClearance.objects.select_related(
        "action", "action__employee", "action__employee__hotel",
        "action__employee__department", "action__decided_by",
        "verified_by", "submitted_by", "decided_by",
    )
    if _is_final_approver(user):
        return qs.filter(action__employee__hotel__in=get_accessible_hotels(user))
    if is_hr_staff(user):
        return qs.filter(action__employee__hotel__in=get_accessible_hotels(user))
    if user.is_department_head and user.department_id:
        return qs.filter(action__employee__department_id=user.department_id)
    raise PermissionDenied


@login_required
def separation_list(request):
    user = request.user
    base_queryset = _queryset(user)

    # Department Heads receive a focused work queue: only clearances where
    # their department must report assigned property and verify inventory.
    is_department_inventory_inbox = bool(
        user.is_department_head and user.department_id and not is_hr_staff(user)
        and not _is_final_approver(user)
    )
    hr_clearance_queues = None
    if is_department_inventory_inbox:
        clearances = base_queryset.filter(
            status__in=(EmployeeSeparationClearance.PENDING, EmployeeSeparationClearance.RETURNED),
        ).exclude(
            action__employee__linked_user=user,
        ).order_by("action__effective_date", "-created_at")
    elif is_hr_staff(user):
        # HR coordinates the workflow in three actionable stages. Item status
        # is evaluated from the immutable clearance snapshot plus HOD updates.
        records = list(
            base_queryset.exclude(status=EmployeeSeparationClearance.APPROVED)
            .prefetch_related("items")
            .order_by("action__effective_date", "-created_at")
        )
        awaiting_department = []
        hr_follow_up = []
        ready_for_final = []
        unresolved_statuses = {
            EmployeeSeparationClearanceItem.OUTSTANDING,
            EmployeeSeparationClearanceItem.NOT_RETURNED,
        }
        for record in records:
            unresolved_items = any(item.status in unresolved_statuses for item in record.items.all())
            if record.status == EmployeeSeparationClearance.SUBMITTED:
                ready_for_final.append(record)
            elif record.status == EmployeeSeparationClearance.RETURNED:
                hr_follow_up.append(record)
            elif record.verified_at is None:
                awaiting_department.append(record)
            else:
                # Includes unresolved property/matters and verified clean
                # reports waiting for the approved effective-date processor.
                hr_follow_up.append(record)
        hr_clearance_queues = [
            {
                "title": "Awaiting Department Report",
                "description": "The Department Head has not yet recorded the assigned-property inventory and verification.",
                "items": awaiting_department,
                "empty": "No department inventory reports are outstanding.",
                "action_label": "Open department report",
            },
            {
                "title": "HR Follow-up",
                "description": "Follow up on returned clearances, outstanding property or other matters, and completed reports awaiting the effective-date gate.",
                "items": hr_follow_up,
                "empty": "No separation matters currently require HR follow-up.",
                "action_label": "Coordinate clearance",
            },
            {
                "title": "Ready for Final Clearance",
                "description": "Completed submissions awaiting Director/Admin final review and decision.",
                "items": ready_for_final,
                "empty": "No completed clearances are awaiting final approval.",
                "action_label": "Review submission",
            },
        ]
        clearances = records
    else:
        clearances = base_queryset.order_by("status", "-created_at")

    return render(request, "personnel/separation_list.html", {
        "clearances": clearances,
        "hr_clearance_queues": hr_clearance_queues,
        "can_approve": _is_final_approver(user),
        "is_hr_clearance_workspace": is_hr_staff(user),
        "is_department_inventory_inbox": is_department_inventory_inbox,
        "pending_inventory_count": clearances.count() if is_department_inventory_inbox else 0,
    })


@login_required
def separation_detail(request, clearance_id):
    clearance = get_object_or_404(_queryset(request.user), pk=clearance_id)
    can_verify = _can_verify(request.user, clearance)
    can_approve = _is_final_approver(request.user)
    if not (can_verify or can_approve):
        raise PermissionDenied
    return render(request, "personnel/separation_detail.html", {
        "clearance": clearance,
        "events": clearance.events.select_related("actor"),
        "items": clearance.items.select_related("added_by", "updated_by"),
        "can_verify": can_verify and clearance.status in {
            EmployeeSeparationClearance.PENDING, EmployeeSeparationClearance.RETURNED,
        },
        "can_approve": can_approve and clearance.status == EmployeeSeparationClearance.SUBMITTED
            and clearance.verified_by_id != request.user.pk,
    })


@login_required
def separation_verify(request, clearance_id):
    if request.method != "POST":
        raise PermissionDenied
    with transaction.atomic():
        clearance = get_object_or_404(_queryset(request.user).select_for_update(), pk=clearance_id)
        if not _can_verify(request.user, clearance):
            raise PermissionDenied
        if clearance.status not in {EmployeeSeparationClearance.PENDING, EmployeeSeparationClearance.RETURNED}:
            raise PermissionDenied
        outstanding = request.POST.get("outstanding_items", "").strip()
        confirmed = request.POST.get("no_outstanding_confirmed") == "on"
        if outstanding:
            confirmed = False
        clearance.outstanding_items = outstanding
        clearance.no_outstanding_confirmed = confirmed
        clearance.verified_by = request.user
        clearance.verified_at = timezone.now()
        clearance.status = EmployeeSeparationClearance.PENDING
        clearance.save()
        note = outstanding or ("No outstanding matters confirmed." if confirmed else "Verification saved; clearance is not yet confirmed.")
        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type="VERIFIED", actor=request.user, note=note,
        )
    messages.success(request, "Verification recorded. Submit only after all outstanding matters are settled.")
    return redirect("personnel:separation_detail", clearance_id=clearance.pk)


@login_required
def separation_submit(request, clearance_id):
    if request.method != "POST":
        raise PermissionDenied
    with transaction.atomic():
        clearance = get_object_or_404(_queryset(request.user).select_for_update(), pk=clearance_id)
        if not _can_verify(request.user, clearance):
            raise PermissionDenied
        if clearance.status not in {EmployeeSeparationClearance.PENDING, EmployeeSeparationClearance.RETURNED}:
            raise PermissionDenied
        unresolved_items = clearance.items.filter(
            status__in=(EmployeeSeparationClearanceItem.OUTSTANDING, EmployeeSeparationClearanceItem.NOT_RETURNED)
        ).count()
        if unresolved_items:
            messages.error(
                request,
                f"Resolve or formally disposition all {unresolved_items} outstanding clearance item(s) before submission.",
            )
            return redirect("personnel:separation_detail", clearance_id=clearance.pk)
        if not clearance.no_outstanding_confirmed or clearance.outstanding_items.strip():
            messages.error(request, "Resolve all other outstanding matters and confirm that nothing remains before submission.")
            return redirect("personnel:separation_detail", clearance_id=clearance.pk)
        if not clearance.action.applied_at or clearance.action.effective_date > timezone.localdate():
            messages.error(request, "The inventory request can be completed now, but final clearance can only be submitted once the approved separation reaches its effective date and the effective-date processor has run.")
            return redirect("personnel:separation_detail", clearance_id=clearance.pk)
        clearance.status = EmployeeSeparationClearance.SUBMITTED
        clearance.submitted_by = request.user
        clearance.submitted_at = timezone.now()
        clearance.save()
        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type="SUBMITTED", actor=request.user,
            note="Forwarded for final Director/Admin approval.",
        )
    messages.success(request, "Separation clearance submitted for final approval.")
    return redirect("personnel:separation_detail", clearance_id=clearance.pk)


@login_required
def separation_decision(request, clearance_id, decision):
    if request.method != "POST" or decision not in {"approve", "return"} or not _is_final_approver(request.user):
        raise PermissionDenied
    with transaction.atomic():
        clearance = get_object_or_404(_queryset(request.user).select_for_update(), pk=clearance_id, status=EmployeeSeparationClearance.SUBMITTED)
        if clearance.verified_by_id == request.user.pk:
            raise PermissionDenied
        note = request.POST.get("decision_note", "").strip()
        if decision == "return" and not note:
            raise ValidationError("A reason is required when returning a clearance.")
        clearance.status = EmployeeSeparationClearance.APPROVED if decision == "approve" else EmployeeSeparationClearance.RETURNED
        clearance.decided_by = request.user
        clearance.decided_at = timezone.now()
        clearance.decision_note = note
        clearance.save()
        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type=clearance.status, actor=request.user, note=note,
        )
        if decision == "approve":
            from .action_services import finalize_employee_separation
            finalize_employee_separation(clearance, actor=request.user)
    messages.success(request, "Separation clearance " + ("approved." if decision == "approve" else "returned for further action."))
    return redirect("personnel:separation_detail", clearance_id=clearance.pk)



@login_required
def separation_item_manage(request, clearance_id):
    if request.method != "POST":
        raise PermissionDenied
    with transaction.atomic():
        clearance = get_object_or_404(_queryset(request.user).select_for_update(), pk=clearance_id)
        if not _can_verify(request.user, clearance):
            raise PermissionDenied
        if clearance.status not in {EmployeeSeparationClearance.PENDING, EmployeeSeparationClearance.RETURNED}:
            raise PermissionDenied

        item_id = request.POST.get("item_id", "").strip()
        if item_id:
            item = get_object_or_404(
                EmployeeSeparationClearanceItem.objects.select_for_update(),
                pk=item_id, clearance=clearance,
            )
            status = request.POST.get("status", item.status)
            if status not in dict(EmployeeSeparationClearanceItem.STATUS_CHOICES):
                raise ValidationError("Select a valid clearance item status.")
            item.status = status
            item.resolution_note = request.POST.get("resolution_note", "").strip()
            item.updated_by = request.user
            item.save(update_fields=["status", "resolution_note", "updated_by", "updated_at"])
            event_type = "ITEM_UPDATED"
            note = f"{item.description}: {item.get_status_display()}. {item.resolution_note}".strip()
        else:
            description = request.POST.get("description", "").strip()
            category = request.POST.get("category", "OTHER").strip().upper()
            unit = request.POST.get("unit", "").strip()
            raw_quantity = request.POST.get("quantity", "1").strip()
            try:
                from decimal import Decimal, InvalidOperation
                quantity = Decimal(raw_quantity)
            except (InvalidOperation, TypeError, ValueError):
                raise ValidationError("Enter a valid item quantity.")
            if not description or quantity <= 0:
                raise ValidationError("Enter an item description and a quantity greater than zero.")
            if category not in {"EQUIPMENT", "PROPERTY", "LINEN", "CONSUMABLE", "DOCUMENT", "OTHER"}:
                raise ValidationError("Select a valid item category.")
            item = EmployeeSeparationClearanceItem(
                clearance=clearance, category=category, description=description[:250],
                quantity=quantity, unit=unit[:40], manually_added=True,
                added_by=request.user, updated_by=request.user,
            )
            item.full_clean()
            item.save()
            event_type = "ITEM_ADDED"
            note = f"Manually added: {item.description} · {item.quantity} {item.unit}".strip()

        EmployeeSeparationClearanceEvent.objects.create(
            clearance=clearance, event_type=event_type, actor=request.user, note=note,
        )
    messages.success(request, "Clearance item saved.")
    return redirect("personnel:separation_detail", clearance_id=clearance.pk)
