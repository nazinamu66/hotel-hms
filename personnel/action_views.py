from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from accounts.services.access import get_accessible_hotels
from .action_forms import PersonnelActionForm
from .action_services import (\n    apply_personnel_action,\n    restore_employee_login_after_rejection,\n    suspend_employee_login_for_separation,\n)
from .models import PersonnelAction, PersonnelActionEvent
from .permissions import is_hr_staff


def _can_decide(user):
    return bool(user and user.is_authenticated and user.is_active and user.role in {"DIRECTOR", "ADMIN"})


def _is_separation(action):
    return action.action_type in {
        PersonnelAction.RESIGNATION, PersonnelAction.RETIREMENT,
        PersonnelAction.TERMINATION, PersonnelAction.DISMISSAL,
    }


def _can_manager_review(user, action):
    return bool(
        user and user.is_authenticated and user.is_active
        and user.role == "MANAGER"
        and _is_separation(action)
        and action.employee.hotel_id in get_accessible_hotels(user).values_list("pk", flat=True)
    )


def _action_queryset(user):
    return PersonnelAction.objects.filter(employee__hotel__in=get_accessible_hotels(user)).select_related(
        "employee", "employee__hotel", "employee__department", "submitted_by", "decided_by",
    )


@login_required
def action_list(request):
    if not (is_hr_staff(request.user) or _can_decide(request.user)):
        raise PermissionDenied
    actions = _action_queryset(request.user)
    if request.user.role not in {"DIRECTOR", "ADMIN"}:
        actions = actions.filter(submitted_by=request.user) if not request.user.is_department_head else actions
    status = request.GET.get("status", "").strip()
    if status in dict(PersonnelAction.STATUS_CHOICES):
        actions = actions.filter(status=status)
    return render(request, "personnel/action_list.html", {
        "actions": actions, "statuses": PersonnelAction.STATUS_CHOICES,
        "can_submit": is_hr_staff(request.user),
        "can_decide": _can_decide(request.user),
    })


@login_required
def action_approval_queue(request):
    """Management inbox for submitted Personnel Actions."""
    manager_inbox = bool(request.user.is_active and request.user.role == "MANAGER")
    if not (_can_decide(request.user) or manager_inbox):
        raise PermissionDenied

    today = timezone.localdate()
    pending_queryset = _action_queryset(request.user).filter(status=PersonnelAction.SUBMITTED)
    separation_types = [
        PersonnelAction.RESIGNATION, PersonnelAction.RETIREMENT,
        PersonnelAction.TERMINATION, PersonnelAction.DISMISSAL,
    ]
    pending_queryset = (
        pending_queryset.filter(action_type__in=separation_types)
        if manager_inbox else pending_queryset.exclude(action_type__in=separation_types)
    )
    pending_queryset = pending_queryset.select_related(
        "employee", "employee__hotel", "employee__department", "submitted_by",
    )
    pending_count = pending_queryset.count()
    scheduled_actions = _action_queryset(request.user).filter(
        Q(status=PersonnelAction.SUBMITTED)
        | Q(status=PersonnelAction.APPROVED, applied_at__isnull=True)
    )
    scheduled_actions = (
        scheduled_actions.filter(action_type__in=separation_types)
        if manager_inbox else scheduled_actions.exclude(action_type__in=separation_types)
    )
    approved_due = scheduled_actions.filter(effective_date__lte=today).count()
    approved_upcoming = scheduled_actions.filter(effective_date__gt=today).count()
    pending_actions = list(
        pending_queryset.order_by("effective_date", "submitted_at", "created_at")
    )
    for action in pending_actions:
        action.review_url = reverse(
            "personnel:action_detail",
            kwargs={"action_id": action.pk},
        )

    context = {
        "personnel_action_items": pending_actions,
        "pending_count": pending_count,
        "effective_count": approved_due,
        "upcoming_count": approved_upcoming,
        "today": today,
    }
    return render(request, "personnel/action_approval_queue.html", context)


@login_required
def action_create(request):
    if not is_hr_staff(request.user):
        raise PermissionDenied
    form = PersonnelActionForm(request.POST or None, request.FILES or None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        action = form.save(commit=False)
        action.submitted_by = request.user
        action.status = PersonnelAction.DRAFT
        with transaction.atomic():
            action.full_clean()
            action.save()
            PersonnelActionEvent.objects.create(action=action, event_type="CREATED", actor=request.user)
        messages.success(request, f"Personnel action {action.reference} saved as a draft.")
        return redirect("personnel:action_detail", action_id=action.pk)
    return render(request, "personnel/action_form.html", {"form": form})


@login_required
def action_detail(request, action_id):
    if not (is_hr_staff(request.user) or _can_decide(request.user) or (request.user.is_active and request.user.role == "MANAGER")):
        raise PermissionDenied
    action = get_object_or_404(_action_queryset(request.user), pk=action_id)
    manager_access = _can_manager_review(request.user, action)
    if not _can_decide(request.user) and not manager_access and not request.user.is_department_head and action.submitted_by_id != request.user.pk:
        raise PermissionDenied
    return render(request, "personnel/action_detail.html", {
        "action": action, "events": action.events.select_related("actor"),
        "can_submit": is_hr_staff(request.user) and action.status in {PersonnelAction.DRAFT, PersonnelAction.RETURNED},
        "can_decide": (_can_decide(request.user) and not _is_separation(action) or manager_access) and action.status == PersonnelAction.SUBMITTED,
    })


@login_required
def action_submit(request, action_id):
    if request.method != "POST" or not is_hr_staff(request.user):
        raise PermissionDenied
    with transaction.atomic():
        action = get_object_or_404(_action_queryset(request.user).select_for_update(), pk=action_id, submitted_by=request.user)
        if action.status not in {PersonnelAction.DRAFT, PersonnelAction.RETURNED}:
            raise PermissionDenied
        action.full_clean()
        action.status = PersonnelAction.SUBMITTED
        action.submitted_at = timezone.now()
        action.decided_by = None
        action.decided_at = None
        action.decision_note = ""
        action.save()
        PersonnelActionEvent.objects.create(action=action, event_type="SUBMITTED", actor=request.user)
        if _is_separation(action):
            suspend_employee_login_for_separation(action, actor=request.user)
    messages.success(
        request,
        "Separation request submitted to the Hotel Manager for review."
        if _is_separation(action)
        else "Personnel action submitted for Director/Admin approval.",
    )
    return redirect("personnel:action_detail", action_id=action.pk)


@login_required
def action_decide(request, action_id, decision):
    if request.method != "POST" or decision not in {"approve", "reject", "return"}:
        raise PermissionDenied
    with transaction.atomic():
        action = get_object_or_404(_action_queryset(request.user).select_for_update(), pk=action_id, status=PersonnelAction.SUBMITTED)
        manager_review = _can_manager_review(request.user, action)
        if manager_review:
            pass
        elif _can_decide(request.user) and not _is_separation(action):
            pass
        else:
            raise PermissionDenied
        note = request.POST.get("decision_note", "").strip()
        if decision != "approve" and not note:
            messages.error(request, "A reason or comment is required for this decision.")
            return redirect("personnel:action_detail", action_id=action.pk)
        action.status = {
            "approve": PersonnelAction.APPROVED,
            "reject": PersonnelAction.REJECTED,
            "return": PersonnelAction.RETURNED,
        }[decision]
        action.decided_by = request.user
        action.decided_at = timezone.now()
        action.decision_note = note
        action.save()
        PersonnelActionEvent.objects.create(action=action, event_type=action.status, actor=request.user, note=note)
        if manager_review and decision == "reject":
            restore_employee_login_after_rejection(action, actor=request.user)
    messages.success(request, f"Personnel action {action.reference}: {action.get_status_display().lower()}.")
    if decision == "approve":
        try:
            if manager_review:
                from .action_services import open_separation_clearance
                clearance, _ = open_separation_clearance(action, actor=request.user)
                messages.success(request, "Manager approval recorded. The Department Head inventory request is now available.")
                if apply_personnel_action(action.pk):
                    messages.success(request, "The effective-date processing has also been completed.")
                return redirect("personnel:action_detail", action_id=action.pk)
            if apply_personnel_action(action.pk):
                messages.success(request, "The action has also been applied because its effective date has arrived.")
        except ValidationError as exc:
            messages.warning(
                request,
                "The action is approved but could not be applied automatically: " + "; ".join(exc.messages),
            )
    return redirect("personnel:action_detail", action_id=action.pk)
