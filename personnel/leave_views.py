from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.services.access import get_accessible_hotels
from .models import (
    EmployeeProfile, EmployeeEmploymentHistory, LeaveRequest, EmployeeCleanupAudit,
    RosterAssignment, WeeklyRoster, RosterReconciliation,
    EmployeeDocument, EmployeeDocumentAccess, PersonnelAction,
    PersonnelActionEvent, EmployeeSeparationClearance,
    EmployeeSeparationClearanceItem, EmployeeSeparationClearanceEvent,
)
from .permissions import is_hr_head
from security.models import StaffAttendance, StaffExitPass


def _can_final_approve(user):
    return bool(user.is_authenticated and user.is_active and user.role in {"ADMIN", "DIRECTOR"})


def _leave_queryset(user):
    return LeaveRequest.objects.filter(hotel__in=get_accessible_hotels(user)).select_related(
        "employee", "employee__department", "hotel", "submitted_by",
        "hr_reviewed_by", "final_reviewed_by", "returned_by",
    )


@login_required
def leave_list(request):
    if not (is_hr_head(request.user) or _can_final_approve(request.user)):
        raise PermissionDenied
    requests = _leave_queryset(request.user)
    if request.GET.get("status"):
        requests = requests.filter(status=request.GET["status"])
    return render(request, "personnel/leave_list.html", {
        "leave_requests": requests, "statuses": LeaveRequest.STATUS_CHOICES,
        "can_hr_review": is_hr_head(request.user),
        "can_final_review": _can_final_approve(request.user),
    })


@login_required
def leave_create(request):
    if not is_hr_head(request.user):
        raise PermissionDenied
    hotels = get_accessible_hotels(request.user)
    employees = EmployeeProfile.objects.filter(hotel__in=hotels, employment_status__in=[EmployeeProfile.ACTIVE, EmployeeProfile.ON_LEAVE]).select_related("hotel", "department")
    if request.method == "POST":
        employee = employees.filter(pk=request.POST.get("employee")).first()
        leave_type = request.POST.get("leave_type", LeaveRequest.ANNUAL)
        start_date = request.POST.get("start_date")
        end_date = request.POST.get("end_date")
        reason = request.POST.get("reason", "").strip()
        if not employee or leave_type not in dict(LeaveRequest.LEAVE_TYPE_CHOICES) or not start_date or not end_date or not reason:
            messages.error(request, "Complete every field and select an employee in your permitted hotel scope.")
        else:
            try:
                leave = LeaveRequest(
                    employee=employee, hotel=employee.hotel, leave_type=leave_type,
                    start_date=start_date, end_date=end_date, reason=reason,
                    submitted_by=request.user,
                )
                leave.full_clean()
                leave.save()
            except (ValidationError, IntegrityError) as exc:
                messages.error(request, "; ".join(exc.messages) if hasattr(exc, "messages") else "A leave request already exists for these dates.")
            else:
                messages.success(request, "Leave request submitted. It is now awaiting HR Head review.")
                return redirect("personnel:leave_detail", leave_id=leave.pk)
    return render(request, "personnel/leave_create.html", {
        "employees": employees, "leave_types": LeaveRequest.LEAVE_TYPE_CHOICES,
    })


@login_required
def leave_detail(request, leave_id):
    leave = get_object_or_404(_leave_queryset(request.user), pk=leave_id)
    return render(request, "personnel/leave_detail.html", {
        "leave": leave, "can_hr_review": is_hr_head(request.user) and leave.status == LeaveRequest.SUBMITTED,
        "can_final_review": _can_final_approve(request.user) and leave.status == LeaveRequest.HR_APPROVED,
        "can_record_return": _can_final_approve(request.user) and leave.status == LeaveRequest.APPROVED and not leave.actual_return_date,
    })


@login_required
def leave_hr_decision(request, leave_id, decision):
    if request.method != "POST" or not is_hr_head(request.user):
        raise PermissionDenied
    leave = get_object_or_404(_leave_queryset(request.user), pk=leave_id)
    if leave.status != LeaveRequest.SUBMITTED or decision not in {"approve", "reject"}:
        raise PermissionDenied
    leave.status = LeaveRequest.HR_APPROVED if decision == "approve" else LeaveRequest.HR_REJECTED
    leave.hr_reviewed_by = request.user
    leave.hr_reviewed_at = timezone.now()
    leave.hr_review_note = request.POST.get("note", "").strip()
    leave.save(update_fields=["status", "hr_reviewed_by", "hr_reviewed_at", "hr_review_note", "updated_at"])
    messages.success(request, "HR review recorded. Forwarded to Director / Admin." if decision == "approve" else "Leave request rejected at HR review.")
    return redirect("personnel:leave_detail", leave_id=leave.pk)


@login_required
def leave_final_decision(request, leave_id, decision):
    if request.method != "POST" or not _can_final_approve(request.user):
        raise PermissionDenied
    leave = get_object_or_404(_leave_queryset(request.user), pk=leave_id)
    if leave.status != LeaveRequest.HR_APPROVED or decision not in {"approve", "reject"}:
        raise PermissionDenied
    if leave.hr_reviewed_by_id == request.user.pk:
        raise PermissionDenied
    leave.status = LeaveRequest.APPROVED if decision == "approve" else LeaveRequest.FINAL_REJECTED
    leave.final_reviewed_by = request.user
    leave.final_reviewed_at = timezone.now()
    leave.final_review_note = request.POST.get("note", "").strip()
    leave.save(update_fields=["status", "final_reviewed_by", "final_reviewed_at", "final_review_note", "updated_at"])
    messages.success(request, "Leave fully approved. Approved leave dates can now be treated as leave in roster planning." if decision == "approve" else "Leave request declined by Director / Admin.")
    return redirect("personnel:leave_detail", leave_id=leave.pk)


@login_required
def leave_return(request, leave_id):
    if request.method != "POST" or not _can_final_approve(request.user):
        raise PermissionDenied
    leave = get_object_or_404(_leave_queryset(request.user), pk=leave_id, status=LeaveRequest.APPROVED, actual_return_date__isnull=True)
    raw_date = request.POST.get("actual_return_date", "")
    try:
        returned = timezone.datetime.strptime(raw_date, "%Y-%m-%d").date()
        if returned < leave.start_date:
            raise ValueError
    except (TypeError, ValueError):
        messages.error(request, "Enter a valid return date on or after the approved leave start date.")
        return redirect("personnel:leave_detail", leave_id=leave.pk)
    with transaction.atomic():
        leave.actual_return_date = returned
        leave.returned_by = request.user
        leave.returned_at = timezone.now()
        leave.save(update_fields=["actual_return_date", "returned_by", "returned_at", "updated_at"])
        employee = EmployeeProfile.objects.select_for_update().get(pk=leave.employee_id)
        if employee.employment_status == EmployeeProfile.ON_LEAVE:
            employee.employment_status = EmployeeProfile.ACTIVE
            employee.updated_by = request.user
            employee.save(update_fields=["employment_status", "updated_by", "updated_at"])
            EmployeeEmploymentHistory.objects.create(
                employee=employee, event_type="STATUS_CHANGE", effective_date=returned,
                previous_values={"employment_status": EmployeeProfile.ON_LEAVE},
                new_values={"employment_status": EmployeeProfile.ACTIVE},
                reason="Return from approved leave.", recorded_by=request.user,
            )
    messages.success(request, "Return from leave recorded.")
    return redirect("personnel:leave_detail", leave_id=leave.pk)


@login_required
def employee_cleanup(request):
    if not _can_final_approve(request.user):
        raise PermissionDenied
    employees = EmployeeProfile.objects.filter(
        hotel__in=get_accessible_hotels(request.user), linked_user__isnull=True,
    ).select_related("hotel", "department").order_by("hotel__name", "last_name", "first_name")
    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Enter a cleanup reason.")
        else:
            try:
                with transaction.atomic():
                    employee = EmployeeProfile.objects.select_for_update().get(
                        pk=request.POST.get("employee_id"),
                        hotel__in=get_accessible_hotels(request.user),
                        linked_user__isnull=True,
                    )
                    EmployeeCleanupAudit.objects.create(
                        employee_number=employee.employee_number,
                        employee_name=employee.full_name, hotel_name=employee.hotel.name,
                        department_name=employee.department.name if employee.department_id else "",
                        reason=reason, deleted_by=request.user,
                    )

                    # Employee Cleanup is an explicit permanent-delete operation.
                    # Remove dependent records in dependency order so PROTECT
                    # relationships do not leave partial or orphaned records.
                    # All operations remain inside this transaction.
                    RosterReconciliation.objects.filter(employee=employee).delete()
                    StaffAttendance.objects.filter(employee=employee).delete()
                    StaffExitPass.objects.filter(employee=employee).delete()
                    RosterAssignment.objects.filter(employee=employee).delete()

                    document_ids = EmployeeDocument.objects.filter(employee=employee).values_list("pk", flat=True)
                    EmployeeDocumentAccess.objects.filter(document_id__in=document_ids).delete()
                    EmployeeDocument.objects.filter(employee=employee).delete()

                    action_ids = PersonnelAction.objects.filter(employee=employee).values_list("pk", flat=True)
                    clearance_ids = EmployeeSeparationClearance.objects.filter(action_id__in=action_ids).values_list("pk", flat=True)
                    EmployeeSeparationClearanceEvent.objects.filter(clearance_id__in=clearance_ids).delete()
                    EmployeeSeparationClearanceItem.objects.filter(clearance_id__in=clearance_ids).delete()
                    EmployeeSeparationClearance.objects.filter(pk__in=clearance_ids).delete()
                    PersonnelActionEvent.objects.filter(action_id__in=action_ids).delete()
                    PersonnelAction.objects.filter(pk__in=action_ids).delete()

                    LeaveRequest.objects.filter(employee=employee).delete()
                    EmployeeEmploymentHistory.objects.filter(employee=employee).delete()
                    employee.delete()
            except ProtectedError as exc:
                protected_types = sorted({
                    obj._meta.verbose_name for obj in exc.protected_objects
                })
                details = ", ".join(str(value) for value in protected_types) or "linked records"
                messages.error(
                    request,
                    f"Cleanup stopped because this profile still has protected records: {details}. "
                    "Approved roster activity, leave, personnel actions, documents and material "
                    "employment history are retained for audit integrity.",
                )
            except EmployeeProfile.DoesNotExist:
                messages.error(request, "The profile is no longer eligible for cleanup.")
            else:
                messages.success(request, "Unlinked employee profile safely removed and cleanup audit retained.")
                return redirect("personnel:employee_cleanup")
    return render(request, "personnel/employee_cleanup.html", {"employees": employees})
