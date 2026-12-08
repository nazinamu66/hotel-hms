from django.utils import timezone
from django.db.models import Q
from rooms.models import Room
from maintenance.models import MaintenanceTicket
from kitchen.models import KitchenTicket
from billing.models import Reservation


def get_manager_dashboard(hotels):

    today = timezone.localdate()

    rooms = Room.objects.filter(hotel__in=hotels)

    arrivals_today = Reservation.objects.filter(
        hotel__in=hotels,
        check_in_date=today,
        status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"]
    ).count()

    departures_today = Reservation.objects.filter(
        hotel__in=hotels,
        check_out_date=today,
        status__in=["RESERVED", "CHECKED_IN", "CHECKED_OUT"]
    ).count()

    return {

        "rooms_available": rooms.filter(status="AVAILABLE").count(),

        "rooms_occupied": rooms.filter(status__in=["OCCUPIED", "OCCUPIED_DIRTY"]).count(),

        "rooms_dirty": rooms.filter(
            status__in=["VACANT_DIRTY", "OCCUPIED_DIRTY"]
        ).count(),

        "maintenance_open":
            MaintenanceTicket.objects.filter(
                Q(room__hotel__in=hotels)
                | Q(location__hotel__in=hotels)
                | Q(asset__hotel__in=hotels),
            ).exclude(
                status="RESOLVED"
            ).distinct().count(),

        "kitchen_tickets":
            KitchenTicket.objects.filter(
                order__department__hotel__in=hotels,
            ).exclude(
                status__in=["SERVED", "CANCELLED"]
            ).count(),

        "arrivals_today": arrivals_today,

        "departures_today": departures_today,
    }