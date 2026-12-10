from datetime import timedelta

from django.db.models import F, Q
from django.utils import timezone

from rooms.models import Room
from housekeeping.models import CleaningAssignment, CleaningLog
from maintenance.models import MaintenanceTicket, MaintenanceSchedule
from kitchen.models import KitchenTicket, IngredientRestockRequest
from restaurant.models import POSOrder
from billing.models import Reservation
from inventory.models import Department, Stock, LowStockRequest, PurchaseOrder, HotelFeature
from laundry.models import LaundryReceipt, LaundryReceiptDiscrepancy, GuestLaundryOrder
from security.models import VisitorVisit, VehicleVisit, SecurityIncident, SecurityPatrolRun
from salon.models import SalonOrder
from gym.models import GymMembership, GymVisit


def _percentage(value, total):
    """Return a safe, whole-number percentage for dashboard visuals."""
    if not total:
        return 0
    return min(100, round((value / total) * 100))


def get_manager_dashboard(hotels):
    today = timezone.localdate()

    rooms = Room.objects.filter(hotel__in=hotels)
    room_count = rooms.count()

    rooms_available = rooms.filter(status="AVAILABLE").count()
    rooms_occupied = rooms.filter(
        status__in=["OCCUPIED", "OCCUPIED_DIRTY"]
    ).count()
    rooms_dirty = rooms.filter(
        status__in=["VACANT_DIRTY", "OCCUPIED_DIRTY"]
    ).count()
    rooms_out_of_order = rooms.filter(status="OUT_OF_ORDER").count()
    occupied_clean = rooms.filter(status="OCCUPIED").count()
    occupied_dirty = rooms.filter(status="OCCUPIED_DIRTY").count()
    vacant_dirty = rooms.filter(status="VACANT_DIRTY").count()

    arrivals_today = Reservation.objects.filter(
        hotel__in=hotels,
        check_in_date=today,
        status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
    ).count()

    arrivals_scope = Reservation.objects.filter(
        hotel__in=hotels,
        check_in_date=today,
        status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
    )
    departures_scope = Reservation.objects.filter(
        hotel__in=hotels,
        check_out_date=today,
        status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
    )
    arrivals_today = arrivals_scope.count()
    arrivals_completed = arrivals_scope.filter(
        status__in=["CHECKED_IN", "CHECKED_OUT"]
    ).count()
    arrivals_pending = arrivals_scope.filter(status="RESERVED").count()
    departures_today = departures_scope.count()
    departures_completed = departures_scope.filter(status="CHECKED_OUT").count()
    departures_pending = departures_scope.filter(status="CHECKED_IN").count()
    no_shows_today = Reservation.objects.filter(
        hotel__in=hotels,
        check_in_date=today,
        status="NO_SHOW",
    ).count()

    store_departments = Department.objects.filter(
        hotel__in=hotels,
        department_type="STORE",
        is_active=True,
    )
    store_stock_scope = Stock.objects.filter(
        department__in=store_departments,
        product__is_active=True,
    )
    store_low_stock = store_stock_scope.filter(
        quantity__lte=F("reorder_level")
    ).count()
    store_stock_requests = LowStockRequest.objects.filter(
        department__in=store_departments,
        status__in=["PENDING", "APPROVED", "PARTIALLY_FULFILLED"],
    ).count()
    # Match the Manager review page exactly: only purchase-fulfilment
    # requests still awaiting a decision belong in this action-queue count.
    stock_requests_awaiting_review = LowStockRequest.objects.filter(
        department__in=store_departments,
        status="PENDING",
        fulfillment_type="PURCHASE",
    ).count()
    ingredient_requests_awaiting_review = IngredientRestockRequest.objects.filter(
        requested_by__department__hotel__in=hotels,
        status="PENDING",
    ).count()
    store_purchase_orders = PurchaseOrder.objects.filter(
        department__in=store_departments,
        status__in=["SUBMITTED", "APPROVED", "PARTIALLY_RECEIVED"],
    ).count()

    laundry_receipt_scope = LaundryReceipt.objects.filter(
        linen_item__product__hotel__in=hotels,
    )
    laundry_receipts_pending = laundry_receipt_scope.filter(
        status="PENDING"
    ).count()
    laundry_discrepancies_open = LaundryReceiptDiscrepancy.objects.filter(
        receipt__linen_item__product__hotel__in=hotels,
        status="OPEN",
    ).count()
    guest_laundry_scope = GuestLaundryOrder.objects.filter(
        folio__hotel__in=hotels,
    )
    guest_laundry_active = guest_laundry_scope.filter(
        status__in=["NEW", "RECEIVED", "PROCESSING", "READY"]
    ).count()
    guest_laundry_ready = guest_laundry_scope.filter(status="READY").count()
    guest_laundry_processing = guest_laundry_scope.filter(
        status__in=["RECEIVED", "PROCESSING"]
    ).count()

    # Security activity is operationally relevant even when a hotel has
    # no current visitor or vehicle records.
    security_visitors_scope = VisitorVisit.objects.filter(hotel__in=hotels)
    security_vehicles_scope = VehicleVisit.objects.filter(hotel__in=hotels)
    security_visitors_inside = security_visitors_scope.filter(
        exited_at__isnull=True,
    ).count()
    security_visitors_today = security_visitors_scope.filter(
        entered_at__date=today,
    ).count()
    security_vehicles_inside = security_vehicles_scope.filter(
        exited_at__isnull=True,
    ).count()
    security_vehicles_today = security_vehicles_scope.filter(
        entered_at__date=today,
    ).count()
    security_incident_scope = SecurityIncident.objects.filter(hotel__in=hotels)
    security_incidents_open = security_incident_scope.exclude(
        status__in=["RESOLVED", "CLOSED"]
    ).count()
    security_incidents_critical = security_incident_scope.exclude(
        status__in=["RESOLVED", "CLOSED"]
    ).filter(severity__in=["HIGH", "CRITICAL"]).count()
    security_patrols_active = SecurityPatrolRun.objects.filter(
        hotel__in=hotels,
        status="IN_PROGRESS",
    ).count()

    salon_enabled = HotelFeature.objects.filter(
        hotel__in=hotels,
        feature="SALON",
        is_active=True,
    ).exists()
    gym_enabled = HotelFeature.objects.filter(
        hotel__in=hotels,
        feature="GYM",
        is_active=True,
    ).exists()

    salon_scope = SalonOrder.objects.filter(
        department__hotel__in=hotels,
        department__department_type="SALON",
    )
    salon_orders_today = salon_scope.filter(created_at__date=today).exclude(
        status="CANCELLED"
    ).count() if salon_enabled else 0
    salon_orders_open = salon_scope.filter(status="OPEN").count() if salon_enabled else 0
    salon_orders_charged = salon_scope.filter(status="CHARGED").count() if salon_enabled else 0
    salon_orders_paid_today = salon_scope.filter(
        status="PAID",
        updated_at__date=today,
    ).count() if salon_enabled else 0

    gym_membership_scope = GymMembership.objects.filter(hotel__in=hotels)
    gym_members_active = gym_membership_scope.filter(
        status="ACTIVE",
        start_date__lte=today,
        end_date__gte=today,
    ).count() if gym_enabled else 0
    gym_visits_today = GymVisit.objects.filter(
        hotel__in=hotels,
        entered_at__date=today,
    ).count() if gym_enabled else 0
    gym_members_inside = GymVisit.objects.filter(
        hotel__in=hotels,
        exited_at__isnull=True,
    ).count() if gym_enabled else 0

    maintenance_open = MaintenanceTicket.objects.filter(
        Q(room__hotel__in=hotels)
        | Q(location__hotel__in=hotels)
        | Q(asset__hotel__in=hotels),
    ).exclude(status="RESOLVED").distinct().count()

    kitchen_scope = KitchenTicket.objects.filter(
        order__department__hotel__in=hotels,
    )
    kitchen_tickets = kitchen_scope.exclude(
        status__in=["SERVED", "CANCELLED"]
    ).count()
    kitchen_new = kitchen_scope.filter(status="NEW").count()
    kitchen_preparing = kitchen_scope.filter(status="PREPARING").count()
    kitchen_ready = kitchen_scope.filter(status="READY").count()

    housekeeping_scope = CleaningAssignment.objects.filter(
        room__hotel__in=hotels,
    )
    housekeeping_assigned = housekeeping_scope.filter(status="ASSIGNED").count()
    housekeeping_in_progress = housekeeping_scope.filter(status="IN_PROGRESS").count()
    housekeeping_inspection = housekeeping_scope.filter(status="INSPECTION").count()
    housekeeping_completed_today = housekeeping_scope.filter(
        status="DONE",
        completed_at__date=today,
    ).count()
    housekeeping_overdue = housekeeping_scope.filter(
        status__in=["ASSIGNED", "IN_PROGRESS"],
        cleaning_deadline_at__lt=timezone.now(),
    ).count()

    maintenance_scope = MaintenanceTicket.objects.filter(
        Q(room__hotel__in=hotels)
        | Q(location__hotel__in=hotels)
        | Q(asset__hotel__in=hotels),
    ).distinct()
    maintenance_in_progress = maintenance_scope.filter(status="IN_PROGRESS").count()
    maintenance_high_priority = maintenance_scope.exclude(
        status="RESOLVED"
    ).filter(priority="HIGH").count()
    maintenance_due = MaintenanceSchedule.objects.filter(
        asset__hotel__in=hotels,
        is_active=True,
        next_due_date__lte=today,
    ).count()
    maintenance_overdue = MaintenanceSchedule.objects.filter(
        asset__hotel__in=hotels,
        is_active=True,
        next_due_date__lt=today,
    ).count()

    restaurant_scope = POSOrder.objects.filter(
        department__hotel__in=hotels,
        department__department_type="RESTAURANT",
    )
    restaurant_open_orders = restaurant_scope.filter(status="OPEN").count()
    restaurant_orders_today = restaurant_scope.filter(
        created_at__date=today,
    ).exclude(status="CANCELLED").count()
    kitchen_tickets_today = kitchen_scope.filter(
        created_at__date=today,
    ).exclude(status="CANCELLED").count()

    trend_start = today - timedelta(days=6)
    previous_trend_start = trend_start - timedelta(days=7)
    trend_days = [trend_start + timedelta(days=offset) for offset in range(7)]
    previous_trend_totals = {
        "cleaning": CleaningLog.objects.filter(
            room__hotel__in=hotels,
            cleaned_at__date__gte=previous_trend_start,
            cleaned_at__date__lt=trend_start,
        ).count(),
        "arrivals": Reservation.objects.filter(
            hotel__in=hotels,
            check_in_date__gte=previous_trend_start,
            check_in_date__lt=trend_start,
            status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
        ).count(),
        "departures": Reservation.objects.filter(
            hotel__in=hotels,
            check_out_date__gte=previous_trend_start,
            check_out_date__lt=trend_start,
            status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
        ).count(),
        "kitchen": KitchenTicket.objects.filter(
            order__department__hotel__in=hotels,
            created_at__date__gte=previous_trend_start,
            created_at__date__lt=trend_start,
        ).count(),
    }
    housekeeping_trend = []
    arrivals_trend = []
    departures_trend = []
    kitchen_trend = []
    for trend_day in trend_days:
        housekeeping_trend.append(
            CleaningLog.objects.filter(
                room__hotel__in=hotels,
                cleaned_at__date=trend_day,
            ).count()
        )
        arrivals_trend.append(
            Reservation.objects.filter(
                hotel__in=hotels,
                check_in_date=trend_day,
                status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
            ).count()
        )
        departures_trend.append(
            Reservation.objects.filter(
                hotel__in=hotels,
                check_out_date=trend_day,
                status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
            ).count()
        )
        kitchen_trend.append(
            KitchenTicket.objects.filter(
                order__department__hotel__in=hotels,
                created_at__date=trend_day,
            ).count()
        )

    attention_total = maintenance_open + kitchen_tickets
    movement_max = max(arrivals_today, departures_today, 1)
    kitchen_status_max = max(kitchen_tickets, 1)
    trend_max = max(
        [0] + housekeeping_trend + arrivals_trend
        + departures_trend + kitchen_trend
    )
    trend_rows = []
    for index, trend_day in enumerate(trend_days):
        values = {
            "cleaning": housekeeping_trend[index],
            "arrivals": arrivals_trend[index],
            "departures": departures_trend[index],
            "kitchen": kitchen_trend[index],
        }
        trend_rows.append({
            "label": trend_day.strftime("%a"),
            "cleaning": values["cleaning"],
            "arrivals": values["arrivals"],
            "departures": values["departures"],
            "kitchen": values["kitchen"],
            "cleaning_width": _percentage(values["cleaning"], trend_max),
            "arrivals_width": _percentage(values["arrivals"], trend_max),
            "departures_width": _percentage(values["departures"], trend_max),
            "kitchen_width": _percentage(values["kitchen"], trend_max),
        })

    room_status_segments = [
        {
            "label": "Available",
            "count": rooms_available,
            "width": _percentage(rooms_available, room_count),
            "color": "#3f8b67",
        },
        {
            "label": "Occupied",
            "count": occupied_clean,
            "width": _percentage(occupied_clean, room_count),
            "color": "#c99a4e",
        },
        {
            "label": "Occupied · Cleaning",
            "count": occupied_dirty,
            "width": _percentage(occupied_dirty, room_count),
            "color": "#d58a42",
        },
        {
            "label": "Vacant · Cleaning",
            "count": vacant_dirty,
            "width": _percentage(vacant_dirty, room_count),
            "color": "#8b9aab",
        },
        {
            "label": "Out of Order",
            "count": rooms_out_of_order,
            "width": _percentage(rooms_out_of_order, room_count),
            "color": "#b65d55",
        },
    ]

    return {
        "dashboard_today": today,
        "rooms_total": room_count,
        "rooms_available": rooms_available,
        "rooms_occupied": rooms_occupied,
        "rooms_dirty": rooms_dirty,
        "rooms_out_of_order": rooms_out_of_order,
        "arrivals_today": arrivals_today,
        "departures_today": departures_today,
        "arrivals_completed": arrivals_completed,
        "arrivals_pending": arrivals_pending,
        "departures_completed": departures_completed,
        "departures_pending": departures_pending,
        "no_shows_today": no_shows_today,
        "arrivals_progress_width": _percentage(arrivals_completed, arrivals_today),
        "departures_progress_width": _percentage(departures_completed, departures_today),
        "store_low_stock": store_low_stock,
        "store_stock_requests": store_stock_requests,
        "stock_requests_awaiting_review": stock_requests_awaiting_review,
        "ingredient_requests_awaiting_review": ingredient_requests_awaiting_review,
        "store_purchase_orders": store_purchase_orders,
        "laundry_receipts_pending": laundry_receipts_pending,
        "laundry_discrepancies_open": laundry_discrepancies_open,
        "guest_laundry_active": guest_laundry_active,
        "guest_laundry_ready": guest_laundry_ready,
        "guest_laundry_processing": guest_laundry_processing,
        "security_visitors_inside": security_visitors_inside,
        "security_visitors_today": security_visitors_today,
        "security_vehicles_inside": security_vehicles_inside,
        "security_vehicles_today": security_vehicles_today,
        "security_incidents_open": security_incidents_open,
        "security_incidents_critical": security_incidents_critical,
        "security_patrols_active": security_patrols_active,
        "salon_enabled": salon_enabled,
        "salon_orders_today": salon_orders_today,
        "salon_orders_open": salon_orders_open,
        "salon_orders_charged": salon_orders_charged,
        "salon_orders_paid_today": salon_orders_paid_today,
        "gym_enabled": gym_enabled,
        "gym_members_active": gym_members_active,
        "gym_visits_today": gym_visits_today,
        "gym_members_inside": gym_members_inside,
        "maintenance_open": maintenance_open,
        "kitchen_tickets": kitchen_tickets,
        "housekeeping_assigned": housekeeping_assigned,
        "housekeeping_in_progress": housekeeping_in_progress,
        "housekeeping_inspection": housekeeping_inspection,
        "housekeeping_completed_today": housekeeping_completed_today,
        "housekeeping_overdue": housekeeping_overdue,
        "maintenance_in_progress": maintenance_in_progress,
        "maintenance_high_priority": maintenance_high_priority,
        "maintenance_due": maintenance_due,
        "maintenance_overdue": maintenance_overdue,
        "maintenance_overdue_width": _percentage(maintenance_overdue, maintenance_due),
        "kitchen_new": kitchen_new,
        "kitchen_preparing": kitchen_preparing,
        "kitchen_ready": kitchen_ready,
        "kitchen_new_width": _percentage(kitchen_new, kitchen_status_max),
        "kitchen_preparing_width": _percentage(kitchen_preparing, kitchen_status_max),
        "kitchen_ready_width": _percentage(kitchen_ready, kitchen_status_max),
        "restaurant_open_orders": restaurant_open_orders,
        "restaurant_orders_today": restaurant_orders_today,
        "kitchen_tickets_today": kitchen_tickets_today,
        "trend_labels": [day.strftime("%a") for day in trend_days],
        "trend_rows": trend_rows,
        "previous_trend_totals": previous_trend_totals,
        "trend_period_start": trend_start,
        "previous_trend_period_start": previous_trend_start,
        "housekeeping_trend": housekeeping_trend,
        "arrivals_trend": arrivals_trend,
        "departures_trend": departures_trend,
        "kitchen_trend": kitchen_trend,
        "occupancy_percent": _percentage(rooms_occupied, room_count),
        "availability_percent": _percentage(rooms_available, room_count),
        "dirty_percent": _percentage(rooms_dirty, room_count),
        "room_status_segments": room_status_segments,
        "arrivals_bar_width": _percentage(arrivals_today, movement_max),
        "departures_bar_width": _percentage(departures_today, movement_max),
        "maintenance_attention_width": _percentage(maintenance_open, attention_total),
        "kitchen_attention_width": _percentage(kitchen_tickets, attention_total),
    }
