from accounts.decorators import role_required
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.db.models import Prefetch, Sum
from django.db import transaction
from rooms.models import Room
from django.contrib import messages
from django.core.paginator import Paginator
from django.utils.dateparse import parse_date
from django.db.models import Q
from .models import (
    CleaningAssignment,
    CleaningLog,
    CleaningMaterialUsage,
    CleaningMaterialIssue,
    CleaningMaterialReturn,
    StaffMaterialCustody,
    StaffMaterialCustodyLine,
    StaffMaterialCustodyReturn,
    LostFoundItem,
)
from linen.services.workflows import (
    
    return_linen_to_laundry,
    reassign_linen_custody,
)

from accounts.models import User
from decimal import Decimal, InvalidOperation
from datetime import timedelta
from types import SimpleNamespace
from django.core.exceptions import PermissionDenied, ValidationError

from linen.models import (
    LinenItem,
    LinenRequest,
    LinenTransaction,
)
from linen.services.balances import get_linen_summary
from inventory.models import Product, Stock,Department,StockMovement
from kitchen.models import PreparedIngredientStock, PreparedIngredientCostLayer

from accounts.services.access import (
    user_can_access_hotel,
    get_accessible_hotels,
    can_manage_department,
    is_department_head,
)
from housekeeping.workflows.material_custody import (
    consume_assigned_material, confirm_unused_material_return,
    issue_material_to_assignment, issue_remaining,
    reject_unused_material_return, request_unused_material_return,
    create_staff_material_custody,
    cancel_staff_material_custody, request_staff_material_return,
    process_staff_material_return, staff_custody_line_remaining,
)
from housekeeping.workflows.linen_check import reset_linen_checks_for_retry

def _housekeeping_operational_unit(product):
    if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
        return product.portion_unit
    return product.operational_unit_name or product.base_unit


def _housekeeping_quantity_to_base(product, raw_quantity, unit):
    try:
        entered = Decimal(str(raw_quantity))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError(f"Enter a valid quantity for {product.name}.")
    if not entered.is_finite() or entered <= 0:
        raise ValidationError(f"Enter a positive quantity for {product.name}.")
    prepared = product.product_type == "HOUSEKEEPING" and product.requires_preparation
    if prepared:
        if unit != product.portion_unit:
            raise ValidationError(f"Use {product.portion_unit} for {product.name}.")
        return entered
    if product.operational_unit_name and product.operational_units_per_base_unit:
        if unit == product.operational_unit_name:
            base_quantity = product.from_operational_unit(entered)
        elif unit == product.base_unit:
            base_quantity = entered
        else:
            raise ValidationError(
                f"Use {product.operational_unit_name} or {product.base_unit} for {product.name}."
            )
    else:
        if unit != product.base_unit:
            raise ValidationError(f"Use {product.base_unit} for {product.name}.")
        base_quantity = entered
    quantized = base_quantity.quantize(Decimal("0.001"))
    if quantized != base_quantity:
        raise ValidationError(
            f"{product.name} can be recorded in increments supported by its base stock unit."
        )
    return quantized


def _refresh_cleaning_timer_alerts(assignments):
    """Persist one 15-minute warning and one overdue alert per current deadline."""
    now = timezone.now()
    for assignment in assignments:
        if assignment.status != "IN_PROGRESS" or not assignment.started_at or not assignment.cleaning_deadline_at:
            continue
        changed = []
        warning_at = assignment.started_at + timedelta(minutes=15)
        if now >= warning_at and assignment.warning_sent_at is None:
            assignment.warning_sent_at = now
            changed.append("warning_sent_at")
        if now >= assignment.cleaning_deadline_at and assignment.overdue_alert_sent_at is None:
            assignment.overdue_alert_sent_at = now
            changed.append("overdue_alert_sent_at")
        if changed:
            assignment.save(update_fields=changed)



@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def dashboard(request):

    # ---------------------------------------------------------
    # HOTEL ACCESS
    # ---------------------------------------------------------

    hotels = get_accessible_hotels(request.user)

    today = timezone.localdate()
    is_hk_staff = (
        request.user.role == "HOUSEKEEPING"
        and not is_department_head(request.user)
    )

    # ---------------------------------------------------------
    # ROOM COUNTS
    # ---------------------------------------------------------

    assigned_room_ids = CleaningAssignment.objects.filter(
        room__hotel__in=hotels,
        status__in=("ASSIGNED", "IN_PROGRESS", "INSPECTION"),
    ).values_list("room_id", flat=True)

    dirty_rooms = (
        Room.objects
        .filter(
            hotel__in=hotels,
            status__in=[
                "VACANT_DIRTY",
                "OCCUPIED_DIRTY",
            ],
        )
        .exclude(pk__in=assigned_room_ids)
        .select_related("hotel")
        .order_by(
            "hotel__name",
            "room_number",
        )
    )

    dirty_room_count = dirty_rooms.count()

    # ---------------------------------------------------------
    # ACTIVE CLEANING ASSIGNMENTS
    # ---------------------------------------------------------

    active_assignments = (
        CleaningAssignment.objects
        .filter(
            room__hotel__in=hotels,
            status__in=[
                "ASSIGNED",
                "IN_PROGRESS",
                "INSPECTION",
            ],
        )
        .select_related(
            "room",
            "room__hotel",
            "assigned_to",
            "assigned_by",
            "inspected_by",
        )
        .order_by(
            "room__hotel__name",
            "room__room_number",
        )
    )

    if is_hk_staff:
        active_assignments = active_assignments.filter(
            assigned_to=request.user,
        )

    assigned_count = active_assignments.filter(
        status="ASSIGNED"
    ).count()

    in_progress_count = active_assignments.filter(
        status="IN_PROGRESS"
    ).count()

    inspection_count = active_assignments.filter(
        status="INSPECTION"
    ).count()

    timer_assignments = list(active_assignments.filter(status="IN_PROGRESS"))
    _refresh_cleaning_timer_alerts(timer_assignments)
    timer_assignments = list(active_assignments.filter(status="IN_PROGRESS"))
    timer_warnings = [
        item for item in timer_assignments
        if item.warning_sent_at and not item.overdue_alert_sent_at and not item.time_extensions.exists()
    ]
    overdue_cleanings = [
        item for item in timer_assignments
        if item.overdue_alert_sent_at
    ]

    if is_hk_staff:
        return render(
            request,
            "housekeeping/dashboard_staff.html",
            {
                "active_assignments": active_assignments,
                "assigned_count": assigned_count,
                "in_progress_count": in_progress_count,
                "inspection_count": inspection_count,
                "timer_assignments": timer_assignments,
            },
        )

    # ---------------------------------------------------------
    # TODAY'S CLEANING ACTIVITY
    # ---------------------------------------------------------

    cleaned_today = (
        CleaningLog.objects
        .filter(
            room__hotel__in=hotels,
            cleaned_at__date=today,
        )
        .select_related(
            "room",
            "room__hotel",
            "cleaned_by",
        )
        .order_by(
            "-cleaned_at",
        )
    )

    cleaned_today_count = cleaned_today.count()

    # ---------------------------------------------------------
    # TODAY'S MATERIAL USAGE
    # ---------------------------------------------------------

    material_usage_today = (
        CleaningMaterialUsage.objects
        .filter(
            assignment__room__hotel__in=hotels,
            recorded_at__date=today,
        )
        .select_related(
            "assignment",
            "assignment__room",
            "product",
            "recorded_by",
        )
        .order_by(
            "-recorded_at",
        )
    )

    materials_used_today = (
        material_usage_today
        .values(
            "product__name",
            "product__base_unit",
        )
        .annotate(
            total_quantity=Sum("quantity"),
        )
        .order_by(
            "product__name",
        )
    )

    # ---------------------------------------------------------
    # HOUSEKEEPING STOCK
    # ---------------------------------------------------------

    housekeeping_departments = (
        request.user.department
        if request.user.role == "HOUSEKEEPING"
        else None
    )

    if housekeeping_departments:
        housekeeping_stock = (
            Stock.objects
            .select_related(
                "product",
                "department",
                "department__hotel",
            )
            .filter(
                department=housekeeping_departments,
                product__is_active=True,
            )
            .filter(
                Q(product__usage_type__in=("INTERNAL", "CONSUMABLE"))
                | Q(product__usage_type="RESALE", product__housekeeping_issue_eligible=True)
                | Q(product__usage_type="RESALE", product__is_guest_amenity=True)
            )
            .order_by(
                "product__name",
            )
        )
    else:
        housekeeping_stock = (
            Stock.objects
            .select_related(
                "product",
                "department",
                "department__hotel",
            )
            .filter(
                department__hotel__in=hotels,
                department__department_type="HOUSEKEEPING",
                department__is_active=True,
                product__is_active=True,
            )
            .filter(
                Q(product__usage_type__in=("INTERNAL", "CONSUMABLE"))
                | Q(product__usage_type="RESALE", product__housekeeping_issue_eligible=True)
                | Q(product__usage_type="RESALE", product__is_guest_amenity=True)
            )
            .order_by(
                "department__hotel__name",
                "product__name",
            )
        )

    low_stock_items = [
        stock for stock in housekeeping_stock
        if not (stock.product.product_type == "HOUSEKEEPING" and stock.product.requires_preparation)
        and stock.quantity <= stock.product.reorder_level
    ]
    prepared_departments = (
        Department.objects.filter(pk=housekeeping_departments.pk)
        if housekeeping_departments else Department.objects.filter(
            hotel__in=hotels, department_type="HOUSEKEEPING", is_active=True,
        )
    )
    for prepared in PreparedIngredientStock.objects.select_related(
        "product", "department", "department__hotel",
    ).filter(
        department__in=prepared_departments, product__is_active=True,
        product__requires_preparation=True, product__product_type="HOUSEKEEPING",
    ):
        if prepared.quantity <= prepared.product.reorder_level:
            low_stock_items.append(SimpleNamespace(
                product=prepared.product, department=prepared.department,
                quantity=prepared.quantity,
            ))

    # ---------------------------------------------------------
    # LOST & FOUND
    # ---------------------------------------------------------

    lost_found_open = (
        LostFoundItem.objects
        .filter(
            hotel__in=hotels,
            status="FOUND",
        )
        .select_related(
            "hotel",
            "room",
            "found_by",
        )
        .order_by(
            "-found_at",
        )
    )

    lost_found_count = lost_found_open.count()

    lost_found_today_count = (
        LostFoundItem.objects
        .filter(
            hotel__in=hotels,
            found_at__date=today,
        )
        .count()
    )

    # ---------------------------------------------------------
    # HOTEL-WIDE LINEN POSITION (ledger-derived)
    # ---------------------------------------------------------

    linen_items = (
        LinenItem.objects
        .filter(
            product__hotel__in=hotels,
            is_active=True,
            product__is_active=True,
        )
        .select_related("product", "product__hotel")
        .order_by("product__hotel__name", "product__name")
    )

    linen_totals = {
        "store": Decimal("0"),
        "housekeeping": Decimal("0"),
        "laundry": Decimal("0"),
        "discrepancy": Decimal("0"),
        "damaged": Decimal("0"),
        "lost": Decimal("0"),
        "written_off": Decimal("0"),
    }
    for linen_item in linen_items:
        summary = get_linen_summary(linen_item)
        for key in linen_totals:
            linen_totals[key] += summary[key]

    staff_linen_requests_count = LinenRequest.objects.filter(
        request_type="LAUNDRY",
        requested_by__department__hotel__in=hotels,
        requested_by__department__department_type="HOUSEKEEPING",
        status__in=("PENDING", "APPROVED", "PARTIAL"),
    ).count()

    # ---------------------------------------------------------
    # RENDER
    # ---------------------------------------------------------

    return render(
        request,
        "housekeeping/dashboard.html",
        {
            "dirty_rooms": dirty_rooms,
            "dirty_room_count": dirty_room_count,

            "active_assignments": active_assignments,
            "assigned_count": assigned_count,
            "in_progress_count": in_progress_count,
            "inspection_count": inspection_count,

            "cleaned_today": cleaned_today,
            "cleaned_today_count": cleaned_today_count,

            "materials_used_today": materials_used_today,
            "material_usage_today": material_usage_today,

            "housekeeping_stock": housekeeping_stock,
            "low_stock_items": low_stock_items,

            "lost_found_open": lost_found_open,
            "lost_found_count": lost_found_count,
            "lost_found_today_count": lost_found_today_count,
            "linen_totals": linen_totals,
            "staff_linen_requests_count": staff_linen_requests_count,
            "timer_assignments": timer_assignments,
            "timer_warnings": timer_warnings,
            "overdue_cleanings": overdue_cleanings,
        },
    )

from housekeeping.models import CleaningLog



@role_required("HOUSEKEEPING", "MANAGER", "ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT")
def cleaning_history(request):
    hotels = get_accessible_hotels(request.user)

    # Start with records belonging only to accessible hotels.
    logs = (
        CleaningLog.objects
        .filter(room__hotel__in=hotels)
        .select_related(
            "room",
            "room__hotel",
            "cleaned_by",
            "assignment",
        )
        .prefetch_related(
            "assignment__linen_checks__linen_item__product",
            "assignment__linen_submissions__submitted_by",
        )
    )

    # Regular staff may review only their own cleaning records.
    # Department heads may review records for their assigned hotel.
    staff_history_only = (
        request.user.role == "HOUSEKEEPING"
        and not is_department_head(request.user)
    )
    if staff_history_only:
        logs = logs.filter(cleaned_by=request.user)

    # Filter dropdown options are restricted to accessible hotels.
    available_hotels = hotels.filter(
        is_active=True,
    ).order_by("name")

    available_housekeepers = (
        User.objects
        .filter(
            role="HOUSEKEEPING",
            hotel__in=hotels,
            is_active=True,
        )
        .order_by("username")
        .distinct()
    )

    if staff_history_only:
        available_hotels = available_hotels.filter(pk=request.user.hotel_id)
        available_housekeepers = available_housekeepers.filter(pk=request.user.pk)

    # Read filter values.
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    hotel_id = request.GET.get("hotel", "").strip()
    housekeeper_id = request.GET.get("housekeeper", "").strip()
    previous_status = request.GET.get(
        "previous_status", ""
    ).strip()

    # Validate dates before filtering.
    parsed_from = parse_date(date_from) if date_from else None
    parsed_to = parse_date(date_to) if date_to else None

    if date_from and parsed_from:
        logs = logs.filter(cleaned_at__date__gte=parsed_from)

    if date_to and parsed_to:
        logs = logs.filter(cleaned_at__date__lte=parsed_to)

    # Invalid or inaccessible IDs simply produce no matching records.
    if hotel_id:
        logs = logs.filter(
            room__hotel__pk=hotel_id,
        )

    if housekeeper_id:
        logs = logs.filter(
            cleaned_by__pk=housekeeper_id,
        )

    allowed_statuses = {
        "VACANT_DIRTY",
        "OCCUPIED_DIRTY",
    }

    if previous_status in allowed_statuses:
        logs = logs.filter(
            previous_status=previous_status,
        )
    elif previous_status:
        # Ignore unsupported status values rather than accepting
        # arbitrary query parameters.
        previous_status = ""

    logs = logs.order_by("-cleaned_at", "-pk")

    # Keep the history manageable as records accumulate.
    paginator = Paginator(logs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "housekeeping/history.html",
        {
            "logs": page_obj.object_list,
            "page_obj": page_obj,
            "available_hotels": available_hotels,
            "available_housekeepers": available_housekeepers,
            "date_from": date_from,
            "date_to": date_to,
            "selected_hotel": hotel_id,
            "selected_housekeeper": housekeeper_id,
            "selected_previous_status": previous_status,
        },
    )


@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)

def assign_room(request, room_id):

    from housekeeping.workflows.assign_room import (
        assign_room as assign_room_workflow,
    )

    room = get_object_or_404(
        Room,
        id=room_id,
    )

    if not user_can_access_hotel(
        request.user,
        room.hotel,
    ):
        raise PermissionDenied(
            "You do not have access to this hotel's housekeeping operations."
        )

    from inventory.models import Department

    housekeeping_department = get_object_or_404(
        Department,
        hotel=room.hotel,
        department_type="HOUSEKEEPING",
        is_active=True,
    )

    if not can_manage_department(
        request.user,
        housekeeping_department,
    ):
        raise PermissionDenied(
            "You do not have permission to manage Housekeeping assignments."
        )

    housekeepers = User.objects.filter(
        role="HOUSEKEEPING",
        department=housekeeping_department,
        is_active=True,
    ).order_by(
        "username",
    )

    if request.method == "POST":

        try:

            assign_room_workflow(
                room=room,
                assigned_by=request.user,
                housekeeper_id=request.POST.get("user"),
            )

        except PermissionDenied as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                request.path,
            )

        except ValidationError as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                request.path,
            )

        messages.success(
            request,
            f"Room {room.room_number} assigned.",
        )

        return redirect(
            "housekeeping_dashboard",
        )

    return render(
        request,
        "housekeeping/assign_room.html",
        {
            "room": room,
            "housekeepers": housekeepers,
        },
    )


@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def reassign_cleaning_assignment(request, assignment_id):
    from housekeeping.workflows.assign_room import (
        reassign_room as reassign_room_workflow,
    )

    assignment = get_object_or_404(
        CleaningAssignment.objects.select_related(
            "room", "room__hotel", "assigned_to", "assigned_by"
        ),
        pk=assignment_id,
    )

    if not user_can_access_hotel(request.user, assignment.room.hotel):
        raise PermissionDenied(
            "You do not have access to this hotel's housekeeping operations."
        )

    from inventory.models import Department

    housekeeping_department = get_object_or_404(
        Department,
        hotel=assignment.room.hotel,
        department_type="HOUSEKEEPING",
        is_active=True,
    )
    if not can_manage_department(request.user, housekeeping_department):
        raise PermissionDenied(
            "You do not have permission to reassign Housekeeping tasks."
        )

    housekeepers = User.objects.filter(
        role="HOUSEKEEPING",
        department=housekeeping_department,
        is_active=True,
    ).order_by("username")

    if request.method == "POST":
        try:
            reassign_room_workflow(
                assignment=assignment,
                reassigned_by=request.user,
                housekeeper_id=request.POST.get("user"),
                reason=request.POST.get("reason"),
            )
        except (PermissionDenied, ValidationError) as exc:
            messages.error(request, str(exc))
            return redirect(request.path)

        messages.success(
            request,
            f"Room {assignment.room.room_number} reassigned successfully.",
        )
        return redirect("housekeeping_dashboard")

    return render(
        request,
        "housekeeping/reassign_room.html",
        {
            "assignment": assignment,
            "room": assignment.room,
            "housekeepers": housekeepers,
            "reassignment_history": assignment.reassignments.select_related(
                "previous_assignee", "new_assignee", "reassigned_by"
            ),
        },
    )



@role_required(
    "HOUSEKEEPING", "FRONTDESK", "MAINTENANCE", "MANAGER",
    "ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT",
    "ACCOUNTANT", "RESTAURANT", "STORE", "KITCHEN", "LAUNDRY",
    "GYM", "BOUTIQUE", "SECURITY", "SALON",
)
def lost_found_list(request):

    from accounts.services.access import (
        get_accessible_hotels,
    )

    hotels = get_accessible_hotels(
        request.user,
    )

    items = (
        LostFoundItem.objects
        .select_related(
            "hotel",
            "room",
            "found_by",
            "claimed_verified_by",
            "disposed_by",
        )
        .filter(
            hotel__in=hotels,
        )
        .order_by(
            "-found_at",
        )
    )

    from housekeeping.workflows.lost_found import can_manage_lost_found
    can_manage_lost_found = can_manage_lost_found(request.user)

    return render(
        request,
        "housekeeping/lost_found_list.html",
        {
            "items": items,
            "can_manage_lost_found": can_manage_lost_found,
        },
    )



@role_required(
    "HOUSEKEEPING", "FRONTDESK", "MAINTENANCE", "MANAGER",
    "ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT",
    "ACCOUNTANT", "RESTAURANT", "STORE", "KITCHEN", "LAUNDRY",
    "GYM", "BOUTIQUE", "SECURITY", "SALON",
)
def lost_found_create(request):

    from housekeeping.workflows.lost_found import (
        record_item,
    )

    from accounts.services.access import (
        get_accessible_hotels,
    )

    hotels = get_accessible_hotels(
        request.user,
    )

    rooms = (
        Room.objects
        .filter(
            hotel__in=hotels,
        )
        .select_related(
            "hotel",
        )
        .order_by(
            "hotel__name",
            "room_number",
        )
    )

    if request.method == "POST":

        hotel_id = request.POST.get("hotel")
        room_id = request.POST.get("room")

        hotel = get_object_or_404(
            hotels,
            pk=hotel_id,
        )

        room = None

        if room_id:
            room = get_object_or_404(
                Room,
                pk=room_id,
                hotel=hotel,
            )

        try:

            record_item(
                hotel=hotel,
                room=room,
                description=request.POST.get(
                    "description",
                ),
                found_by=request.user,
            )

        except ValidationError as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                request.path,
            )

        messages.success(
            request,
            "Item recorded successfully.",
        )

        return redirect(
            "housekeeping_lost_found",
        )

    return render(
        request,
        "housekeeping/lost_found_create.html",
        {
            "hotels": hotels,
            "rooms": rooms,
        },
    )
@role_required(
    "HOUSEKEEPING", "FRONTDESK", "MAINTENANCE", "MANAGER",
    "ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT",
    "ACCOUNTANT", "RESTAURANT", "STORE", "KITCHEN", "LAUNDRY",
    "GYM", "BOUTIQUE", "SECURITY",
)
def lost_found_claim(request, item_id):

    from housekeeping.workflows.lost_found import (
        claim_item,
    )

    hotels = get_accessible_hotels(
        request.user,
    )

    item = get_object_or_404(
        LostFoundItem.objects.select_related(
            "hotel",
            "room",
            "found_by",
        ),
        pk=item_id,
        hotel__in=hotels,
    )

    if request.method == "POST":

        try:

            claim_item(
                item=item,
                user=request.user,
                claimant=request.POST.get(
                    "claimant",
                ),
            )

        except (
            ValidationError,
            PermissionDenied,
        ) as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                "housekeeping_lost_found",
            )

        messages.success(
            request,
            "Lost & Found item marked as claimed.",
        )

        return redirect(
            "housekeeping_lost_found",
        )

    return render(
        request,
        "housekeeping/lost_found_claim.html",
        {
            "item": item,
        },
    )
@role_required(
    "HOUSEKEEPING", "FRONTDESK", "MAINTENANCE", "MANAGER",
    "ADMIN", "DIRECTOR", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT",
    "ACCOUNTANT", "RESTAURANT", "STORE", "KITCHEN", "LAUNDRY",
    "GYM", "BOUTIQUE", "SECURITY",
)
def lost_found_dispose(request, item_id):

    from housekeeping.workflows.lost_found import (
        dispose_item,
    )

    hotels = get_accessible_hotels(
        request.user,
    )

    item = get_object_or_404(
        LostFoundItem.objects.select_related(
            "hotel",
            "room",
            "found_by",
        ),
        pk=item_id,
        hotel__in=hotels,
    )

    if request.method != "POST":

        return redirect(
            "housekeeping_lost_found",
        )

    try:

        dispose_item(
            item=item,
            user=request.user,
        )

    except (
        ValidationError,
        PermissionDenied,
    ) as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "housekeeping_lost_found",
        )

    messages.success(
        request,
        "Lost & Found item marked as disposed.",
    )

    return redirect(
        "housekeeping_lost_found",
    )


@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)

def extend_cleaning_time(request, assignment_id):
    if request.method != "POST":
        return redirect("housekeeping_dashboard")

    hotels = get_accessible_hotels(request.user)
    assignment = get_object_or_404(
        CleaningAssignment.objects.select_related("room", "room__hotel"),
        pk=assignment_id,
        room__hotel__in=hotels,
        status="IN_PROGRESS",
    )
    department = Department.objects.filter(
        hotel=assignment.room.hotel,
        department_type="HOUSEKEEPING",
        is_active=True,
    ).first()
    if request.user.role == "HOUSEKEEPING":
        if not is_department_head(request.user) or not department or request.user.department_id != department.id:
            raise PermissionDenied("Only this hotel's Housekeeping Head may extend cleaning time.")
    elif not department or not can_manage_department(request.user, department):
        raise PermissionDenied("You cannot manage this hotel's Housekeeping tasks.")

    try:
        minutes = int(request.POST.get("minutes", ""))
    except (TypeError, ValueError):
        messages.error(request, "Choose a valid extension.")
        return redirect("housekeeping_dashboard")
    reason = request.POST.get("reason", "").strip()
    if minutes not in (10, 20, 30):
        messages.error(request, "Extensions must be 10, 20 or 30 minutes.")
        return redirect("housekeeping_dashboard")
    if not reason:
        messages.error(request, "Please provide a reason for the extension.")
        return redirect("housekeeping_dashboard")
    if not assignment.cleaning_deadline_at:
        messages.error(request, "This assignment has no active cleaning deadline.")
        return redirect("housekeeping_dashboard")

    from django.db import transaction
    from .models import CleaningTimeExtension
    with transaction.atomic():
        assignment = CleaningAssignment.objects.select_for_update().get(pk=assignment.pk)
        previous_deadline = assignment.cleaning_deadline_at
        new_deadline = previous_deadline + timedelta(minutes=minutes)
        CleaningTimeExtension.objects.create(
            assignment=assignment,
            minutes_added=minutes,
            reason=reason,
            extended_by=request.user,
            previous_deadline_at=previous_deadline,
            new_deadline_at=new_deadline,
        )
        assignment.cleaning_deadline_at = new_deadline
        assignment.overdue_alert_sent_at = None
        assignment.save(update_fields=["cleaning_deadline_at", "overdue_alert_sent_at"])
    messages.success(request, f"Room {assignment.room.room_number} extended by {minutes} minutes.")
    return redirect("housekeeping_dashboard")


def start_cleaning(request, room_id):

    from housekeeping.workflows.start_cleaning import (
        start_cleaning as start_cleaning_workflow,
    )

    room = get_object_or_404(
        Room,
        id=room_id,
    )

    if not user_can_access_hotel(
        request.user,
        room.hotel,
    ):
        raise PermissionDenied(
            "You do not have access to this hotel's housekeeping operations."
        )

    try:

        start_cleaning_workflow(
            room=room,
            user=request.user,
        )

    except (ValidationError, PermissionDenied) as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "housekeeping_dashboard",
        )

    messages.success(
        request,
        f"Cleaning started for Room {room.room_number}.",
    )

    return redirect(
        "housekeeping_dashboard",
    )

@role_required("HOUSEKEEPING", "ADMIN")
def finish_cleaning(request, room_id):
    from housekeeping.workflows.finish_cleaning import finish_cleaning as finish_cleaning_workflow
    from housekeeping.workflows.linen_check import (
        get_or_create_linen_checks,
        save_linen_checks,
    )
    from housekeeping.workflows.material_custody import request_staff_material_return

    room = get_object_or_404(Room.objects.select_related("hotel"), id=room_id)
    if not user_can_access_hotel(request.user, room.hotel):
        raise PermissionDenied("You do not have access to this hotel's housekeeping operations.")
    assignment = get_object_or_404(
        CleaningAssignment.objects.select_related("room__hotel", "assigned_to"),
        room=room, status="IN_PROGRESS",
    )
    if assignment.assigned_to_id != request.user.pk:
        raise PermissionDenied("You can only finish your own cleaning assignment.")

    try:
        linen_checks = get_or_create_linen_checks(
            assignment=assignment,
            user=request.user,
        )
    except ValidationError as exc:
        messages.error(request, str(exc))
        return redirect("housekeeping_dashboard")

    def get_material_rows(lock=False):
        rows = {}
        issues = assignment.material_issues.select_related("product").order_by(
            "issued_at", "id"
        )
        if lock:
            issues = issues.select_for_update()
        for issue in issues:
            pending_return = issue.returns.filter(status="PENDING").aggregate(
                total=Sum("quantity")
            )["total"] or Decimal("0.000")
            remaining = max(issue_remaining(issue) - pending_return, Decimal("0.000"))
            if remaining <= 0:
                continue
            row = rows.setdefault(issue.product_id, {
                "product": issue.product,
                "remaining": Decimal("0.000"),
                "issues": [],
                "staff_lines": [],
            })
            row["remaining"] += remaining
            row["issues"].append(issue)

        staff_lines = StaffMaterialCustodyLine.objects.filter(
            custody__hotel=room.hotel,
            custody__staff=assignment.assigned_to,
            custody__status="ACCEPTED",
        ).select_related("product", "custody").order_by(
            "custody__accepted_at", "id"
        )
        if lock:
            staff_lines = staff_lines.select_for_update()
        for line in staff_lines:
            pending_return = line.returns.filter(status="PENDING").aggregate(
                total=Sum("quantity")
            )["total"] or Decimal("0.000")
            remaining = max(
                staff_custody_line_remaining(line) - pending_return,
                Decimal("0.000"),
            )
            if remaining <= 0:
                continue
            row = rows.setdefault(line.product_id, {
                "product": line.product,
                "remaining": Decimal("0.000"),
                "issues": [],
                "staff_lines": [],
            })
            row["remaining"] += remaining
            row["staff_lines"].append(line)
        return rows

    if request.method == "POST":
        try:
            with transaction.atomic():
                submitted_checks = {}
                for check in linen_checks:
                    item_id = str(check.linen_item_id)
                    submitted_checks[item_id] = {
                        "found_quantity": request.POST.get(f"linen_found_{item_id}", "0"),
                        "dirty_collected_quantity": request.POST.get(f"linen_dirty_{item_id}", "0"),
                        "clean_issued_quantity": request.POST.get(f"linen_clean_{item_id}", "0"),
                        "note": request.POST.get(f"linen_note_{item_id}", ""),
                    }
                save_linen_checks(
                    assignment=assignment,
                    user=request.user,
                    checks=submitted_checks,
                )

                material_rows = get_material_rows(lock=True)

                # Consume stock from both room-specific issues and the staff
                # member's direct custody. The service allocates usage FIFO.
                for product_id, row in material_rows.items():
                    product = row["product"]
                    field_name = (
                        f"replenish_{product_id}"
                        if product.is_guest_amenity
                        else f"clean_{product_id}"
                    )
                    raw = request.POST.get(field_name, "").strip()
                    if not raw:
                        continue
                    try:
                        entered_quantity = Decimal(raw)
                    except (InvalidOperation, TypeError, ValueError):
                        raise ValidationError(f"Enter a valid quantity for {product.name}.")
                    if not entered_quantity.is_finite() or entered_quantity < 0:
                        raise ValidationError(f"Enter a valid non-negative quantity for {product.name}.")
                    if entered_quantity > 0:
                        entered_unit = _housekeeping_operational_unit(product)
                        quantity = _housekeeping_quantity_to_base(
                            product, entered_quantity, entered_unit
                        )
                        purpose = "ROOM_REPLENISHMENT" if product.is_guest_amenity else "CLEANING"
                        note = (
                            "Guest amenity placed in the room during cleaning."
                            if product.is_guest_amenity
                            else "Material consumed for cleaning the room."
                        )
                        consume_assigned_material(
                            assignment=assignment,
                            product=product,
                            quantity=quantity,
                            user=request.user,
                            purpose=purpose,
                            notes=note,
                            entered_quantity=entered_quantity,
                            entered_unit=entered_unit,
                        )

                # Unused quantities from either custody source are submitted
                # for physical verification by the Housekeeping Head.
                for product_id, row in material_rows.items():
                    product = row["product"]
                    raw_return = request.POST.get(f"return_{product_id}", "").strip()
                    if not raw_return:
                        continue
                    try:
                        entered_return_quantity = Decimal(raw_return)
                    except (InvalidOperation, TypeError, ValueError):
                        raise ValidationError(f"Enter a valid return quantity for {product.name}.")
                    if not entered_return_quantity.is_finite() or entered_return_quantity < 0:
                        raise ValidationError(f"Enter a valid non-negative return quantity for {product.name}.")
                    entered_unit = _housekeeping_operational_unit(product)
                    return_quantity = (
                        _housekeeping_quantity_to_base(product, entered_return_quantity, entered_unit)
                        if entered_return_quantity > 0 else Decimal("0")
                    )
                    remaining_to_return = return_quantity

                    for issue in row["issues"]:
                        if remaining_to_return <= 0:
                            break
                        pending = issue.returns.filter(status="PENDING").aggregate(
                            total=Sum("quantity")
                        )["total"] or Decimal("0.000")
                        available = max(issue_remaining(issue) - pending, Decimal("0.000"))
                        quantity = min(available, remaining_to_return)
                        if quantity > 0:
                            request_unused_material_return(
                                issue=issue,
                                quantity=quantity,
                                returned_by=request.user,
                                notes="Unused material returned after room cleaning.",
                                entered_quantity=product.to_operational_unit(quantity),
                                entered_unit=entered_unit,
                            )
                            remaining_to_return -= quantity

                    for line in row["staff_lines"]:
                        if remaining_to_return <= 0:
                            break
                        pending = line.returns.filter(status="PENDING").aggregate(
                            total=Sum("quantity")
                        )["total"] or Decimal("0.000")
                        available = max(
                            staff_custody_line_remaining(line) - pending,
                            Decimal("0.000"),
                        )
                        quantity = min(available, remaining_to_return)
                        if quantity > 0:
                            request_staff_material_return(
                                line=line,
                                quantity=quantity,
                                returned_by=request.user,
                                notes="Unused staff-custody material returned after room cleaning.",
                                entered_quantity=product.to_operational_unit(quantity),
                                entered_unit=entered_unit,
                            )
                            remaining_to_return -= quantity

                    if remaining_to_return > 0:
                        raise ValidationError(
                            f"The return quantity for {product.name} exceeds the unused quantity in your custody."
                        )

                finish_cleaning_workflow(room=room, user=request.user)
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, str(exc))
            return redirect("housekeeping_finish_cleaning", room_id=room.pk)
        messages.success(request, f"Room {room.room_number} is waiting for inspection.")
        return redirect("housekeeping_dashboard")

    material_rows = get_material_rows()
    cleaning_items = []
    amenity_items = []
    for row in material_rows.values():
        item = {
            "product": row["product"],
            "remaining": row["remaining"],
            "remaining_display": row["product"].to_operational_unit(row["remaining"]),
            "unit": _housekeeping_operational_unit(row["product"]),
        }
        (amenity_items if row["product"].is_guest_amenity else cleaning_items).append(item)
    cleaning_items.sort(key=lambda item: item["product"].name.lower())
    amenity_items.sort(key=lambda item: item["product"].name.lower())

    return render(request, "housekeeping/finish_cleaning.html", {
        "assignment": assignment,
        "checks": linen_checks,
        "cleaning_items": cleaning_items,
        "amenity_items": amenity_items,
        "has_material_items": bool(cleaning_items or amenity_items),
    })

@role_required("HOUSEKEEPING", "ADMIN")
def cleaning_material_custody(request, assignment_id):
    assignment = get_object_or_404(
        CleaningAssignment.objects.select_related("room__hotel", "assigned_to"), pk=assignment_id
    )
    if not user_can_access_hotel(request.user, assignment.room.hotel):
        raise PermissionDenied("You do not have access to this hotel's Housekeeping operations.")
    department = assignment.room.hotel.departments.filter(
        department_type="HOUSEKEEPING", is_active=True
    ).first()
    if not department:
        raise PermissionDenied("No active Housekeeping department exists for this hotel.")
    is_assignee = assignment.assigned_to_id == request.user.pk
    can_manage = can_manage_department(request.user, department)
    can_issue = can_manage and assignment.status in ("ASSIGNED", "IN_PROGRESS")
    if not is_assignee and not can_manage:
        raise PermissionDenied("You cannot access this assignment's material custody.")

    if request.method == "POST":
        action = request.POST.get("action", "").strip()
        try:
            if action == "issue" and can_issue:
                product = Product.objects.get(pk=request.POST.get("product_id"), hotel=assignment.room.hotel)
                issue = issue_material_to_assignment(
                    assignment=assignment, product=product,
                    quantity=Decimal(request.POST.get("quantity", "")), issued_by=request.user,
                )
                messages.success(request, f"Issued {issue.quantity} {issue.product.portion_unit if issue.product.product_type == 'HOUSEKEEPING' and issue.product.requires_preparation else issue.product.base_unit} of {issue.product.name}.")
            elif action == "return" and is_assignee:
                issue = get_object_or_404(
                    CleaningMaterialIssue.objects.select_related("assignment", "product"),
                    pk=request.POST.get("issue_id"), assignment=assignment,
                )
                returned = request_unused_material_return(
                    issue=issue, quantity=Decimal(request.POST.get("quantity", "")),
                    returned_by=request.user, notes=request.POST.get("notes", "").strip(),
                )
                messages.success(request, f"Return of {returned.quantity} {returned.issue.product.name} submitted for confirmation.")
            else:
                raise PermissionDenied("You are not authorized to perform this material action.")
        except (Product.DoesNotExist, InvalidOperation, TypeError, ValueError, ValidationError, PermissionDenied) as exc:
            messages.error(request, str(exc) or "Please check the material details.")
        return redirect("housekeeping_material_custody", assignment_id=assignment.pk)

    issues = []
    for issue in assignment.material_issues.select_related("product", "issued_by").prefetch_related("returns").order_by("issued_at", "id"):
        consumed = issue.usages.aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        confirmed_returned = issue.returns.filter(status="CONFIRMED").aggregate(
            total=Sum("quantity")
        )["total"] or Decimal("0")
        issues.append({
            "issue": issue,
            "remaining": issue_remaining(issue),
            "consumed": consumed,
            "confirmed_returned": confirmed_returned,
            "pending_returns": issue.returns.filter(status="PENDING"),
        })
    products = Product.objects.filter(
        hotel=assignment.room.hotel, is_active=True, departments=department,
    ).filter(
        Q(usage_type__in=("INTERNAL", "CONSUMABLE"))
        | Q(usage_type="RESALE", housekeeping_issue_eligible=True)
        | Q(usage_type="RESALE", is_guest_amenity=True)
    ).order_by("name").distinct() if can_issue else Product.objects.none()
    return render(request, "housekeeping/material_custody.html", {
        "assignment": assignment, "issues": issues, "products": products,
        "can_issue": can_issue, "can_manage": can_manage, "is_assignee": is_assignee,
    })



@role_required("HOUSEKEEPING", "MANAGER", "ADMIN", "DIRECTOR")
def housekeeping_staff_material_custody(request):
    hotels = get_accessible_hotels(request.user)
    if request.user.role == "HOUSEKEEPING":
        department = request.user.department
        if not department or department.department_type != "HOUSEKEEPING":
            raise PermissionDenied("Only Housekeeping staff can access staff material custody.")
        hotel = department.hotel
        is_manager = can_manage_department(request.user, department)
    else:
        hotel_id = request.GET.get("hotel") or request.POST.get("hotel_id")
        hotel = hotels.filter(pk=hotel_id).first() if hotel_id else hotels.first()
        if not hotel:
            raise PermissionDenied("No accessible hotel is available.")
        department = hotel.departments.filter(department_type="HOUSEKEEPING", is_active=True).first()
        if not department:
            raise PermissionDenied("No active Housekeeping department exists for this hotel.")
        is_manager = can_manage_department(request.user, department)
    if not is_manager and request.user.role != "HOUSEKEEPING":
        raise PermissionDenied("Only Housekeeping management or the selected staff member can access this page.")

    if request.method == "POST":
        action = request.POST.get("action", "").strip()
        try:
            if action == "issue" and is_manager:
                staff = get_object_or_404(User.objects.filter(role="HOUSEKEEPING", department=department, is_active=True).exclude(is_department_head=True), pk=request.POST.get("staff_id"))
                product_ids = request.POST.getlist("product_id[]") or request.POST.getlist("product_id")
                quantities = request.POST.getlist("quantity[]") or request.POST.getlist("quantity")
                if len(product_ids) != len(quantities):
                    raise ValidationError("Each selected product must have a quantity.")
                units = request.POST.getlist("unit[]") or request.POST.getlist("unit")
                if len(units) != len(product_ids):
                    raise ValidationError("Each stock item must include its working unit.")
                items = [
                    (get_object_or_404(Product, pk=pid, hotel=hotel), qty, unit)
                    for pid, qty, unit in zip(product_ids, quantities, units)
                    if pid and qty
                ]
                custody = create_staff_material_custody(
                    hotel=hotel, staff=staff, items=items, issued_by=request.user,
                    notes=request.POST.get("notes", "").strip(),
                )
                messages.success(request, f"Custody #{custody.pk} issued directly to {staff}.")
            elif action == "cancel" and is_manager:
                custody = get_object_or_404(StaffMaterialCustody, pk=request.POST.get("custody_id"), hotel=hotel)
                cancel_staff_material_custody(custody=custody, cancelled_by=request.user)
                messages.success(request, "Unused staff custody cancelled.")
            elif action == "return":
                line = get_object_or_404(StaffMaterialCustodyLine, pk=request.POST.get("line_id"), custody__staff=request.user)
                entered_unit = request.POST.get("unit", "").strip() or _housekeeping_operational_unit(line.product)
                entered_quantity = Decimal(request.POST.get("quantity", "0"))
                if (
                    line.issued_units_per_base_unit
                    and entered_unit == line.issued_unit
                ):
                    base_quantity = (
                        entered_quantity / line.issued_units_per_base_unit
                    ).quantize(Decimal("0.001"))
                else:
                    base_quantity = _housekeeping_quantity_to_base(
                        line.product, entered_quantity, entered_unit
                    )
                returned = request_staff_material_return(
                    line=line, quantity=base_quantity, returned_by=request.user,
                    notes=request.POST.get("notes", "").strip(),
                    entered_quantity=entered_quantity, entered_unit=entered_unit,
                )
                messages.success(request, f"Return of {returned.quantity} {line.product.name} submitted for verification.")
            elif action in ("confirm_return", "reject_return") and is_manager:
                returned = get_object_or_404(StaffMaterialCustodyReturn, pk=request.POST.get("return_id"), line__custody__hotel=hotel, status="PENDING")
                process_staff_material_return(material_return=returned, processed_by=request.user, action="confirm" if action == "confirm_return" else "reject", notes=request.POST.get("notes", "").strip())
                messages.success(request, "Staff material return processed.")
            else:
                raise PermissionDenied("You are not authorized to perform this custody action.")
        except (ValidationError, PermissionDenied, InvalidOperation, TypeError, ValueError) as exc:
            messages.error(request, str(exc) or "Please check the submitted details.")
        return redirect("housekeeping_staff_material_custody")

    if is_manager:
        staff_members = User.objects.filter(role="HOUSEKEEPING", department=department, is_active=True).exclude(is_department_head=True).order_by("first_name", "last_name", "username")
        custodies = StaffMaterialCustody.objects.filter(hotel=hotel).select_related("staff", "issued_by").prefetch_related("lines__product").order_by("-created_at")[:100]
        pending_returns = StaffMaterialCustodyReturn.objects.filter(line__custody__hotel=hotel, status="PENDING").select_related("line__product", "line__custody__staff", "returned_by").order_by("recorded_at")
        products = Product.objects.filter(hotel=hotel, is_active=True, departments=department).filter(Q(usage_type__in=("INTERNAL", "CONSUMABLE")) | Q(usage_type="RESALE", housekeeping_issue_eligible=True) | Q(usage_type="RESALE", is_guest_amenity=True)).order_by("name").distinct()
        staff_lines = []
        staff_balances_map = {}
        balance_lines = StaffMaterialCustodyLine.objects.filter(
            custody__hotel=hotel,
            custody__status="ACCEPTED",
        ).select_related("custody__staff", "product").prefetch_related("usages", "returns")
        for line in balance_lines:
            used = line.usages.aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
            returned = line.returns.filter(status="CONFIRMED").aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
            pending = line.returns.filter(status="PENDING").aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
            remaining = max(line.quantity - used - returned, Decimal("0.000"))
            row = staff_balances_map.setdefault(line.custody.staff_id, {
                "staff": line.custody.staff,
                "lines": [],
                "remaining": Decimal("0.000"),
                "pending": Decimal("0.000"),
            })
            if line.issued_units_per_base_unit:
                convert_for_issue = lambda value: value * line.issued_units_per_base_unit
            elif line.issued_unit == line.product.base_unit:
                convert_for_issue = lambda value: value
            else:
                convert_for_issue = line.product.to_operational_unit
            row["lines"].append({
                "product": line.product,
                "issued": line.issued_quantity if line.issued_quantity is not None else convert_for_issue(line.quantity),
                "used": convert_for_issue(used),
                "returned": convert_for_issue(returned),
                "pending": convert_for_issue(pending),
                "remaining": convert_for_issue(remaining),
                "unit": line.issued_unit or _housekeeping_operational_unit(line.product),
            })
            row["remaining"] += remaining
            row["pending"] += pending
        staff_balances = sorted(
            staff_balances_map.values(),
            key=lambda row: (
                (row["staff"].first_name or "").lower(),
                (row["staff"].last_name or "").lower(),
                row["staff"].username.lower(),
            ),
        )
    else:
        staff_members, pending_returns, products = [], [], Product.objects.none()
        staff_balances = []
        custodies = StaffMaterialCustody.objects.filter(hotel=hotel, staff=request.user).select_related("issued_by").prefetch_related("lines__product").order_by("-created_at")
        staff_lines = StaffMaterialCustodyLine.objects.filter(custody__hotel=hotel, custody__staff=request.user, custody__status="ACCEPTED").select_related("custody", "product").prefetch_related("returns").order_by("-custody__accepted_at")
        staff_lines = [
            {
                "line": line,
                "remaining": staff_custody_line_remaining(line),
                "display_remaining": (
                    staff_custody_line_remaining(line) * line.issued_units_per_base_unit
                    if line.issued_units_per_base_unit
                    else (
                        staff_custody_line_remaining(line)
                        if line.issued_unit == line.product.base_unit
                        else line.product.to_operational_unit(staff_custody_line_remaining(line))
                    )
                ),
                "display_issued": (
                    line.issued_quantity if line.issued_quantity is not None
                    else line.product.to_operational_unit(line.quantity)
                ),
                "unit": line.issued_unit or _housekeeping_operational_unit(line.product),
                "pending_returns": line.returns.filter(status="PENDING"),
            }
            for line in staff_lines
        ]
    return render(request, "housekeeping/staff_material_custody.html", {"hotel": hotel, "is_manager": is_manager, "staff_members": staff_members, "custodies": custodies, "pending_returns": pending_returns, "products": products, "staff_lines": staff_lines, "staff_balances": staff_balances})


@role_required("HOUSEKEEPING", "MANAGER", "ADMIN", "DIRECTOR")
def housekeeping_material_returns(request):
    hotels = get_accessible_hotels(request.user)
    if request.user.role == "HOUSEKEEPING":
        department = request.user.department
        if not department or department.department_type != "HOUSEKEEPING" or not is_department_head(request.user):
            raise PermissionDenied("Only the Housekeeping Head can review material returns.")
        scoped_returns = CleaningMaterialReturn.objects.filter(
            issue__assignment__room__hotel=department.hotel,
        )
    else:
        scoped_returns = CleaningMaterialReturn.objects.filter(
            issue__assignment__room__hotel__in=hotels,
        )

    pending = scoped_returns.filter(status="PENDING")
    if request.method == "POST":
        material_return = get_object_or_404(
            pending.select_related("issue__assignment__room__hotel"), pk=request.POST.get("return_id")
        )
        try:
            action = request.POST.get("action", "")
            if action == "confirm":
                confirm_unused_material_return(material_return=material_return, confirmed_by=request.user)
                messages.success(request, "Unused material return confirmed.")
            elif action == "reject":
                reject_unused_material_return(
                    material_return=material_return, rejected_by=request.user,
                    notes=request.POST.get("notes", "").strip(),
                )
                messages.success(request, "Material return rejected.")
            else:
                raise ValidationError("Choose confirm or reject.")
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, str(exc))
        return redirect("housekeeping_material_returns")

    related = (
        "issue__product", "issue__assignment__room__hotel",
        "issue__assignment__assigned_to", "returned_by", "confirmed_by",
    )
    pending = pending.select_related(*related).order_by("recorded_at", "id")
    history = scoped_returns.filter(status__in=("CONFIRMED", "REJECTED"))
    history_status = request.GET.get("status", "ALL").upper()
    if history_status in ("CONFIRMED", "REJECTED"):
        history = history.filter(status=history_status)
    else:
        history_status = "ALL"
    history = history.select_related(*related).order_by("-confirmed_at", "-recorded_at", "-id")[:100]

    return render(request, "housekeeping/material_returns.html", {
        "pending_returns": pending,
        "history_returns": history,
        "pending_count": scoped_returns.filter(status="PENDING").count(),
        "history_count": scoped_returns.filter(status__in=("CONFIRMED", "REJECTED")).count(),
        "confirmed_count": scoped_returns.filter(status="CONFIRMED").count(),
        "rejected_count": scoped_returns.filter(status="REJECTED").count(),
        "return_view": request.GET.get("view", "pending").lower(),
        "history_status": history_status,
    })


@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def inspect_cleaning(request, room_id):
    from django.db import transaction
    from .models import CleaningInspection
    from housekeeping.workflows.approve_cleaning import approve_cleaning as approve_cleaning_workflow

    room = get_object_or_404(
        Room.objects.select_related("hotel", "category"),
        pk=room_id,
    )
    if not user_can_access_hotel(request.user, room.hotel):
        raise PermissionDenied(
            "You do not have access to this hotel's housekeeping operations."
        )

    department = Department.objects.filter(
        hotel=room.hotel,
        department_type="HOUSEKEEPING",
        is_active=True,
    ).first()
    if not department or not can_manage_department(request.user, department):
        raise PermissionDenied("You do not have permission to inspect Housekeeping work.")

    assignment = get_object_or_404(
        CleaningAssignment.objects.select_related("room", "assigned_to"),
        room=room,
        status="INSPECTION",
    )

    checklist_items = [
        ("bed_made", "Bed properly made and presentation checked"),
        ("bathroom_clean", "Bathroom, toilet and mirrors clean"),
        ("linen", "Linen and towels clean, correct and present"),
        ("amenities", "Guest amenities replenished"),
        ("surfaces", "Furniture and high-touch surfaces clean"),
        ("floor", "Floor and visible areas clean"),
        ("waste", "Waste bins emptied and liners replaced"),
        ("maintenance", "No visible damage or unresolved maintenance issue"),
    ]

    # Inspect only the complimentary supplies the housekeeper actually
    # recorded as placed in this room during this cleaning assignment.
    complimentary_items = list(
        CleaningMaterialUsage.objects
        .filter(
            assignment=assignment,
            purpose="ROOM_REPLENISHMENT",
        )
        .values(
            "product_id",
            "product__name",
            "product__base_unit",
        )
        .annotate(quantity=Sum("quantity"))
        .order_by("product__name")
    )

    if request.method == "POST":
        result = request.POST.get("result", "").upper()
        notes = request.POST.get("notes", "").strip()
        checklist = {
            key: request.POST.get(f"check_{key}") == "on"
            for key, label in checklist_items
        }
        for item in complimentary_items:
            checklist[f"complimentary_{item['product_id']}"] = (
                request.POST.get(f"check_complimentary_{item['product_id']}") == "on"
            )

        if result not in ("PASS", "FAIL"):
            messages.error(request, "Choose approve or fail inspection.")
            return redirect("housekeeping_inspect_cleaning", room_id=room.pk)

        if result == "PASS" and not all(checklist.values()):
            messages.error(
                request,
                "Every checklist item must pass before the room can be approved. "
                "Fail the inspection and describe the issues if any item needs attention.",
            )
            return redirect("housekeeping_inspect_cleaning", room_id=room.pk)

        if result == "FAIL" and not notes:
            messages.error(
                request,
                "Enter the defects or corrective actions required before returning this room to the cleaner.",
            )
            return redirect("housekeeping_inspect_cleaning", room_id=room.pk)

        with transaction.atomic():
            CleaningInspection.objects.create(
                assignment=assignment,
                inspected_by=request.user,
                result=result,
                checklist=checklist,
                notes=notes,
            )
            if result == "PASS":
                approve_cleaning_workflow(room=room, user=request.user)
            else:
                assignment.status = "IN_PROGRESS"
                assignment.completed_at = None
                previous_notes = assignment.notes.strip()
                failure_note = f"Inspection failed ({timezone.localtime():%Y-%m-%d %H:%M}): {notes}"
                assignment.notes = f"{previous_notes}\n{failure_note}".strip()
                assignment.save(update_fields=["status", "completed_at", "notes"])
                reset_linen_checks_for_retry(assignment)

        if result == "PASS":
            messages.success(request, f"Room {room.room_number} passed inspection and is ready.")
        else:
            messages.warning(
                request,
                f"Room {room.room_number} failed inspection and has been returned to {assignment.assigned_to}.",
            )
        return redirect("housekeeping_dashboard")

    prior_inspections = assignment.inspections.select_related("inspected_by").all()
    return render(
        request,
        "housekeeping/inspection_checklist.html",
        {
            "room": room,
            "assignment": assignment,
            "checklist_items": checklist_items,
            "complimentary_items": complimentary_items,
            "prior_inspections": prior_inspections,
        },
    )


@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def approve_cleaning(request, room_id):
    # Keep the legacy URL safe: approval must happen through the checklist.
    return redirect("housekeeping_inspect_cleaning", room_id=room_id)

@role_required(
    "HOUSEKEEPING",
)
def cleaning_material_add(request, assignment_id):

    assignment = get_object_or_404(
        CleaningAssignment.objects.select_related(
            "room",
            "room__hotel",
            "assigned_to",
        ),
        pk=assignment_id,
    )

    # ---------------------------------------------------------
    # Security
    # ---------------------------------------------------------

    if assignment.assigned_to_id != request.user.id:
        raise PermissionDenied(
            "You can only record materials for your own "
            "cleaning assignments."
        )

    # ---------------------------------------------------------
    # Assignment status
    # ---------------------------------------------------------

    if assignment.status not in (
        "ASSIGNED",
        "IN_PROGRESS",
    ):
        messages.error(
            request,
            "Materials can only be recorded for an active "
            "cleaning assignment.",
        )

        return redirect(
            "housekeeping_dashboard",
        )

    # ---------------------------------------------------------
    # Housekeeping department
    # ---------------------------------------------------------

    housekeeping_department = (
        assignment.room.hotel.departments
        .filter(
            department_type="HOUSEKEEPING",
            is_active=True,
        )
        .first()
    )

    if not housekeeping_department:
        raise PermissionDenied(
            "No active Housekeeping department exists "
            "for this hotel."
        )

    # ---------------------------------------------------------
    # Authorized Housekeeping products
    # ---------------------------------------------------------

    products = (
        Product.objects
        .filter(
            is_active=True,
            departments=housekeeping_department,
        )
        .filter(
            Q(usage_type__in=("INTERNAL", "CONSUMABLE"))
            | Q(usage_type="RESALE", housekeeping_issue_eligible=True)
        )
        .order_by("name")
        .distinct()
    )

    # ---------------------------------------------------------
    # POST — record material
    # ---------------------------------------------------------

    if request.method == "POST":

        product_id = (
            request.POST.get(
                "product_id",
                "",
            )
            .strip()
        )

        quantity_raw = (
            request.POST.get(
                "quantity",
                "",
            )
            .strip()
        )

        notes = (
            request.POST.get(
                "notes",
                "",
            )
            .strip()
        )

        # -----------------------------------------------------
        # Product selection
        # -----------------------------------------------------

        if not product_id:

            messages.error(
                request,
                "Please select a Housekeeping material.",
            )

            return redirect(
                request.path,
            )

        try:

            product = products.get(
                pk=product_id,
            )

        except (
            Product.DoesNotExist,
            ValueError,
            TypeError,
        ):

            messages.error(
                request,
                "Invalid Housekeeping material selected.",
            )

            return redirect(
                request.path,
            )

        # -----------------------------------------------------
        # Quantity
        # -----------------------------------------------------

        if not quantity_raw:

            messages.error(
                request,
                "Please enter a quantity.",
            )

            return redirect(
                request.path,
            )

        try:

            quantity = Decimal(
                quantity_raw,
            )

        except (
            InvalidOperation,
            TypeError,
            ValueError,
        ):

            messages.error(
                request,
                "Enter a valid quantity.",
            )

            return redirect(
                request.path,
            )

        if quantity <= 0:

            messages.error(
                request,
                "Quantity must be greater than zero.",
            )

            return redirect(
                request.path,
            )

        # -----------------------------------------------------
        # Consume material
        # -----------------------------------------------------

        try:

            usages = consume_assigned_material(
                assignment=assignment,
                product=product,
                quantity=quantity,
                user=request.user,
                purpose="CLEANING",
                notes=notes,
            )

        except (
            ValidationError,
            PermissionDenied,
        ) as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                request.path,
            )

        # -----------------------------------------------------
        # Success
        # -----------------------------------------------------

        messages.success(
            request,
            (
                f"{quantity} {product.portion_unit if product.product_type == 'HOUSEKEEPING' and product.requires_preparation else product.base_unit} of {product.name} "
                "recorded successfully against your issued materials."
            ),
        )

        return redirect(
            request.path,
        )

    # ---------------------------------------------------------
    # GET — display material form/history
    # ---------------------------------------------------------

    usages = (
        assignment.material_usages
        .select_related(
            "product",
            "recorded_by",
        )
        .order_by(
            "-recorded_at",
        )
    )

    return render(
        request,
        "housekeeping/cleaning_materials.html",
        {
            "assignment": assignment,
            "products": products,
            "usages": usages,
        },
    )


@role_required(
    "HOUSEKEEPING",
)
def cleaning_linen_check(request, assignment_id):

    from housekeeping.workflows.linen_check import (
        get_assignment,
        get_or_create_linen_checks,
        save_linen_checks,
    )

    assignment = get_assignment(
        assignment_id,
    )

    # ---------------------------------------------------------
    # SECURITY
    # ---------------------------------------------------------

    if assignment.assigned_to_id != request.user.id:
        raise PermissionDenied(
            "You can only manage the linen checklist "
            "for your own cleaning assignment."
        )

    if not user_can_access_hotel(
        request.user,
        assignment.room.hotel,
    ):
        raise PermissionDenied(
            "You do not have access to this hotel's "
            "housekeeping operations."
        )

    # ---------------------------------------------------------
    # OPEN CHECKLIST
    # ---------------------------------------------------------

    try:

        checks = get_or_create_linen_checks(
            assignment=assignment,
            user=request.user,
        )

    except ValidationError as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "housekeeping_dashboard",
        )

    # ---------------------------------------------------------
    # SAVE CHECKLIST
    # ---------------------------------------------------------

    if request.method == "POST":

        submitted_checks = {}

        for check in checks:

            item_id = str(
                check.linen_item_id,
            )

            submitted_checks[item_id] = {
                "found_quantity": request.POST.get(
                    f"found_{item_id}",
                    "0",
                ),

                "clean_issued_quantity": request.POST.get(
                    f"clean_{item_id}",
                    "0",
                ),

                "dirty_collected_quantity": request.POST.get(
                    f"dirty_{item_id}",
                    "0",
                ),

                "final_quantity": request.POST.get(
                    f"final_{item_id}",
                    "0",
                ),

                "note": request.POST.get(
                    f"note_{item_id}",
                    "",
                ),
            }

        try:

            save_linen_checks(
                assignment=assignment,
                user=request.user,
                checks=submitted_checks,
            )

        except (ValidationError, PermissionDenied) as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                "housekeeping_cleaning_linen",
                assignment_id=assignment.id,
            )

        messages.success(
            request,
            "Linen checklist saved successfully.",
        )

        return redirect(
            "housekeeping_dashboard",
        )

    return render(
        request,
        "housekeeping/cleaning_linen_check.html",
        {
            "assignment": assignment,
            "checks": checks,
        },
    )



# ============================================================
# HOUSEKEEPING STOCK WORKSPACE
# ============================================================

@role_required("HOUSEKEEPING", "ADMIN", "DIRECTOR")
def housekeeping_stock_workspace(request):
    """Single entry point for Housekeeping operational stock tasks."""
    department = request.user.department
    if request.user.role == "HOUSEKEEPING":
        if not department or department.department_type != "HOUSEKEEPING":
            raise PermissionDenied("You are not assigned to a Housekeeping department.")

    accessible_hotels = get_accessible_hotels(request.user)
    if not accessible_hotels.exists():
        raise PermissionDenied

    is_housekeeping_head = (
        request.user.role == "HOUSEKEEPING"
        and is_department_head(request.user)
        and department
        and department.department_type == "HOUSEKEEPING"
    )
    can_manage_stock = (
        request.user.role in ("MANAGER", "ADMIN", "DIRECTOR")
        or is_housekeeping_head
    )
    can_receive_deliveries = (
        request.user.role in ("ADMIN", "DIRECTOR")
        or is_housekeeping_head
    )

    return render(
        request,
        "housekeeping/stock_workspace.html",
        {
            "department": department,
            "can_manage_stock": can_manage_stock,
            "can_receive_deliveries": can_receive_deliveries,
        },
    )

@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
@role_required("HOUSEKEEPING", "MANAGER", "ADMIN", "DIRECTOR")
def housekeeping_stock_item_custody(request, product_id):
    """Show the current staff-by-staff custody ledger for one Housekeeping product."""
    hotels = get_accessible_hotels(request.user)
    product = get_object_or_404(
        Product.objects.select_related("hotel"),
        pk=product_id,
        hotel__in=hotels,
        is_active=True,
    )
    department = Department.objects.filter(
        hotel=product.hotel,
        department_type="HOUSEKEEPING",
        is_active=True,
    ).first()
    if not department or not product.departments.filter(pk=department.pk).exists():
        raise PermissionDenied("This item is not assigned to an accessible Housekeeping department.")
    if request.user.role == "HOUSEKEEPING":
        if request.user.department_id != department.pk or not is_department_head(request.user):
            raise PermissionDenied("Only the Housekeeping Head can view staff custody balances.")
    elif not can_manage_department(request.user, department):
        raise PermissionDenied("You do not have permission to view this department's staff custody.")

    lines = (
        StaffMaterialCustodyLine.objects
        .filter(
            product=product,
            custody__hotel=product.hotel,
            custody__status="ACCEPTED",
        )
        .select_related("custody__staff", "custody__issued_by")
        .prefetch_related("returns", "usages")
        .order_by("custody__staff__first_name", "custody__staff__last_name", "-custody__created_at")
    )
    staff_map = {}
    totals = {
        "issued": Decimal("0.000"),
        "used": Decimal("0.000"),
        "returned": Decimal("0.000"),
        "pending": Decimal("0.000"),
        "remaining": Decimal("0.000"),
    }
    for line in lines:
        used = line.usages.aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
        returned = line.returns.filter(status="CONFIRMED").aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
        pending = line.returns.filter(status="PENDING").aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
        remaining = max(line.quantity - used - returned, Decimal("0.000"))
        if line.issued_units_per_base_unit:
            convert_for_issue = lambda value: value * line.issued_units_per_base_unit
        elif line.issued_unit == product.base_unit:
            convert_for_issue = lambda value: value
        else:
            convert_for_issue = product.to_operational_unit
        row = {
            "line": line,
            "unit": line.issued_unit or _housekeeping_operational_unit(product),
            "issued": (
                line.issued_quantity if line.issued_quantity is not None
                else convert_for_issue(line.quantity)
            ),
            "used": convert_for_issue(used),
            "returned": convert_for_issue(returned),
            "pending": convert_for_issue(pending),
            "remaining": convert_for_issue(remaining),
            "available": convert_for_issue(
                max(remaining - pending, Decimal("0.000"))
            ),
        }
        staff_map.setdefault(line.custody.staff_id, {
            "staff": line.custody.staff,
            "lines": [],
            "issued": Decimal("0.000"),
            "used": Decimal("0.000"),
            "returned": Decimal("0.000"),
            "pending": Decimal("0.000"),
            "remaining": Decimal("0.000"),
        })
        staff_row = staff_map[line.custody.staff_id]
        staff_row["lines"].append(row)
        base_totals = {
            "issued": line.quantity,
            "used": used,
            "returned": returned,
            "pending": pending,
            "remaining": remaining,
        }
        for key in ("issued", "used", "returned", "pending", "remaining"):
            staff_row[key] += row[key]
            totals[key] += base_totals[key]

    totals = {
        key: product.to_operational_unit(value)
        for key, value in totals.items()
    }
    staff_balances = sorted(
        staff_map.values(),
        key=lambda row: (
            (row["staff"].first_name or "").lower(),
            (row["staff"].last_name or "").lower(),
            row["staff"].username.lower(),
        ),
    )
    unit = _housekeeping_operational_unit(product)
    return render(request, "housekeeping/stock_item_custody.html", {
        "product": product,
        "department": department,
        "staff_balances": staff_balances,
        "totals": totals,
        "unit": unit,
    })


@role_required("HOUSEKEEPING", "ADMIN")
def housekeeping_stock(request):

    # ---------------------------------------------------------
    # Accessible hotels
    # ---------------------------------------------------------

    accessible_hotels = get_accessible_hotels(
        request.user,
    )

    if not accessible_hotels.exists():
        raise PermissionDenied

    # ---------------------------------------------------------
    # Housekeeping departments
    #
    # HOUSEKEEPING:
    #     Own department only.
    #
    # MANAGEMENT:
    #     All active Housekeeping departments within
    #     accessible hotels.
    # ---------------------------------------------------------

    if request.user.role == "HOUSEKEEPING":

        department = request.user.department

        if not department:
            raise PermissionDenied(
                "You are not assigned to a department."
            )

        if department.department_type != "HOUSEKEEPING":
            raise PermissionDenied(
                "Your department is not Housekeeping."
            )

        housekeeping_departments = (
            Department.objects
            .filter(
                pk=department.pk,
                department_type="HOUSEKEEPING",
                is_active=True,
            )
            .select_related("hotel")
        )

    else:

        housekeeping_departments = (
            Department.objects
            .filter(
                hotel__in=accessible_hotels,
                department_type="HOUSEKEEPING",
                is_active=True,
            )
            .select_related("hotel")
        )

    # ---------------------------------------------------------
    # Housekeeping products
    # ---------------------------------------------------------

    products = (
        Product.objects
        .filter(
            hotel__in=accessible_hotels,
            departments__in=housekeeping_departments,
            is_active=True,
        )
        .filter(
            Q(usage_type__in=("INTERNAL", "CONSUMABLE"))
            | Q(usage_type="RESALE", housekeeping_issue_eligible=True)
        )
        .order_by(
            "hotel__name",
            "name",
        )
        .distinct()
    )

    # ---------------------------------------------------------
    # Current Housekeeping stock
    # ---------------------------------------------------------

    stock_map = {
        stock.product_id: stock.quantity
        for stock in Stock.objects.filter(
            department__in=housekeeping_departments,
            product__is_active=True,
        )
    }
    prepared_stock_map = {
        stock.product_id: stock.quantity
        for stock in PreparedIngredientStock.objects.filter(
            department__in=housekeeping_departments, product__is_active=True,
        )
    }
    prepared_value_map = {}
    for layer in PreparedIngredientCostLayer.objects.filter(
        department__in=housekeeping_departments, quantity_remaining__gt=0,
        product__is_active=True,
    ).values("product_id", "quantity_remaining", "unit_cost"):
        prepared_value_map[layer["product_id"]] = prepared_value_map.get(layer["product_id"], Decimal("0")) + (layer["quantity_remaining"] * layer["unit_cost"])

    stock_items = []

    for product in products:
        if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
            quantity = prepared_stock_map.get(product.id, Decimal("0"))
            stock_value = prepared_value_map.get(product.id, Decimal("0"))
            unit_cost = (stock_value / quantity) if quantity else Decimal("0")
        else:
            quantity = stock_map.get(product.id, Decimal("0"))
            unit_cost = product.cost_price
            stock_value = quantity * unit_cost
        issued = CleaningMaterialIssue.objects.filter(
            product=product,
            assignment__room__hotel=product.hotel,
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        consumed = CleaningMaterialUsage.objects.filter(
            issue__product=product,
            issue__assignment__room__hotel=product.hotel,
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        returned = CleaningMaterialReturn.objects.filter(
            issue__product=product,
            issue__assignment__room__hotel=product.hotel,
            status="CONFIRMED",
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        assignment_custody = max(issued - consumed - returned, Decimal("0"))
        staff_issued = StaffMaterialCustodyLine.objects.filter(
            product=product,
            custody__hotel=product.hotel,
            custody__status="ACCEPTED",
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        staff_used = CleaningMaterialUsage.objects.filter(
            staff_custody_line__product=product,
            staff_custody_line__custody__hotel=product.hotel,
            staff_custody_line__custody__status="ACCEPTED",
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        staff_returned = StaffMaterialCustodyReturn.objects.filter(
            line__product=product,
            line__custody__hotel=product.hotel,
            line__custody__status="ACCEPTED",
            status="CONFIRMED",
        ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
        staff_custody = max(staff_issued - staff_used - staff_returned, Decimal("0"))
        custody_quantity = assignment_custody + staff_custody
        available_quantity = max(quantity - custody_quantity, Decimal("0"))
        if available_quantity <= 0:
            stock_status = "OUT OF STOCK"
        elif available_quantity <= product.reorder_level:
            stock_status = "LOW STOCK"
        else:
            stock_status = "OK"

        stock_items.append({
            "product": product,
            "quantity": quantity,
            "custody_quantity": custody_quantity,
            "available_quantity": available_quantity,
            "stock_value": stock_value,
            "unit_cost": unit_cost,
            "stock_status": stock_status,
            "unit": _housekeeping_operational_unit(product),
            "quantity_display": product.to_operational_unit(quantity),
            "custody_quantity_display": product.to_operational_unit(custody_quantity),
            "available_quantity_display": product.to_operational_unit(available_quantity),
            "unit_cost_display": (
                unit_cost / product.operational_units_per_base_unit
                if product.operational_unit_name and product.operational_units_per_base_unit
                else unit_cost
            ),
        })

    stock_summary = {
        "total_items": len(stock_items),
        "total_units": sum((item["quantity"] for item in stock_items), Decimal("0")),
        "total_custody_units": sum((item["custody_quantity"] for item in stock_items), Decimal("0")),
        "total_available_units": sum((item["available_quantity"] for item in stock_items), Decimal("0")),
        "low_stock_items": sum(
            1 for item in stock_items
            if item["stock_status"] == "LOW STOCK"
        ),
        "out_of_stock_items": sum(
            1 for item in stock_items
            if item["stock_status"] == "OUT OF STOCK"
        ),
        "total_stock_value": sum(
            (item["stock_value"] for item in stock_items),
            0,
        ),
    }

    return render(
        request,
        "housekeeping/stock.html",
        {
            "housekeeping_departments": housekeeping_departments,
            "stock_items": stock_items,
            "accessible_hotels": accessible_hotels,
            "stock_summary": stock_summary,
            "can_view_staff_custody": (
                request.user.role != "HOUSEKEEPING"
                or is_department_head(request.user)
            ),
        },
    )

@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def housekeeping_stock_movements(request):

    # ---------------------------------------------------------
    # Accessible hotels
    # ---------------------------------------------------------

    accessible_hotels = get_accessible_hotels(
        request.user,
    )

    if not accessible_hotels.exists():
        raise PermissionDenied

    # ---------------------------------------------------------
    # Housekeeping departments
    #
    # HOUSEKEEPING:
    #     Own department only.
    #
    # MANAGEMENT:
    #     All active Housekeeping departments within
    #     accessible hotels.
    # ---------------------------------------------------------

    if request.user.role == "HOUSEKEEPING":

        department = request.user.department

        if not department:
            raise PermissionDenied(
                "You are not assigned to a department."
            )

        if department.department_type != "HOUSEKEEPING":
            raise PermissionDenied(
                "Your department is not Housekeeping."
            )

        housekeeping_departments = (
            Department.objects
            .filter(
                pk=department.pk,
                department_type="HOUSEKEEPING",
                is_active=True,
            )
            .select_related("hotel")
        )

    else:

        housekeeping_departments = (
            Department.objects
            .filter(
                hotel__in=accessible_hotels,
                department_type="HOUSEKEEPING",
                is_active=True,
            )
            .select_related("hotel")
        )

        # ---------------------------------------------------------
    # Stock movements involving Housekeeping
    #
    # IN:
    #     Housekeeping is destination.
    #
    # OUT:
    #     Housekeeping is source.
    #
    # TRANSFER:
    #     Housekeeping is either source or destination.
    # ---------------------------------------------------------

    movements = (
        StockMovement.objects
        .select_related(
            "product",
            "from_department",
            "from_department__hotel",
            "to_department",
            "to_department__hotel",
            "created_by",
        )
        .filter(
            Q(
                from_department__in=housekeeping_departments,
            )
            |
            Q(
                to_department__in=housekeeping_departments,
            )
        )
        .filter(
            product__is_active=True,
        )
    )

    # ---------------------------------------------------------
    # SEARCH
    # ---------------------------------------------------------

    search = request.GET.get(
        "search",
        "",
    ).strip()

    if search:

        search_filter = (
            Q(product__name__icontains=search)
            |
            Q(product__sku__icontains=search)
            |
            Q(reference__icontains=search)
            |
            Q(from_department__name__icontains=search)
            |
            Q(to_department__name__icontains=search)
            |
            Q(created_by__username__icontains=search)
        )

        movements = movements.filter(
            search_filter
        )

    # ---------------------------------------------------------
    # DATE FILTER
    # ---------------------------------------------------------

    date_from = request.GET.get(
        "from",
        "",
    ).strip()

    date_to = request.GET.get(
        "to",
        "",
    ).strip()

    if date_from:
        movements = movements.filter(
            created_at__date__gte=date_from
        )

    if date_to:
        movements = movements.filter(
            created_at__date__lte=date_to
        )

    # ---------------------------------------------------------
    # MOVEMENT TYPE
    # ---------------------------------------------------------

    movement_type = request.GET.get(
        "type",
        "",
    ).strip()

    if movement_type in (
        "IN",
        "OUT",
        "TRANSFER",
    ):
        movements = movements.filter(
            movement_type=movement_type
        )

    # ---------------------------------------------------------
    # SORTING
    # ---------------------------------------------------------

    sort = request.GET.get(
        "sort",
        "-date",
    )

    allowed_sorts = {
        "-date": "-created_at",
        "date": "created_at",

        "product": "product__name",
        "-product": "-product__name",

        "quantity": "quantity",
        "-quantity": "-quantity",

        "type": "movement_type",
        "-type": "-movement_type",
    }

    order_by = allowed_sorts.get(
        sort,
        "-created_at",
    )

    movements = movements.order_by(
        order_by,
        "-id",
    )

    return render(
        request,
        "housekeeping/stock_movements.html",
        {
            "housekeeping_departments": housekeeping_departments,
            "movements": movements,
            "accessible_hotels": accessible_hotels,

            "search": search,
            "date_from": date_from,
            "date_to": date_to,
            "movement_type": movement_type,
            "current_sort": sort,
        },
    )

# ============================================================
# REQUEST CLEAN LINEN FROM LAUNDRY
# ============================================================

@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
@transaction.atomic
def request_laundry_linen(request):

    accessible_hotels = get_accessible_hotels(request.user)
    if not accessible_hotels.exists():
        raise PermissionDenied

    linen_items = (
        LinenItem.objects
        .filter(
            product__hotel__in=accessible_hotels,
            is_active=True,
            product__is_active=True,
        )
        .select_related("product", "product__hotel")
        .order_by("product__name")
    )

    if request.method == "POST":
        item_ids = request.POST.getlist("linen_item")
        quantities = request.POST.getlist("quantity")
        note = request.POST.get("note", "").strip()
        if len(item_ids) != len(quantities):
            messages.error(request, "Each linen item must have a quantity.")
            return redirect(request.path)

        requested = []
        seen_ids = set()
        try:
            for raw_item_id, raw_quantity in zip(item_ids, quantities):
                item_id = (raw_item_id or "").strip()
                quantity_raw = (raw_quantity or "").strip()
                if not item_id and not quantity_raw:
                    continue
                if not item_id:
                    raise ValidationError("Select a linen item for every request row.")
                if not quantity_raw:
                    raise ValidationError("Enter a quantity for every selected linen item.")
                if item_id in seen_ids:
                    raise ValidationError("Each linen type can appear only once. Adjust its quantity in the existing row.")
                seen_ids.add(item_id)
                try:
                    quantity = int(quantity_raw)
                except (TypeError, ValueError):
                    quantity = 0
                if quantity <= 0:
                    raise ValidationError("All linen quantities must be whole numbers greater than zero.")
                linen_item = linen_items.filter(pk=item_id).first()
                if linen_item is None:
                    raise ValidationError("One or more selected linen items are not available to this Housekeeping department.")
                requested.append((linen_item, quantity))

            if not requested:
                raise ValidationError("Add at least one linen item before submitting the request.")

            for linen_item, quantity in requested:
                LinenRequest.objects.create(
                    linen_item=linen_item,
                    quantity=quantity,
                    request_type="LAUNDRY",
                    requested_by=request.user,
                    note=note,
                )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect(request.path)

        summary = ", ".join(
            f"{quantity} × {linen_item.product.name}"
            for linen_item, quantity in requested
        )
        messages.success(
            request,
            f"{len(requested)} linen request item(s) submitted to Laundry: {summary}.",
        )
        return redirect("housekeeping_linen_requests")

    return render(
        request,
        "housekeeping/linen_request_laundry.html",
        {"linen_items": linen_items},
    )

# ============================================================
# MY LINEN REQUESTS
# ============================================================

@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def housekeeping_linen_requests(request):

    requests = (
        LinenRequest.objects
        .filter(
            requested_by=request.user,
            request_type__in=["STORE", "LAUNDRY", "HOUSEKEEPING"],
        )
        .select_related(
            "linen_item",
            "linen_item__product",
        )
        .order_by(
            "-created_at",
            "-id",
        )
    )

    for linen_request in requests:

        linen_request.remaining_quantity = (
            linen_request.quantity
            - linen_request.fulfilled_quantity
        )

    return render(
        request,
        "housekeeping/linen_requests.html",
        {
            "linen_requests": requests,
        },
    )

# ============================================================
# SEND LINEN TO LAUNDRY
# ============================================================

@role_required(
    "HOUSEKEEPING",
    "ADMIN",
)
def send_linen_to_laundry(request):

    hotels = get_accessible_hotels(
        request.user,
    )

    if not hotels.exists():
        raise PermissionDenied

    from linen.models import LinenCustody

    custodies = (
        LinenCustody.objects
        .filter(
            user=request.user,
            linen_item__is_active=True,
            linen_item__product__is_active=True,
            linen_item__product__hotel__in=hotels,
        )
        .select_related(
            "linen_item",
            "linen_item__product",
        )
        .order_by(
            "linen_item__product__name",
        )
    )

    if request.method == "POST":

        reference = request.POST.get(
            "reference",
            "",
        ).strip()

        note = request.POST.get(
            "note",
            "",
        ).strip()

        returned_any = False

        for custody in custodies:

            item_id = custody.linen_item_id

            clean_raw = request.POST.get(
                f"clean_quantity_{item_id}",
                "0",
            ).strip()

            dirty_raw = request.POST.get(
                f"dirty_quantity_{item_id}",
                "0",
            ).strip()

            try:

                clean_quantity = int(
                    clean_raw or 0
                )

                dirty_quantity = int(
                    dirty_raw or 0
                )

            except (TypeError, ValueError):

                messages.error(
                    request,
                    f"{custody.linen_item.product.name}: "
                    "quantities must be whole numbers.",
                )

                return redirect(
                    request.path,
                )

            if clean_quantity < 0:

                messages.error(
                    request,
                    f"{custody.linen_item.product.name}: "
                    "clean quantity cannot be negative.",
                )

                return redirect(
                    request.path,
                )

            if dirty_quantity < 0:

                messages.error(
                    request,
                    f"{custody.linen_item.product.name}: "
                    "dirty quantity cannot be negative.",
                )

                return redirect(
                    request.path,
                )

            if (
                clean_quantity == 0
                and dirty_quantity == 0
            ):
                continue

            try:

                return_linen_to_laundry(
                    linen_item=custody.linen_item,
                    user=request.user,
                    clean_quantity=clean_quantity,
                    dirty_quantity=dirty_quantity,
                    reference=reference,
                    note=note,
                )

            except ValidationError as e:

                messages.error(
                    request,
                    str(e),
                )

                return redirect(
                    request.path,
                )

            returned_any = True

        if not returned_any:

            messages.error(
                request,
                "Enter a quantity of clean or dirty linen to return.",
            )

            return redirect(
                request.path,
            )

        messages.success(
            request,
            "Linen returned to Laundry successfully.",
        )

        return redirect(
            request.path,
        )

    return render(
        request,
        "housekeeping/send_linen_to_laundry.html",
        {
            "custodies": custodies,
        },
    )

# ============================================================
# LINEN MOVEMENT HISTORY
# ============================================================

@role_required(
    "HOUSEKEEPING",
    "STORE",
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
)
def housekeeping_linen_movements(request):
    hotels = get_accessible_hotels(request.user)

    if not hotels.exists():
        raise PermissionDenied

    from django.db.models import Q
    from linen.models import LinenCustody, LinenIssue

    is_regular_staff = (
        request.user.role == "HOUSEKEEPING"
        and not is_department_head(request.user)
    )

    custody_filter = {
        "user": request.user,
        "linen_item__product__hotel__in": hotels,
        "linen_item__is_active": True,
    }
    if not is_regular_staff:
        custody_filter = {
            "user__department__hotel__in": hotels,
            "user__department__department_type": "HOUSEKEEPING",
            "linen_item__product__hotel__in": hotels,
            "linen_item__is_active": True,
        }

    custodies = (
        LinenCustody.objects
        .filter(**custody_filter)
        .select_related("user", "user__department", "user__department__hotel",
                        "linen_item", "linen_item__product")
        .order_by("user__username", "linen_item__product__name")
    )

    movements = (
        LinenTransaction.objects
        .filter(linen_item__product__hotel__in=hotels)
        .select_related(
            "linen_item", "linen_item__product", "performed_by",
            "from_user", "to_user", "from_room", "to_room",
            "cleaning_assignment", "cleaning_assignment__room",
        )
    )

    if is_regular_staff:
        issued_references = LinenIssue.objects.filter(
            issued_to=request.user
        ).values_list("reference", flat=True)
        movements = movements.filter(
            Q(performed_by=request.user)
            | Q(from_user=request.user)
            | Q(to_user=request.user)
            | Q(cleaning_assignment__assigned_to=request.user)
            | Q(reference__in=issued_references)
        )

    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    linen_item_id = request.GET.get("linen_item", "").strip()
    event_type = request.GET.get("event_type", "").strip()
    staff_id = request.GET.get("staff", "").strip()

    parsed_from = parse_date(date_from) if date_from else None
    parsed_to = parse_date(date_to) if date_to else None
    if parsed_from:
        movements = movements.filter(created_at__date__gte=parsed_from)
    if parsed_to:
        movements = movements.filter(created_at__date__lte=parsed_to)

    available_linen_items = (
        LinenItem.objects
        .filter(product__hotel__in=hotels, is_active=True, product__is_active=True)
        .select_related("product")
        .order_by("product__name")
    )
    if linen_item_id and available_linen_items.filter(pk=linen_item_id).exists():
        movements = movements.filter(linen_item_id=linen_item_id)
    else:
        linen_item_id = ""

    event_choices = LinenTransaction.EVENT_CHOICES
    allowed_events = {choice[0] for choice in event_choices}
    if event_type in allowed_events:
        movements = movements.filter(event_type=event_type)
    else:
        event_type = ""

    available_staff = User.objects.filter(
        department__hotel__in=hotels,
        department__department_type="HOUSEKEEPING",
        is_active=True,
    ).order_by("username").distinct()

    if is_regular_staff:
        available_staff = available_staff.filter(pk=request.user.pk)
        staff_id = str(request.user.pk)
        movements = movements.filter(
            Q(performed_by=request.user)
            | Q(from_user=request.user)
            | Q(to_user=request.user)
            | Q(cleaning_assignment__assigned_to=request.user)
            | Q(reference__in=LinenIssue.objects.filter(
                issued_to=request.user
            ).values_list("reference", flat=True))
        )
    elif staff_id:
        if available_staff.filter(pk=staff_id).exists():
            movements = movements.filter(
                Q(performed_by_id=staff_id)
                | Q(from_user_id=staff_id)
                | Q(to_user_id=staff_id)
                | Q(cleaning_assignment__assigned_to_id=staff_id)
                | Q(reference__in=LinenIssue.objects.filter(
                    issued_to_id=staff_id
                ).values_list("reference", flat=True))
            )
        else:
            staff_id = ""

    movements = movements.order_by("-created_at", "-id")

    custody_rows = list(custodies)
    clean_total = sum(item.clean_quantity for item in custody_rows)
    dirty_total = sum(item.dirty_quantity for item in custody_rows)

    return render(
        request,
        "housekeeping/linen_movements.html",
        {
            "movements": movements,
            "custodies": custody_rows,
            "is_regular_staff": is_regular_staff,
            "clean_total": clean_total,
            "dirty_total": dirty_total,
            "custody_total": clean_total + dirty_total,
            "custody_count": len(custody_rows),
            "available_linen_items": available_linen_items,
            "available_staff": available_staff,
            "event_choices": event_choices,
            "date_from": date_from,
            "date_to": date_to,
            "selected_linen_item": linen_item_id,
            "selected_event_type": event_type,
            "selected_staff": staff_id,
        },
    )

# ============================================================
# HOUSEKEEPING HEAD: PENDING LINEN REQUESTS
# ============================================================

@role_required("HOUSEKEEPING", "MANAGER", "ADMIN", "DIRECTOR")
def housekeeping_linen_request_queue(request):
    if request.user.role == "HOUSEKEEPING":
        if not is_department_head(request.user):
            raise PermissionDenied("Only the Housekeeping Head can process linen requests.")
        department = request.user.department
        if not department or department.department_type != "HOUSEKEEPING":
            raise PermissionDenied("You are not assigned to a Housekeeping department.")
        requests = LinenRequest.objects.filter(
            request_type="LAUNDRY",
            requested_by__department=department,
        )
    else:
        hotels = get_accessible_hotels(request.user)
        requests = LinenRequest.objects.filter(
            request_type="LAUNDRY",
            requested_by__department__hotel__in=hotels,
            requested_by__department__department_type="HOUSEKEEPING",
        )

    requests = requests.select_related(
        "linen_item", "linen_item__product", "requested_by",
        "requested_by__department",
    ).order_by("-created_at", "-id")

    for linen_request in requests:
        linen_request.remaining_quantity = (
            linen_request.quantity - linen_request.fulfilled_quantity
        )

    housekeeping_heads = User.objects.none()
    if request.user.role != "HOUSEKEEPING":
        hotels = get_accessible_hotels(request.user)
        housekeeping_heads = User.objects.filter(
            department__hotel__in=hotels,
            department__department_type="HOUSEKEEPING",
            is_department_head=True,
            is_active=True,
        ).order_by("username")

    return render(
        request,
        "housekeeping/linen_request_queue.html",
        {
            "linen_requests": requests,
            "housekeeping_heads": housekeeping_heads,
        },
    )




# ============================================================
# EXCEPTIONAL LINEN CUSTODY REASSIGNMENT
# ============================================================

@role_required("HOUSEKEEPING", "MANAGER", "ADMIN", "DIRECTOR")
def reassign_housekeeping_linen(request):
    from linen.models import LinenCustody

    hotels = get_accessible_hotels(request.user)
    if request.user.role == "HOUSEKEEPING":
        department = request.user.department
        if not is_department_head(request.user) or not department or department.department_type != "HOUSEKEEPING":
            raise PermissionDenied("Only the Housekeeping Head may authorize an emergency custody reassignment.")
        departments = Department.objects.filter(pk=department.pk, is_active=True)
    else:
        departments = Department.objects.filter(
            hotel__in=hotels, department_type="HOUSEKEEPING", is_active=True
        )

    staff = User.objects.filter(
        department__in=departments, role="HOUSEKEEPING", is_active=True
    ).select_related("department", "department__hotel").order_by("username")
    linen_items = LinenItem.objects.filter(
        product__hotel__in=hotels, is_active=True, product__is_active=True
    ).select_related("product", "product__hotel").order_by("product__name")

    if request.method == "POST":
        try:
            linen_item = get_object_or_404(linen_items, pk=request.POST.get("linen_item"))
            from_user = get_object_or_404(staff, pk=request.POST.get("from_user"))
            to_user = get_object_or_404(staff, pk=request.POST.get("to_user"))
            clean_quantity = int(request.POST.get("clean_quantity") or 0)
            dirty_quantity = int(request.POST.get("dirty_quantity") or 0)
            reason = request.POST.get("reason", "").strip()
            if not reason:
                raise ValidationError("A reason is required for an emergency custody reassignment.")
            reassign_linen_custody(
                linen_item=linen_item, from_user=from_user, to_user=to_user,
                clean_quantity=clean_quantity, dirty_quantity=dirty_quantity,
                authorized_by=request.user, reason=reason,
            )
        except (ValidationError, ValueError, TypeError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Linen custody reassigned and audit history recorded.")
            return redirect("housekeeping_linen_movements")

    return render(request, "housekeeping/linen_reassignment.html", {
        "staff": staff, "linen_items": linen_items,
    })
