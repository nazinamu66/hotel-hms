from datetime import timedelta
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from accounts.services.access import get_accessible_hotels
from inventory.models import Department
from .forms import RosterReconciliationForm, ShiftDefinitionForm, WeeklyRosterCreateForm
from .models import EmployeeEmploymentHistory, EmployeeProfile, EmployeeSeparationClearance, PersonnelAction, RosterAssignment, RosterAuditEvent, RosterReconciliation, ShiftDefinition, WeeklyRoster, LeaveRequest
from security.models import StaffAttendance
from .permissions import can_view_roster, is_hr_head, is_hr_staff, is_roster_hod, manageable_roster_departments


def _require_roster_access(user):
    if not user.is_active or not (is_hr_staff(user) or (user.is_department_head and user.department_id)): 
        raise PermissionDenied


@login_required
def dashboard(request):
    """Human Resources command centre; roster operations remain on their own page."""
    if not is_hr_staff(request.user):
        if request.user.is_department_head and request.user.department_id:
            return redirect("personnel:roster_dashboard")
        raise PermissionDenied

    hotels = get_accessible_hotels(request.user)
    employees = EmployeeProfile.objects.filter(hotel__in=hotels)
    today = timezone.localdate()
    pending_reconciliations = RosterReconciliation.objects.filter(
        hotel__in=hotels,
        status=RosterReconciliation.PENDING,
    ).select_related(
        "employee", "attendance", "roster_assignment__roster",
        "roster_assignment__roster__department",
    )
    personnel_actions = PersonnelAction.objects.filter(employee__hotel__in=hotels)
    separation_clearances = EmployeeSeparationClearance.objects.filter(
        action__employee__hotel__in=hotels,
    )
    if not is_hr_head(request.user):
        personnel_actions = personnel_actions.filter(submitted_by=request.user)
        pending_reconciliations = RosterReconciliation.objects.none()

    scheduled_assignments = RosterAssignment.objects.filter(
        roster__hotel__in=hotels,
        roster__status=WeeklyRoster.APPROVED,
        work_date=today,
        is_day_off=False,
        employee__employment_status=EmployeeProfile.ACTIVE,
    )
    approved_leave_employee_ids = LeaveRequest.objects.filter(
        hotel__in=hotels, status=LeaveRequest.APPROVED,
        start_date__lte=today, end_date__gte=today,
    ).values("employee_id")
    scheduled_assignments = scheduled_assignments.exclude(employee_id__in=approved_leave_employee_ids)
    scheduled_count = scheduled_assignments.values("employee_id").distinct().count()
    attended_count = StaffAttendance.objects.filter(
        hotel__in=hotels,
        work_date=today,
        employee_id__in=scheduled_assignments.values("employee__linked_user_id"),
    ).values("employee_id").distinct().count()
    attendance_rate = round(attended_count * 100 / scheduled_count) if scheduled_count else 0

    department_overview = employees.values(
        "department_id", "department__name",
    ).annotate(
        employee_count=Count("pk"),
        active_count=Count("pk", filter=Q(employment_status=EmployeeProfile.ACTIVE)),
    ).order_by("-employee_count", "department__name")[:8]

    employment_type_overview = []
    for code, label in EmployeeProfile.EMPLOYMENT_TYPE_CHOICES:
        count = employees.filter(employment_type=code).count()
        if count:
            employment_type_overview.append({
                "label": label, "count": count,
                "percentage": round(count * 100 / employees.count()) if employees.exists() else 0,
            })

    context = {
        "today": today,
        "hotel_count": hotels.count(),
        "employee_count": employees.count(),
        "active_employee_count": employees.filter(employment_status=EmployeeProfile.ACTIVE).count(),
        "on_leave_count": employees.filter(employment_status=EmployeeProfile.ON_LEAVE).count(),
        "suspended_count": employees.filter(employment_status=EmployeeProfile.SUSPENDED).count(),
        "attendance_rate": attendance_rate,
        "attendance_scheduled_count": scheduled_count,
        "attendance_present_count": attended_count,
        "pending_approval_count": personnel_actions.filter(status=PersonnelAction.SUBMITTED).count(),
        "pending_personnel_action_count": personnel_actions.filter(status=PersonnelAction.SUBMITTED).count(),
        "pending_separation_clearance_count": separation_clearances.exclude(status=EmployeeSeparationClearance.APPROVED).count(),
        "separation_awaiting_department_count": separation_clearances.filter(
            status=EmployeeSeparationClearance.PENDING, verified_at__isnull=True,
        ).count(),
        "separation_hr_follow_up_count": separation_clearances.filter(
            Q(status=EmployeeSeparationClearance.RETURNED)
            | Q(status=EmployeeSeparationClearance.PENDING, verified_at__isnull=False),
        ).count(),
        "separation_ready_for_final_count": separation_clearances.filter(
            status=EmployeeSeparationClearance.SUBMITTED,
        ).count(),
        "returned_personnel_action_count": personnel_actions.filter(status=PersonnelAction.RETURNED).count(),
        "pending_roster_count": WeeklyRoster.objects.filter(
            hotel__in=hotels, status=WeeklyRoster.SUBMITTED,
        ).count(),
        "pending_reconciliation_count": pending_reconciliations.count(),
        "recent_employees": employees.select_related(
            "hotel", "department",
        ).order_by("-created_at")[:6],
        "pending_reconciliations": pending_reconciliations[:6],
        "department_overview": department_overview,
        "employment_type_overview": employment_type_overview,
        "recent_hr_activity": EmployeeEmploymentHistory.objects.filter(
            employee__hotel__in=hotels,
        ).select_related("employee", "recorded_by").order_by("-created_at")[:8],
        "is_hr_head": is_hr_head(request.user),
        "can_manage_employees": is_hr_head(request.user),
        "can_review_attendance": is_hr_head(request.user),
    }
    return render(request, "personnel/dashboard.html", context)


@login_required
def roster_dashboard(request):
    _require_roster_access(request.user)
    if is_hr_staff(request.user):
        rosters = WeeklyRoster.objects.filter(hotel__in=get_accessible_hotels(request.user))
    else:
        rosters = WeeklyRoster.objects.filter(department_id=request.user.department_id)
    rosters = rosters.select_related("hotel", "department", "responsible_hod", "created_by")
    create_form = WeeklyRosterCreateForm(actor=request.user)
    can_prepare = is_hr_head(request.user) or bool(request.user.is_department_head and request.user.department_id)
    return render(request, "personnel/roster_dashboard.html", {
        "rosters": rosters, "create_form": create_form,
        "is_hr_head": is_hr_head(request.user), "can_prepare": can_prepare,
        "pending_reconciliations": RosterReconciliation.objects.filter(hotel__in=get_accessible_hotels(request.user), status=RosterReconciliation.PENDING).select_related("employee", "attendance", "roster_assignment__roster", "roster_assignment__roster__department") if is_hr_head(request.user) else RosterReconciliation.objects.none(),
    })


@login_required
def roster_create(request):
    _require_roster_access(request.user)
    if not (is_hr_head(request.user) or (request.user.is_department_head and request.user.department_id)):
        raise PermissionDenied
    form = WeeklyRosterCreateForm(request.POST or None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        existing = WeeklyRoster.objects.filter(
            hotel=form.cleaned_data["department"].hotel,
            department=form.cleaned_data["department"],
            week_start=form.cleaned_data["week_start"],
        ).first()
        if existing:
            if existing.status in {WeeklyRoster.DRAFT, WeeklyRoster.RETURNED} and (
                is_hr_head(request.user) or is_roster_hod(request.user, existing.department)
            ):
                messages.info(request, "A roster already exists for this department and week. You are being taken to the existing draft to continue editing it.")
                return redirect("personnel:roster_detail", roster_id=existing.pk)
            form.add_error("week_start", "A roster already exists for this department and week.")
            return render(request, "personnel/roster_create.html", {"form": form})
        roster = form.save(commit=False)
        roster.hotel = roster.department.hotel
        roster.created_by = request.user
        try:
            with transaction.atomic():
                roster.full_clean()
                roster.save()
                RosterAuditEvent.objects.create(roster=roster, event_type="CREATED", actor=request.user)
        except IntegrityError:
            form.add_error("week_start", "A roster already exists for this department and week.")
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Weekly roster created. You can now assign shifts.")
            return redirect("personnel:roster_detail", roster_id=roster.pk)
    return render(request, "personnel/roster_create.html", {"form": form})


@login_required
def roster_detail(request, roster_id):
    roster = get_object_or_404(
        WeeklyRoster.objects.select_related("hotel", "department", "responsible_hod", "created_by", "reviewed_by"),
        pk=roster_id,
    )
    if not can_view_roster(request.user, roster.department):
        raise PermissionDenied
    employees = EmployeeProfile.objects.filter(
        hotel=roster.hotel, department=roster.department,
        employment_status=EmployeeProfile.ACTIVE,
    ).order_by("last_name", "first_name", "employee_number")
    dates = [roster.week_start + timedelta(days=i) for i in range(7)]
    approved_leaves = LeaveRequest.objects.filter(
        hotel=roster.hotel, employee__in=employees,
        status=LeaveRequest.APPROVED,
        start_date__lte=roster.week_end, end_date__gte=roster.week_start,
    )
    leave_dates = {
        (leave.employee_id, day)
        for leave in approved_leaves
        for day in dates
        if leave.start_date <= day <= leave.end_date
    }
    editable = roster.status in {WeeklyRoster.DRAFT, WeeklyRoster.RETURNED} and (
        is_hr_head(request.user) or is_roster_hod(request.user, roster.department)
    )
    if request.method == "POST":
        if not editable:
            raise PermissionDenied
        shifts = {str(s.pk): s for s in ShiftDefinition.objects.filter(hotel=roster.hotel, department=roster.department, is_active=True)}
        try:
            with transaction.atomic():
                if "rest_days_per_employee" in request.POST:
                    try:
                        rest_days = int(request.POST.get("rest_days_per_employee", ""))
                    except (TypeError, ValueError):
                        raise ValidationError("Enter a valid number of weekly rest days.")
                    if not 0 <= rest_days <= 6:
                        raise ValidationError("Weekly rest days must be between 0 and 6.")
                    roster.rest_days_per_employee = rest_days
                    roster.full_clean()
                    roster.save(update_fields=["rest_days_per_employee", "updated_at"])
                for employee in employees:
                    for work_date in dates:
                        field = f"slot_{employee.pk}_{work_date.isoformat()}"
                        value = request.POST.get(field, "").strip()
                        existing = RosterAssignment.objects.filter(roster=roster, employee=employee, work_date=work_date)
                        if (employee.pk, work_date) in leave_dates:
                            if existing.exists():
                                existing.delete()
                                RosterAuditEvent.objects.create(
                                    roster=roster, event_type="LEAVE_ASSIGNMENT_CLEARED",
                                    actor=request.user,
                                    note=f"Cleared roster assignment for {employee.full_name} on approved leave date {work_date}.",
                                )
                            continue
                        if not value:
                            existing.delete()
                            continue
                        if value == "OFF":
                            assignment = RosterAssignment(roster=roster, employee=employee, work_date=work_date, is_day_off=True)
                        else:
                            shift = shifts.get(value)
                            if not shift:
                                raise ValidationError(f"Invalid shift selected for {employee.full_name} on {work_date}.")
                            assignment = RosterAssignment(roster=roster, employee=employee, work_date=work_date, shift=shift)
                        assignment.full_clean()
                        RosterAssignment.objects.update_or_create(
                            roster=roster, employee=employee, work_date=work_date,
                            defaults={"shift": assignment.shift, "is_day_off": assignment.is_day_off},
                        )
                RosterAuditEvent.objects.create(roster=roster, event_type="ASSIGNMENTS_SAVED", actor=request.user)
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Roster assignments saved.")
        return redirect("personnel:roster_detail", roster_id=roster.pk)
    assignment_map = {
        (a.employee_id, a.work_date): ("OFF" if a.is_day_off else str(a.shift_id))
        for a in roster.assignments.select_related("shift")
    }
    grid_rows = [
        {"employee": employee, "cells": [
            {"date": day, "value": "LEAVE" if (employee.pk, day) in leave_dates else assignment_map.get((employee.pk, day), "")}
            for day in dates
        ]}
        for employee in employees
    ]
    return render(request, "personnel/roster_detail.html", {
        "roster": roster, "employees": employees, "dates": dates, "grid_rows": grid_rows,
        "shifts": ShiftDefinition.objects.filter(hotel=roster.hotel).filter(Q(department=roster.department) | Q(department__isnull=True)),
        "assignable_shifts": ShiftDefinition.objects.filter(hotel=roster.hotel, department=roster.department, is_active=True),
        "assignment_map": assignment_map, "editable": editable, "leave_dates": leave_dates,
        "events": roster.audit_events.select_related("actor"),
        "is_hr_head": is_hr_head(request.user),
    })


def _validate_roster_complete(roster):
    employees = list(EmployeeProfile.objects.filter(
        hotel=roster.hotel, department=roster.department,
        employment_status=EmployeeProfile.ACTIVE,
    ))
    assignments = list(roster.assignments.select_related("shift", "employee"))
    week_dates = {roster.week_start + timedelta(days=i) for i in range(7)}
    approved_leaves = LeaveRequest.objects.filter(
        hotel=roster.hotel, status=LeaveRequest.APPROVED,
        start_date__lte=roster.week_end, end_date__gte=roster.week_start,
        employee__hotel=roster.hotel, employee__department=roster.department,
        employee__employment_status=EmployeeProfile.ACTIVE,
    )
    leave_dates = {
        (leave.employee_id, day)
        for leave in approved_leaves
        for day in week_dates
        if leave.start_date <= day <= leave.end_date
    }
    by_employee = {}
    for item in assignments:
        by_employee.setdefault(item.employee_id, []).append(item)
    for employee in employees:
        entries = [a for a in by_employee.get(employee.pk, []) if (employee.pk, a.work_date) not in leave_dates]
        required_dates = week_dates - {day for employee_id, day in leave_dates if employee_id == employee.pk}
        if {a.work_date for a in entries} != required_dates or len(entries) != len(required_dates):
            raise ValidationError(f"Complete every non-leave day for {employee.full_name}. Approved leave dates are filled automatically.")
        expected_rest_days = roster.rest_days_per_employee
        actual_rest_days = sum(1 for a in entries if a.is_day_off)
        if actual_rest_days != expected_rest_days:
            raise ValidationError(
                f"{employee.full_name} must have exactly "
                f"{expected_rest_days} rest day(s) for this roster week."
            )
        for assignment in entries:
            if assignment.shift_id and (
                not assignment.shift.is_active
                or assignment.shift.department_id not in (None, roster.department_id)
                or assignment.shift.hotel_id != roster.hotel_id
            ):
                raise ValidationError(
                    f"{assignment.shift.name} is no longer an active shift for {roster.department.name}. "
                    "Ask HR to configure a valid departmental shift before submitting."
                )
        intervals = [(a.shift.interval_for(a.work_date), a) for a in entries if a.shift_id]
        intervals.sort(key=lambda item: item[0][0])
        for ((start, end), _), ((next_start, next_end), _) in zip(intervals, intervals[1:]):
            if next_start < end:
                raise ValidationError(f"Overlapping shifts found for {employee.full_name}.")
    if not employees:
        raise ValidationError("There are no active employees in this department.")


@login_required
def roster_delete(request, roster_id):
    if request.method != "POST":
        raise PermissionDenied
    roster = get_object_or_404(WeeklyRoster, pk=roster_id)
    if not can_view_roster(request.user, roster.department):
        raise PermissionDenied
    if roster.status not in {WeeklyRoster.DRAFT, WeeklyRoster.RETURNED}:
        raise PermissionDenied
    if not (is_hr_head(request.user) or is_roster_hod(request.user, roster.department)):
        raise PermissionDenied
    department_name = roster.department.name
    week_start = roster.week_start
    with transaction.atomic():
        roster = WeeklyRoster.objects.select_for_update().get(pk=roster.pk)
        if roster.status not in {WeeklyRoster.DRAFT, WeeklyRoster.RETURNED}:
            raise PermissionDenied
        roster.delete()
    messages.success(request, f"The {department_name} roster for {week_start:%d %b %Y} was deleted.")
    return redirect("personnel:roster_dashboard")


@login_required
def roster_submit(request, roster_id):
    if request.method != "POST":
        raise PermissionDenied
    roster = get_object_or_404(WeeklyRoster, pk=roster_id)
    if not (is_hr_head(request.user) or is_roster_hod(request.user, roster.department)):
        raise PermissionDenied
    if roster.status not in {WeeklyRoster.DRAFT, WeeklyRoster.RETURNED}:
        raise PermissionDenied
    try:
        with transaction.atomic():
            roster = WeeklyRoster.objects.select_for_update().get(pk=roster.pk)
            _validate_roster_complete(roster)
            roster.status = WeeklyRoster.SUBMITTED
            roster.submitted_by = request.user
            roster.submitted_at = timezone.now()
            roster.reviewed_by = None
            roster.reviewed_at = None
            roster.review_note = ""
            roster.save()
            RosterAuditEvent.objects.create(roster=roster, event_type="SUBMITTED", actor=request.user)
    except ValidationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Roster submitted to Human Resources for final approval.")
    return redirect("personnel:roster_detail", roster_id=roster.pk)


@login_required
def roster_approve(request, roster_id):
    if request.method != "POST" or not is_hr_head(request.user):
        raise PermissionDenied
    roster = get_object_or_404(WeeklyRoster, pk=roster_id, hotel__in=get_accessible_hotels(request.user))
    if roster.status != WeeklyRoster.SUBMITTED:
        raise PermissionDenied
    roster.status = WeeklyRoster.APPROVED
    roster.reviewed_by = request.user
    roster.reviewed_at = timezone.now()
    roster.review_note = request.POST.get("review_note", "").strip()
    roster.save()
    RosterAuditEvent.objects.create(roster=roster, event_type="APPROVED", actor=request.user, note=roster.review_note)
    messages.success(request, "Roster approved and locked.")
    return redirect("personnel:roster_detail", roster_id=roster.pk)


@login_required
def roster_return(request, roster_id):
    if request.method != "POST" or not is_hr_head(request.user):
        raise PermissionDenied
    roster = get_object_or_404(WeeklyRoster, pk=roster_id, hotel__in=get_accessible_hotels(request.user))
    if roster.status != WeeklyRoster.SUBMITTED:
        raise PermissionDenied
    note = request.POST.get("review_note", "").strip()
    if not note:
        messages.error(request, "Enter a reason when returning a roster.")
        return redirect("personnel:roster_detail", roster_id=roster.pk)
    roster.status = WeeklyRoster.RETURNED
    roster.reviewed_by = request.user
    roster.reviewed_at = timezone.now()
    roster.review_note = note
    roster.save()
    RosterAuditEvent.objects.create(roster=roster, event_type="RETURNED", actor=request.user, note=note)
    messages.success(request, "Roster returned to the department for changes.")
    return redirect("personnel:roster_detail", roster_id=roster.pk)


@login_required
def shift_list(request):
    if not is_hr_head(request.user):
        raise PermissionDenied
    hotels = get_accessible_hotels(request.user)
    shifts = ShiftDefinition.objects.filter(hotel__in=hotels, department__isnull=False).select_related("hotel", "department")
    form = ShiftDefinitionForm(request.POST or None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        shift = form.save(commit=False)
        try:
            shift.full_clean()
            shift.save()
        except (ValidationError, IntegrityError) as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Shift definition saved.")
            return redirect("personnel:shifts")
    return render(request, "personnel/shifts.html", {"shifts": shifts, "form": form})


@login_required
def roster_reconciliation_detail(request, reconciliation_id):
    if not is_hr_head(request.user):
        raise PermissionDenied
    reconciliation = get_object_or_404(
        RosterReconciliation.objects.select_related(
            "hotel", "employee", "employee__department", "attendance",
            "attendance__arrival_recorded_by", "attendance__departure_recorded_by",
            "roster_assignment__roster", "roster_assignment__roster__department", "reconciled_by",
        ),
        pk=reconciliation_id, hotel__in=get_accessible_hotels(request.user),
    )
    form = None if reconciliation.status != RosterReconciliation.PENDING else RosterReconciliationForm(
        request.POST or None, instance=reconciliation, reconciliation=reconciliation,
    )
    if request.method == "POST":
        if not form:
            raise PermissionDenied
        if form.is_valid():
            reconciliation = form.save(commit=False)
            reconciliation.status = RosterReconciliation.RECONCILED
            reconciliation.reconciled_by = request.user
            reconciliation.reconciled_at = timezone.now()
            try:
                reconciliation.full_clean()
                reconciliation.save()
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Roster discrepancy reconciled and signed off.")
                return redirect("personnel:dashboard")
        else:
            messages.error(request, "Please correct the reconciliation details.")
    return render(request, "personnel/reconciliation_detail.html", {"reconciliation": reconciliation, "form": form})
