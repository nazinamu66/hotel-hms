from django.utils import timezone
from django.db.models import Q

from rooms.models import Room
from maintenance.models import MaintenanceTicket
from kitchen.models import KitchenTicket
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

    kitchen_tickets = KitchenTicket.objects.filter(
        order__department__hotel__in=hotels,
    ).exclude(status__in=["SERVED", "CANCELLED"]).count()

    attention_total = maintenance_open + kitchen_tickets
    movement_max = max(arrivals_today, departures_today, 1)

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
        "occupancy_percent": _percentage(rooms_occupied, room_count),
        "availability_percent": _percentage(rooms_available, room_count),
        "dirty_percent": _percentage(rooms_dirty, room_count),
        "room_status_segments": room_status_segments,
        "arrivals_bar_width": _percentage(arrivals_today, movement_max),
        "departures_bar_width": _percentage(departures_today, movement_max),
        "maintenance_attention_width": _percentage(maintenance_open, attention_total),
        "kitchen_attention_width": _percentage(kitchen_tickets, attention_total),
    }
