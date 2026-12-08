from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from rooms.models import Room
from housekeeping.models import CleaningAssignment, CleaningLog
from maintenance.models import MaintenanceTicket, MaintenanceSchedule
from kitchen.models import KitchenTicket
from restaurant.models import POSOrder
from billing.models import Reservation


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

    departures_today = Reservation.objects.filter(
        hotel__in=hotels,
        check_out_date=today,
        status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"],
    ).count()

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

    restaurant_open_orders = POSOrder.objects.filter(
        department__hotel__in=hotels,
        department__department_type="RESTAURANT",
        status="OPEN",
    ).count()

    trend_start = today - timedelta(days=6)
    trend_days = [trend_start + timedelta(days=offset) for offset in range(7)]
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
        "trend_labels": [day.strftime("%a") for day in trend_days],
        "trend_rows": trend_rows,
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
