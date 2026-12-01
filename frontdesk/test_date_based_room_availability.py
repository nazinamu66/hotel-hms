from datetime import date, datetime, time
from django.test import TestCase
from django.utils import timezone

from billing.models import Folio, Guest, Reservation
from frontdesk.services import get_available_rooms
from inventory.models import Hotel, Organization
from rooms.models import Room, RoomCategory


class DateBasedRoomAvailabilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Availability Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Availability Test Hotel",
        )
        cls.category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="Availability Standard",
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel,
            first_name="Test",
            last_name="Guest",
        )

    def make_room(self, number, status="AVAILABLE"):
        return Room.objects.create(
            hotel=self.hotel,
            room_number=number,
            category=self.category,
            status=status,
        )

    def make_active_folio(self, room, checkout):
        checkout_at = timezone.make_aware(
            datetime.combine(checkout, time(hour=12))
        )
        return Folio.objects.create(
            folio_type="ROOM",
            hotel=self.hotel,
            room=room,
            guest=self.guest,
            check_in_at=timezone.make_aware(
                datetime.combine(date(2027, 1, 1), time(hour=12))
            ),
            check_out_at=checkout_at,
            is_closed=False,
        )

    def test_occupied_room_is_available_for_future_dates_after_checkout(self):
        room = self.make_room("AV-01", status="OCCUPIED")
        self.make_active_folio(room, date(2027, 1, 10))

        available_on_checkout = get_available_rooms(
            self.hotel, self.category, date(2027, 1, 10), date(2027, 1, 11)
        )
        available_after_checkout = get_available_rooms(
            self.hotel, self.category, date(2027, 1, 11), date(2027, 1, 12)
        )
        overlapping_stay = get_available_rooms(
            self.hotel, self.category, date(2027, 1, 9), date(2027, 1, 10)
        )

        self.assertIn(room.pk, available_on_checkout.values_list("pk", flat=True))
        self.assertIn(room.pk, available_after_checkout.values_list("pk", flat=True))
        self.assertNotIn(room.pk, overlapping_stay.values_list("pk", flat=True))

    def test_checkout_date_is_exclusive_for_same_day_turnover(self):
        room = self.make_room("AV-02", status="OCCUPIED")
        self.make_active_folio(room, date(2027, 2, 3))

        available = get_available_rooms(
            self.hotel, self.category, date(2027, 2, 3), date(2027, 2, 4)
        )

        self.assertIn(room.pk, available.values_list("pk", flat=True))

    def test_out_of_order_room_is_never_offered(self):
        room = self.make_room("AV-03", status="OUT_OF_ORDER")

        available = get_available_rooms(
            self.hotel, self.category, date(2027, 3, 1), date(2027, 3, 2)
        )

        self.assertNotIn(room.pk, available.values_list("pk", flat=True))


    def test_checked_in_reservation_without_deposit_still_blocks_room(self):
        room = self.make_room("AV-05")
        Reservation.objects.create(
            hotel=self.hotel,
            guest=self.guest,
            room_category=self.category,
            room=room,
            number_of_rooms=1,
            check_in_date=date(2027, 5, 1),
            check_out_date=date(2027, 5, 4),
            status="CHECKED_IN",
        )

        available = get_available_rooms(
            self.hotel, self.category, date(2027, 5, 2), date(2027, 5, 3)
        )

        self.assertNotIn(room.pk, available.values_list("pk", flat=True))


    def test_future_availability_does_not_override_immediate_room_readiness(self):
        room = self.make_room("AV-04", status="VACANT_DIRTY")

        future = get_available_rooms(
            self.hotel, self.category, date(2027, 4, 1), date(2027, 4, 2)
        )
        ready_now = get_available_rooms(
            self.hotel, self.category, date(2027, 4, 1), date(2027, 4, 2),
            require_operationally_ready=True,
        )

        self.assertIn(room.pk, future.values_list("pk", flat=True))
        self.assertNotIn(room.pk, ready_now.values_list("pk", flat=True))
