from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.views.decorators.http import require_POST
from decimal import Decimal
from datetime import date

from accounts.decorators import role_required
from core.models import CashHandover
from core.utils import get_user_hotels
from accounts.services.access import get_accessible_hotels
from rooms.models import Room

from core.services.dashboard.manager_dashboard import get_manager_dashboard
from core.services.dashboard.director_dashboard import get_director_dashboard
from core.services.dashboard.accountant_dashboard import get_accountant_dashboard
from core.services.management_reporting import build_management_reporting_context
from core.services.cash.handover import (
    accept_handover_and_transition,
    cancel_handover,
    resolve_cash_variance,
)


@role_required("DIRECTOR", "MANAGER", "ADMIN", "ACCOUNTANT")
def hotel_dashboard(request):

    user = request.user
    hotels = get_user_hotels(user)  # queryset

    if user.role == "DIRECTOR":
        accessible_hotels = hotels.filter(is_active=True).order_by("name")
        selected_hotel = None
        hotel_id = request.GET.get("hotel", "").strip()
        if hotel_id:
            selected_hotel = get_object_or_404(
                accessible_hotels,
                pk=hotel_id,
            )

        today = date.today()
        default_from = today.replace(day=1)
        try:
            date_from = date.fromisoformat(request.GET.get("from", ""))
        except (TypeError, ValueError):
            date_from = default_from
        try:
            date_to = date.fromisoformat(request.GET.get("to", ""))
        except (TypeError, ValueError):
            date_to = today
        if date_from > date_to:
            date_from, date_to = default_from, today

        context = get_director_dashboard(
            accessible_hotels,
            selected_hotel=selected_hotel,
            date_from=date_from,
            date_to=date_to,
        )

    elif user.role == "MANAGER":
        context = get_manager_dashboard(hotels)

    elif user.role == "ACCOUNTANT":
        return redirect("accounting:dashboard")

    else:  # ADMIN
        context = get_manager_dashboard(hotels)

    return render(
        request,
        "dashboard/hotel_dashboard.html",
        context
    )



@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER", "ADMIN")
def management_room_status_report(request):
    """Read-only room inventory and live status drilldown for management."""
    hotels = get_accessible_hotels(request.user)
    selected_status = (request.GET.get("status") or "").strip().upper()
    search = (request.GET.get("q") or "").strip()
    valid_statuses = {choice[0] for choice in Room.STATUS_CHOICES}
    if selected_status not in valid_statuses:
        selected_status = ""

    rooms = Room.objects.filter(hotel__in=hotels).select_related(
        "hotel", "category", "building", "floor"
    )
    if selected_status:
        if selected_status == "OCCUPIED":
            rooms = rooms.filter(status__in=["OCCUPIED", "OCCUPIED_DIRTY"])
        else:
            rooms = rooms.filter(status=selected_status)
    if search:
        rooms = rooms.filter(
            Q(room_number__icontains=search)
            | Q(category__name__icontains=search)
            | Q(hotel__name__icontains=search)
        )

    all_rooms = Room.objects.filter(hotel__in=hotels)
    status_counts = {
        "total": all_rooms.count(),
        "available": all_rooms.filter(status="AVAILABLE").count(),
        "occupied": all_rooms.filter(
            status__in=["OCCUPIED", "OCCUPIED_DIRTY"]
        ).count(),
        "occupied_clean": all_rooms.filter(status="OCCUPIED").count(),
        "occupied_dirty": all_rooms.filter(status="OCCUPIED_DIRTY").count(),
        "out_of_order": all_rooms.filter(status="OUT_OF_ORDER").count(),
        "vacant_dirty": all_rooms.filter(status="VACANT_DIRTY").count(),
    }
    total_rooms = status_counts["total"]
    status_chart = [
        {
            "key": key,
            "label": label,
            "count": status_counts[count_key],
            "width": round(status_counts[count_key] * 100 / total_rooms, 1) if total_rooms else 0,
            "color": color,
            "url": f"?status={key}" if key else "?",
        }
        for key, label, color, count_key in [
            ("AVAILABLE", "Available", "#3f8b67", "available"),
            ("OCCUPIED", "Occupied", "#c99a4e", "occupied_clean"),
            ("OCCUPIED_DIRTY", "Occupied · needs cleaning", "#d58a42", "occupied_dirty"),
            ("VACANT_DIRTY", "Vacant · needs cleaning", "#8b9aab", "vacant_dirty"),
            ("OUT_OF_ORDER", "Out of order", "#b65d55", "out_of_order"),
        ]
    ]
    category_chart = list(
        all_rooms.values("category__name")
        .annotate(room_count=Count("pk"))
        .order_by("-room_count", "category__name")[:6]
    )
    category_max = max((row["room_count"] for row in category_chart), default=0)
    for row in category_chart:
        row["width"] = round(row["room_count"] * 100 / category_max, 1) if category_max else 0

    occupancy_rate = round(status_counts["occupied"] * 100 / total_rooms, 1) if total_rooms else 0
    availability_rate = round(status_counts["available"] * 100 / total_rooms, 1) if total_rooms else 0
    return render(request, "management/room_status_report.html", {
        "rooms": rooms.order_by("hotel__name", "room_number"),
        "status_counts": status_counts,
        "status_chart": status_chart,
        "category_chart": category_chart,
        "occupancy_rate": occupancy_rate,
        "availability_rate": availability_rate,
        "selected_status": selected_status,
        "search": search,
        "status_choices": Room.STATUS_CHOICES,
        "is_management_overview": True,
        "is_director": request.user.role == "DIRECTOR",
        "is_general_manager": request.user.role == "GENERAL_MANAGER",
    })


@role_required("DIRECTOR", "GENERAL_MANAGER")
def management_custom_reports(request):
    """Management-only custom report builder and results page."""
    from core.services.management_report_configuration import (
        build_management_report_configuration,
    )
    from core.services.management_report_execution import (
        execute_management_custom_report,
    )

    reporting_context = build_management_reporting_context(request.user, request.GET)
    configuration = build_management_report_configuration(request.GET)
    report = None
    report_generated = bool(configuration["selected_metric_ids"])

    if report_generated:
        report = execute_management_custom_report(
            hotels=reporting_context["scoped_hotels"],
            date_from=reporting_context["date_from"],
            date_to=reporting_context["date_to"],
            metric_ids=request.GET.getlist("metric"),
            breakdowns=request.GET.getlist("breakdown"),
        )

    export_format = request.GET.get("export")
    if export_format in ("csv", "pdf", "xlsx") and report and report.get("has_metrics"):
        from core.services.management_report_exports import (
            management_report_csv_response,
            management_report_pdf_response,
            management_report_xlsx_response,
        )
        hotel_name = (
            reporting_context["selected_hotel"].name
            if reporting_context["selected_hotel"]
            else "All accessible hotels"
        )
        export_kwargs = {
            "date_from": reporting_context["date_from"],
            "date_to": reporting_context["date_to"],
            "hotel_name": hotel_name,
        }
        if export_format == "csv":
            return management_report_csv_response(report, **export_kwargs)
        if export_format == "xlsx":
            return management_report_xlsx_response(report, **export_kwargs)
        return management_report_pdf_response(report, **export_kwargs)

    return render(
        request,
        "management/custom_reports.html",
        {
            **reporting_context,
            **configuration,
            "report": report,
            "report_generated": report_generated,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )


@role_required("DIRECTOR", "GENERAL_MANAGER")
def management_overview(request):
    """
    Management landing page for Directors and General Managers.
    All hotel data is resolved through the shared reporting access scope.
    """
    reporting_context = build_management_reporting_context(
        request.user,
        request.GET,
    )
    dashboard_context = get_director_dashboard(
        reporting_context["hotels"],
        selected_hotel=reporting_context["selected_hotel"],
        date_from=reporting_context["date_from"],
        date_to=reporting_context["date_to"],
    )
    context = {
        **reporting_context,
        **dashboard_context,
        "is_management_overview": True,
        "is_director": True,
        "is_general_manager": request.user.role == "GENERAL_MANAGER",
    }
    return render(request, "management/overview.html", context)

@role_required("DIRECTOR", "GENERAL_MANAGER")
def management_hotel_performance(request):
    """Compare hotel-level posted financial performance within the user's scope."""
    reporting_context = build_management_reporting_context(
        request.user,
        request.GET,
    )
    dashboard_context = get_director_dashboard(
        reporting_context["hotels"],
        selected_hotel=reporting_context["selected_hotel"],
        date_from=reporting_context["date_from"],
        date_to=reporting_context["date_to"],
    )
    ranked_rows = sorted(
        dashboard_context["hotel_rows"],
        key=lambda row: (row["operating_result"], row["revenue"]),
        reverse=True,
    )
    for rank, row in enumerate(ranked_rows, start=1):
        row["performance_rank"] = rank

    return render(
        request,
        "management/hotel_performance.html",
        {
            **reporting_context,
            **dashboard_context,
            "hotel_rows": ranked_rows,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )



@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def management_guest_company_billing(request):
    """Read-only guest and company receivables, deposits and reconciliation."""
    from core.services.guest_company_billing import build_guest_company_billing

    reporting_context = build_management_reporting_context(request.user, request.GET)
    analytics = build_guest_company_billing(
        hotels=reporting_context["scoped_hotels"],
        collection_from=reporting_context["date_from"],
        collection_to=reporting_context["date_to"],
    )
    return render(
        request,
        "management/guest_company_billing.html",
        {
            **reporting_context,
            **analytics,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )




@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER", "ADMIN")
def management_company_group_control(request):
    """Management overview of existing company and group reservation records."""
    from decimal import Decimal
    from billing.models import Company, CompanyDeposit, CompanyInvoice, GroupReservation, GroupReservationRoom

    reporting_context = build_management_reporting_context(request.user, request.GET)
    hotels = reporting_context["scoped_hotels"]
    companies = list(Company.objects.filter(hotel__in=hotels).select_related("hotel").order_by("name"))
    rows = []
    totals = {"companies": len(companies), "groups": 0, "rooms": 0,
              "deposit_balance": Decimal("0.00"), "invoice_total": Decimal("0.00"),
              "invoice_paid": Decimal("0.00"), "invoice_due": Decimal("0.00")}
    for company in companies:
        groups = GroupReservation.objects.filter(company=company, hotel=company.hotel)
        invoices = CompanyInvoice.objects.filter(company=company, hotel=company.hotel)
        deposit = CompanyDeposit.objects.filter(company=company, hotel=company.hotel).first()
        issued = list(invoices.filter(status="ISSUED"))
        deposit_balance = deposit.balance if deposit else Decimal("0.00")
        invoice_total = sum((item.total_amount for item in issued), Decimal("0.00"))
        invoice_paid = sum((item.amount_paid for item in issued), Decimal("0.00"))
        invoice_due = sum((item.balance_due for item in issued), Decimal("0.00"))
        group_count = groups.count()
        room_count = GroupReservationRoom.objects.filter(group_reservation__in=groups).count()
        totals["groups"] += group_count
        totals["rooms"] += room_count
        totals["deposit_balance"] += deposit_balance
        totals["invoice_total"] += invoice_total
        totals["invoice_paid"] += invoice_paid
        totals["invoice_due"] += invoice_due
        rows.append({"company": company, "group_count": group_count, "room_count": room_count,
                     "deposit_balance": deposit_balance, "invoice_total": invoice_total,
                     "invoice_paid": invoice_paid, "invoice_due": invoice_due,
                     "draft_invoice_count": invoices.filter(status="DRAFT").count()})

    recent_groups = GroupReservation.objects.filter(hotel__in=hotels).select_related(
        "hotel", "company"
    ).order_by("-created_at")[:30]
    outstanding_invoices = CompanyInvoice.objects.filter(
        hotel__in=hotels, status="ISSUED"
    ).select_related("hotel", "company").order_by("due_date", "-issue_date")[:30]
    return render(request, "management/company_group_control.html", {
        **reporting_context, "company_rows": rows, "totals": totals,
        "recent_groups": recent_groups, "outstanding_invoices": outstanding_invoices,
        "is_management_overview": True, "is_director": request.user.role == "DIRECTOR",
        "is_general_manager": request.user.role == "GENERAL_MANAGER",
    })


@role_required("DIRECTOR", "GENERAL_MANAGER")
def management_company_detail(request, company_id):
    """Read-only company 360 view, restricted to the user's accessible hotels."""
    from django.db.models import Q
    from billing.models import (
        Charge, Company, CompanyDeposit, CompanyDepositTransaction,
        CompanyInvoice, GroupReservation, GroupReservationRoom,
    )

    reporting_context = build_management_reporting_context(request.user, request.GET)
    hotels = reporting_context["scoped_hotels"]
    company = get_object_or_404(
        Company.objects.select_related("hotel"),
        pk=company_id,
        hotel__in=hotels,
    )
    date_from = reporting_context["date_from"]
    date_to = reporting_context["date_to"]

    groups = GroupReservation.objects.filter(
        company=company,
        created_at__date__range=(date_from, date_to),
    ).prefetch_related("room_allocations__guest", "room_allocations__room")
    allocations = GroupReservationRoom.objects.filter(
        group_reservation__company=company,
        created_at__date__range=(date_from, date_to),
    ).select_related("group_reservation", "guest", "room", "room_category")

    charges = Charge.objects.filter(
        group_room_allocation__group_reservation__company=company,
        billing_party="COMPANY",
        amount__gt=0,
    ).filter(
        Q(room_night_date__range=(date_from, date_to))
        | Q(room_night_date__isnull=True, created_at__date__range=(date_from, date_to))
    ).select_related(
        "folio", "folio__guest", "folio__room",
        "group_room_allocation__group_reservation",
    ).order_by("-room_night_date", "-created_at")

    invoices = CompanyInvoice.objects.filter(
        company=company,
    ).select_related("group_reservation", "hotel").prefetch_related(
        "payments", "deposit_applications"
    ).order_by("-issue_date", "-created_at")

    deposit = CompanyDeposit.objects.filter(company=company).first()
    deposit_transactions = CompanyDepositTransaction.objects.none()
    if deposit:
        deposit_transactions = deposit.transactions.filter(
            created_at__date__range=(date_from, date_to)
        ).select_related("company_invoice", "created_by").order_by("-created_at")

    return render(
        request,
        "management/company_detail.html",
        {
            **reporting_context,
            "company": company,
            "group_bookings": groups,
            "room_allocations": allocations,
            "corporate_charges": charges,
            "company_invoices": invoices,
            "company_deposit": deposit,
            "deposit_transactions": deposit_transactions,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )


@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def management_corporate_performance(request):
    """Read-only corporate portfolio, revenue and receivables reporting."""
    from core.services.corporate_performance import build_corporate_performance

    reporting_context = build_management_reporting_context(request.user, request.GET)
    analytics = build_corporate_performance(
        hotels=reporting_context["scoped_hotels"],
        date_from=reporting_context["date_from"],
        date_to=reporting_context["date_to"],
    )
    return render(
        request,
        "management/corporate_performance.html",
        {
            **reporting_context,
            **analytics,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )


@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def management_reservations_occupancy(request):
    """Read-only reservations, actual occupancy and forecast reporting."""
    from core.services.reservations_occupancy import build_reservations_occupancy_analytics
    from core.services.room_occupancy import build_room_occupancy_analytics

    reporting_context = build_management_reporting_context(request.user, request.GET)
    hotels = reporting_context["scoped_hotels"]
    reservations = build_reservations_occupancy_analytics(
        hotels=hotels,
        date_from=reporting_context["date_from"],
        date_to=reporting_context["date_to"],
        source=(request.GET.get("source") or "").strip(),
    )
    occupancy = build_room_occupancy_analytics(
        hotels=hotels,
        date_from=reporting_context["date_from"],
        date_to=reporting_context["date_to"],
    )
    selected_source = (request.GET.get("source") or "").strip()
    selected_status = (request.GET.get("status") or "").strip().upper()
    show_register = request.GET.get("register") == "1"
    register_rows = []

    if show_register:
        from billing.models import Reservation, ReservationRoomAllocation, GroupReservationRoom

        hotel_ids = hotels.values_list("pk", flat=True)
        legacy = (
            Reservation.objects.filter(
                hotel_id__in=hotel_ids,
                created_at__date__gte=reporting_context["date_from"],
                created_at__date__lte=reporting_context["date_to"],
            )
            .exclude(room_allocations__isnull=False)
            .exclude(group_allocation__isnull=False)
            .select_related("hotel", "guest", "room")
        )
        for item in legacy:
            source = item.source.strip() or "Not recorded"
            if selected_source and source != selected_source:
                continue
            if selected_status and item.status != selected_status:
                continue
            register_rows.append({
                "guest_name": item.guest.full_name,
                "guest_id": item.guest_id,
                "hotel_id": item.hotel_id,
                "hotel_name": item.hotel.name,
                "room_number": item.room.room_number if item.room_id else "Unassigned",
                "check_in": item.check_in_date,
                "check_out": item.check_out_date,
                "status": item.status,
                "source": source,
                "booking_type": "Individual",
                "reference": f"Reservation #{item.pk}",
                "record_type": "reservation",
                "record_id": item.pk,
                "created_at": item.created_at,
            })

        ordinary = (
            ReservationRoomAllocation.objects.filter(
                reservation__hotel_id__in=hotel_ids,
                created_at__date__gte=reporting_context["date_from"],
                created_at__date__lte=reporting_context["date_to"],
            )
            .select_related("reservation__hotel", "reservation__guest", "reservation__room",
                            "guest", "room")
        )
        for item in ordinary:
            source = item.reservation.source.strip() or "Not recorded"
            if selected_source and source != selected_source:
                continue
            if selected_status and item.status != selected_status:
                continue
            register_rows.append({
                "guest_name": item.guest.full_name,
                "guest_id": item.guest_id,
                "hotel_id": item.reservation.hotel_id,
                "hotel_name": item.reservation.hotel.name,
                "room_number": item.room.room_number if item.room_id else "Unassigned",
                "check_in": item.check_in_date,
                "check_out": item.check_out_date,
                "status": item.status,
                "source": source,
                "booking_type": "Individual",
                "reference": f"Reservation #{item.reservation_id} · Room {item.allocation_number}",
                "record_type": "allocation",
                "record_id": item.pk,
                "created_at": item.created_at,
            })

        groups = (
            GroupReservationRoom.objects.filter(
                group_reservation__hotel_id__in=hotel_ids,
                created_at__date__gte=reporting_context["date_from"],
                created_at__date__lte=reporting_context["date_to"],
            )
            .select_related("group_reservation__hotel", "group_reservation__company",
                            "guest", "room")
        )
        for item in groups:
            source = "Corporate group"
            if selected_source and source != selected_source:
                continue
            if selected_status and item.status != selected_status:
                continue
            register_rows.append({
                "guest_name": item.guest.full_name,
                "guest_id": item.guest_id,
                "hotel_id": item.group_reservation.hotel_id,
                "hotel_name": item.group_reservation.hotel.name,
                "room_number": item.room.room_number if item.room_id else "Unassigned",
                "check_in": item.check_in_date,
                "check_out": item.check_out_date,
                "status": item.status,
                "source": source,
                "booking_type": "Corporate",
                "reference": item.group_reservation.reference,
                "record_type": "group",
                "record_id": item.group_reservation_id,
                "created_at": item.created_at,
            })

        selected_hotel = reporting_context.get("selected_hotel")
        if selected_hotel:
            register_rows = [row for row in register_rows if row["hotel_id"] == selected_hotel.pk]
        register_rows.sort(key=lambda row: (row["created_at"], row["guest_name"]), reverse=True)

    return render(
        request,
        "management/reservations_occupancy.html",
        {
            **reporting_context,
            **reservations,
            **occupancy,
            "selected_source": selected_source,
            "selected_status": selected_status,
            "show_register": show_register,
            "register_rows": register_rows,
            "register_count": len(register_rows),
            "status_choices": [
                ("RESERVED", "Reserved"),
                ("CHECKED_IN", "Checked In"),
                ("CHECKED_OUT", "Checked Out"),
                ("CANCELLED", "Cancelled"),
                ("NO_SHOW", "No Show"),
            ],
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )


@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def management_front_desk_analytics(request):
    """Read-only front desk analytics for management roles."""
    reporting_context = build_management_reporting_context(request.user, request.GET)
    from core.services.front_desk_analytics import build_front_desk_analytics

    analytics = build_front_desk_analytics(
        hotels=reporting_context["scoped_hotels"],
        date_from=reporting_context["date_from"],
        date_to=reporting_context["date_to"],
    )
    return render(
        request,
        "management/front_desk_analytics.html",
        {
            **reporting_context,
            **analytics,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )



@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def management_front_desk_drilldown(request, metric):
    """Read-only, hotel-scoped detail behind Front Desk KPI cards."""
    from datetime import datetime, time, timedelta
    from django.db.models import Exists, OuterRef, Subquery
    from django.utils import timezone
    from billing.models import Folio, Guest

    metric_titles = {
        "check-ins": "Actual Check-ins",
        "checkouts": "Actual Checkouts",
        "in-house": "In-house Guests",
        "repeat-guests": "Repeat Guests",
    }
    if metric not in metric_titles:
        from django.http import Http404
        raise Http404("Unknown Front Desk report.")

    reporting_context = build_management_reporting_context(request.user, request.GET)
    hotels = reporting_context["scoped_hotels"]
    hotel_ids = hotels.values_list("pk", flat=True)
    start_at = timezone.make_aware(
        datetime.combine(reporting_context["date_from"], time.min),
        timezone.get_current_timezone(),
    )
    end_at = timezone.make_aware(
        datetime.combine(reporting_context["date_to"] + timedelta(days=1), time.min),
        timezone.get_current_timezone(),
    )
    room_folios = Folio.objects.filter(
        hotel_id__in=hotel_ids, folio_type="ROOM", guest_id__isnull=False
    )

    if metric == "check-ins":
        records = room_folios.filter(
            check_in_at__gte=start_at, check_in_at__lt=end_at
        ).select_related("guest", "hotel", "room").order_by("-check_in_at")
        record_type = "folios"
        count = records.count()
        description = "Room folios whose actual check-in timestamp falls within the selected reporting period."
    elif metric == "checkouts":
        records = room_folios.filter(
            is_closed=True, check_out_at__gte=start_at, check_out_at__lt=end_at
        ).select_related("guest", "hotel", "room").order_by("-check_out_at")
        record_type = "folios"
        count = records.count()
        description = "Closed room folios whose actual checkout timestamp falls within the selected reporting period."
    else:
        if metric == "in-house":
            matching_folios = room_folios.filter(
                is_closed=False, check_in_at__lte=timezone.now()
            )
            description = "Distinct guests with an open room folio right now. This is a current snapshot, not a historical count for the selected dates."
        else:
            period_checkins = room_folios.filter(
                check_in_at__gte=start_at, check_in_at__lt=end_at
            ).values("guest_id")
            previous_stay = room_folios.filter(
                guest_id=OuterRef("pk"), check_in_at__lt=start_at
            )
            matching_folios = room_folios.filter(
                guest_id__in=Subquery(period_checkins),
            )
            records = Guest.objects.filter(
                pk__in=Subquery(matching_folios.values("guest_id").distinct()),
                hotel_id__in=hotel_ids,
            ).annotate(
                has_previous_stay=Exists(previous_stay),
                latest_period_checkin=Subquery(
                    matching_folios.filter(guest_id=OuterRef("pk"))
                    .order_by("-check_in_at").values("check_in_at")[:1]
                ),
            ).filter(has_previous_stay=True).select_related("hotel").order_by("last_name", "first_name")
            record_type = "guests"
            count = records.count()
            description = "Distinct guests checked in during the selected period who also have an earlier room-folio check-in."
        if metric == "in-house":
            records = Guest.objects.filter(
                pk__in=Subquery(matching_folios.values("guest_id").distinct()),
                hotel_id__in=hotel_ids,
            ).annotate(
                current_room=Subquery(
                    matching_folios.filter(guest_id=OuterRef("pk"))
                    .order_by("-check_in_at").values("room__room_number")[:1]
                ),
                current_checkin=Subquery(
                    matching_folios.filter(guest_id=OuterRef("pk"))
                    .order_by("-check_in_at").values("check_in_at")[:1]
                ),
            ).select_related("hotel").order_by("last_name", "first_name")
            record_type = "guests"
            count = records.count()

    return render(
        request,
        "management/front_desk_drilldown.html",
        {
            **reporting_context,
            "metric": metric,
            "metric_title": metric_titles[metric],
            "records": records,
            "record_type": record_type,
            "record_count": count,
            "description": description,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )


@role_required("DIRECTOR", "GENERAL_MANAGER")
def management_guest_search(request):
    """Read-only guest search restricted to the management user's hotel scope."""
    from django.db.models import Q
    from billing.models import Guest

    reporting_context = build_management_reporting_context(request.user, request.GET)
    query = (request.GET.get("q") or "").strip()
    guests = Guest.objects.filter(
        hotel__in=reporting_context["scoped_hotels"]
    ).select_related("hotel")
    if query:
        guests = guests.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(phone__icontains=query)
            | Q(email__icontains=query)
            | Q(id_number__icontains=query)
        )
    guests = guests.order_by("-created_at", "last_name", "first_name")[:100]
    return render(
        request,
        "management/guest_search.html",
        {
            **reporting_context,
            "query": query,
            "guest_results": guests,
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )


@role_required("DIRECTOR", "GENERAL_MANAGER")
def management_guest_profile(request, guest_id):
    """Guest 360 profile and controlled guest-deposit receipt for management."""
    from decimal import Decimal, InvalidOperation
    from django.contrib import messages
    from django.core.exceptions import ValidationError
    from django.db.models import Sum
    from django.shortcuts import get_object_or_404
    from django.utils import timezone
    from accounting.models import BankAccount
    from billing.models import (
        Guest, Folio, Reservation, GuestDeposit,
    )
    from billing.services.guest_deposit import receive_guest_deposit

    reporting_context = build_management_reporting_context(request.user, request.GET)
    guest = get_object_or_404(
        Guest.objects.select_related("hotel"),
        pk=guest_id,
        hotel__in=reporting_context["scoped_hotels"],
    )
    if request.method == "POST":
        try:
            amount = Decimal((request.POST.get("amount") or "").strip())
            method = (request.POST.get("method") or "").strip().upper()
            reference = (request.POST.get("reference") or "").strip()
            note = (request.POST.get("note") or "").strip()
            bank_account = None
            if method in ("POS", "TRANSFER"):
                bank_account = get_object_or_404(
                    BankAccount,
                    pk=request.POST.get("bank_account"),
                    hotel=guest.hotel,
                    is_active=True,
                )
            receive_guest_deposit(
                guest=guest,
                hotel=guest.hotel,
                amount=amount,
                method=method,
                user=request.user,
                reference=reference,
                note=note,
                bank_account=bank_account,
            )
            messages.success(request, "Guest deposit received and posted successfully.")
            return redirect("management_guest_profile", guest_id=guest.pk)
        except (InvalidOperation, ValueError, ValidationError) as exc:
            messages.error(request, str(exc) or "Please enter a valid deposit.")

    folios = (
        Folio.objects.filter(guest=guest, hotel__in=reporting_context["scoped_hotels"])
        .select_related("hotel", "room")
        .prefetch_related("charges", "payments", "balance_waivers")
        .order_by("-check_in_at")
    )
    reservations = (
        Reservation.objects.filter(guest=guest, hotel__in=reporting_context["scoped_hotels"])
        .select_related("hotel", "room", "room_category")
        .order_by("-check_in_date", "-id")
    )
    deposits = GuestDeposit.objects.filter(
        guest=guest, hotel__in=reporting_context["scoped_hotels"]
    ).prefetch_related("transactions", "reservation_allocations")
    deposit_rows = []
    for deposit in deposits:
        guaranteed = deposit.reservation_allocations.filter(status="GUARANTEED").aggregate(
            total=Sum("allocated_amount")
        )["total"] or Decimal("0.00")
        deposit_rows.append({
            "deposit": deposit,
            "guaranteed": guaranteed,
            "available": max(deposit.balance - guaranteed, Decimal("0.00")),
            "transactions": deposit.transactions.select_related("created_by", "folio").order_by("-created_at")[:50],
        })
    active_folios = folios.filter(folio_type="ROOM", is_closed=False)
    bank_accounts = BankAccount.objects.filter(
        hotel=guest.hotel, is_active=True
    ).select_related("account").order_by("-is_default", "bank_name")
    return render(
        request,
        "management/guest_profile.html",
        {
            **reporting_context,
            "guest": guest,
            "folios": folios[:50],
            "active_folios": active_folios,
            "reservations": reservations[:50],
            "deposit_rows": deposit_rows,
            "bank_accounts": bank_accounts,
            "today": timezone.localdate(),
            "is_management_overview": True,
            "is_director": True,
            "is_general_manager": request.user.role == "GENERAL_MANAGER",
        },
    )

@role_required("RESTAURANT", "MANAGER", "ACCOUNTANT")
def cash_handover_list(request):
    """
    Show pending cash handovers addressed to the logged-in user.
    """

    handovers = (
        CashHandover.objects
        .select_related(
            "from_user",
            "to_user",
            "department",
            "hotel",
            "shift",
            "salon_shift",
        )
        .filter(
            to_user=request.user,
            status="PENDING",
        )
        .order_by("-created_at")
    )

    return render(
        request,
        "core/cash_handover_list.html",
        {
            "handovers": handovers,
        },
    )


@role_required("RESTAURANT", "MANAGER", "ACCOUNTANT")
@transaction.atomic
def cash_handover_accept(request, handover_id):
    """
    Recipient independently counts and accepts a pending cash handover.
    """

    handover = get_object_or_404(
        CashHandover.objects.select_related(
            "from_user",
            "to_user",
            "department",
            "hotel",
            "shift",
            "salon_shift",
        ),
        id=handover_id,
        to_user=request.user,
        status="PENDING",
    )

    if request.method == "POST":

        recipient_count_raw = (
            request.POST.get("recipient_count", "")
            .strip()
        )

        variance_note = (
            request.POST.get("variance_note", "")
            .strip()
        )

        if not recipient_count_raw:
            messages.error(
                request,
                "Please enter your independent cash count.",
            )
            return render(
                request,
                "core/cash_handover_accept.html",
                {
                    "handover": handover,
                },
            )

        try:
            recipient_count = Decimal(recipient_count_raw)
        except Exception:
            messages.error(
                request,
                "Please enter a valid cash amount.",
            )
            return render(
                request,
                "core/cash_handover_accept.html",
                {
                    "handover": handover,
                },
            )

        if recipient_count < 0:
            messages.error(
                request,
                "Cash counted cannot be negative.",
            )
            return render(
                request,
                "core/cash_handover_accept.html",
                {
                    "handover": handover,
                },
            )

        try:
            handover, new_shift = accept_handover_and_transition(
                handover_id=handover.id,
                recipient=request.user,
                recipient_count=recipient_count,
                variance_note=variance_note,
            )

        except Exception as e:
            messages.error(request, str(e))

            handover.refresh_from_db()

            return render(
                request,
                "core/cash_handover_accept.html",
                {
                    "handover": handover,
                },
            )

        if handover.status == "VARIANCE":
            messages.warning(
                request,
                f"Cash variance recorded: ₦{handover.variance:.2f}. "
                "The shift remains open pending review.",
            )

            if handover.custody_type == "PARTIAL":
                return redirect("cash_custody_detail", handover_id=handover.id)
            return redirect(
                "cash_handover_list"
            )

        if handover.salon_shift_id and handover.custody_type == "CUSTODY":
            messages.success(
                request,
                f"Salon cash handover #{handover.id} accepted. Salon Shift #{handover.salon_shift_id} is closed.",
            )
            return redirect("cash_custody_detail", handover_id=handover.id)

        if handover.salon_shift_id and handover.custody_type == "PARTIAL":
            messages.success(
                request,
                f"Salon partial cash handover #{handover.id} accepted. Salon Shift #{handover.salon_shift_id} remains open.",
            )
            return redirect("cash_custody_detail", handover_id=handover.id)

        if handover.custody_type == "SHIFT":
            messages.success(
                request,
                f"Cash handover #{handover.id} accepted. "
                f"Shift #{handover.shift.id} is closed and "
                f"your new Shift #{new_shift.id} is now open.",
            )

            return redirect(
                "restaurant_shift_detail",
                shift_id=new_shift.id,
            )

        if handover.custody_type == "PARTIAL":
            messages.success(
                request,
                f"Partial cash handover #{handover.id} accepted. "
                f"Shift #{handover.shift_id} remains open.",
            )
            if request.user.role == "ACCOUNTANT":
                return redirect("cash_custody_detail", handover_id=handover.id)
            return redirect(
                "restaurant_shift_detail",
                shift_id=handover.shift_id,
            )

        messages.success(
            request,
            f"Cash custody handover #{handover.id} accepted.",
        )

        return redirect(
            "cash_handover_list"
        )

    return render(
        request,
        "core/cash_handover_accept.html",
        {
            "handover": handover,
        },
    )

@role_required("MANAGER", "ACCOUNTANT", "DIRECTOR", "ADMIN")
def cash_custody_dashboard(request):
    """
    Management view of physical cash custody across accessible hotels.
    """

    hotels = get_accessible_hotels(request.user)

    handovers = (
        CashHandover.objects
        .select_related(
            "from_user",
            "to_user",
            "department",
            "hotel",
            "shift",
            "salon_shift",
        )
        .filter(hotel__in=hotels)
        .order_by("-created_at")
    )

    context = {
        "handovers": handovers,
        "pending_count": handovers.filter(status="PENDING").count(),
        "variance_count": handovers.filter(status="VARIANCE").count(),
        "accepted_count": handovers.filter(status="ACCEPTED").count(),
    }

    return render(
        request,
        "core/cash_custody_dashboard.html",
        context,
    )


@role_required("MANAGER", "ACCOUNTANT", "DIRECTOR", "ADMIN")
def cash_custody_detail(request, handover_id):
    """
    Management audit view for a single cash handover.
    """

    hotels = get_accessible_hotels(request.user)

    handover = get_object_or_404(
        CashHandover.objects.select_related(
            "from_user",
            "to_user",
            "department",
            "hotel",
            "shift",
        ),
        id=handover_id,
        hotel__in=hotels,
    )

    outstanding_variance = max(
        abs(handover.sender_variance),
        abs(handover.custody_variance),
    )

    return render(
        request,
        "core/cash_custody_detail.html",
        {
            "handover": handover,
            "outstanding_variance": outstanding_variance,
            "can_accept_handover": (
                handover.status == "PENDING"
                and handover.to_user_id == request.user.pk
            ),
        },
    )


@role_required("RESTAURANT", "SALON")
@require_POST
@transaction.atomic
def cash_handover_cancel(request, handover_id):
    """Allow the original sender to cancel a pending cash handover."""
    handover = get_object_or_404(
        CashHandover.objects.select_for_update(),
        pk=handover_id,
        from_user=request.user,
        status="PENDING",
        custody_type__in=("CUSTODY", "SHIFT"),
    )
    try:
        cancel_handover(handover_id=handover.pk, user=request.user)
    except ValidationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Cash handover #{handover.pk} cancelled. Cash responsibility remains with you.",
        )
    if handover.shift_id:
        return redirect("restaurant_shift_detail", shift_id=handover.shift_id)
    if handover.salon_shift_id:
        return redirect("salon_shift_detail", shift_id=handover.salon_shift_id)
    return redirect("cash_handover_list")


@role_required("MANAGER", "ACCOUNTANT", "DIRECTOR", "ADMIN")
@transaction.atomic
def cash_custody_resolve(request, handover_id):
    """
    Management resolves a cash variance by recording the responsible
    party and confirming that the variance has been paid back.
    """

    hotels = get_accessible_hotels(request.user)

    handover = get_object_or_404(
        CashHandover.objects.select_related(
            "from_user",
            "to_user",
            "department",
            "hotel",
            "shift",
        ),
        id=handover_id,
        hotel__in=hotels,
        status="VARIANCE",
    )

    if request.method != "POST":
        return redirect(
            "cash_custody_detail",
            handover_id=handover.id,
        )

    responsible_user_id = request.POST.get(
        "responsible_user",
        ""
    ).strip()

    resolution_amount_raw = request.POST.get(
        "resolution_amount",
        ""
    ).strip()

    resolution_note = request.POST.get(
        "resolution_note",
        ""
    ).strip()

    if not responsible_user_id:
        messages.error(
            request,
            "Please select the responsible party.",
        )
        return redirect(
            "cash_custody_detail",
            handover_id=handover.id,
        )

    if not resolution_amount_raw:
        messages.error(
            request,
            "Please enter the resolution amount.",
        )
        return redirect(
            "cash_custody_detail",
            handover_id=handover.id,
        )

    try:
        responsible_user_id = int(responsible_user_id)
        resolution_amount = Decimal(resolution_amount_raw)
    except (TypeError, ValueError):
        messages.error(
            request,
            "Please enter valid resolution details.",
        )
        return redirect(
            "cash_custody_detail",
            handover_id=handover.id,
        )

    try:
        handover = resolve_cash_variance(
            handover_id=handover.id,
            resolved_by=request.user,
            responsible_user_id=responsible_user_id,
            resolution_amount=resolution_amount,
            resolution_note=resolution_note,
        )

    except Exception as e:
        messages.error(request, str(e))

        return redirect(
            "cash_custody_detail",
            handover_id=handover.id,
        )

    messages.success(
        request,
        f"Cash variance for handover #{handover.id} "
        f"has been resolved. "
        f"₦{handover.resolution_amount:.2f} recorded as paid back.",
    )

    return redirect(
        "cash_custody_detail",
        handover_id=handover.id,
    )

@role_required("DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def management_reservation_detail(request, record_type, record_id):
    """Read-only reservation detail across legacy, room-allocation and group records."""
    from django.shortcuts import get_object_or_404
    from billing.models import Reservation, ReservationRoomAllocation, GroupReservation

    reporting_context = build_management_reporting_context(request.user, request.GET)
    hotels = reporting_context["scoped_hotels"]

    context = {
        **reporting_context,
        "record_type": record_type,
        "is_management_overview": True,
        "is_director": True,
        "is_general_manager": request.user.role == "GENERAL_MANAGER",
    }

    if record_type == "reservation":
        record = get_object_or_404(
            Reservation.objects.select_related(
                "hotel", "guest", "room", "room_category", "created_by"
            ).prefetch_related("room_allocations__guest", "room_allocations__room"),
            pk=record_id,
            hotel__in=hotels,
        )
        if hasattr(record, "group_allocation"):
            return redirect(
                "management_reservation_detail",
                record_type="group",
                record_id=record.group_allocation.group_reservation_id,
            )
        context.update({
            "record": record,
            "guest": record.guest,
            "hotel": record.hotel,
            "room_allocations": record.room_allocations.all(),
            "page_heading": f"Reservation #{record.pk}",
            "record_kind": "Legacy reservation",
        })
    elif record_type == "allocation":
        record = get_object_or_404(
            ReservationRoomAllocation.objects.select_related(
                "reservation__hotel", "reservation__guest",
                "reservation__room_category", "guest", "room", "folio",
            ),
            pk=record_id,
            reservation__hotel__in=hotels,
        )
        context.update({
            "record": record,
            "guest": record.guest,
            "hotel": record.reservation.hotel,
            "parent_reservation": record.reservation,
            "page_heading": f"Reservation #{record.reservation_id} · Room {record.allocation_number}",
            "record_kind": "Individual room allocation",
        })
    elif record_type == "group":
        record = get_object_or_404(
            GroupReservation.objects.select_related(
                "hotel", "company", "created_by"
            ).prefetch_related(
                "room_allocations__guest",
                "room_allocations__room",
                "room_allocations__room_category",
                "room_rates__room_category",
                "service_policies",
            ),
            pk=record_id,
            hotel__in=hotels,
        )
        context.update({
            "record": record,
            "hotel": record.hotel,
            "group_allocations": record.room_allocations.all(),
            "room_rates": record.room_rates.all(),
            "service_policies": record.service_policies.all(),
            "page_heading": record.reference,
            "record_kind": "Corporate group reservation",
        })
    else:
        from django.http import Http404
        raise Http404("Unknown reservation record type.")

    return render(request, "management/reservation_detail.html", context)
