from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from billing.models import Folio, FolioRoomHistory, Guest, Reservation, ReservationRoomAllocation
from frontdesk.workflows.change_room import change_guest_room
from inventory.models import Department, Hotel, Organization
from rooms.models import Room, RoomCategory, RoomRate


class ChangeGuestRoomWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        organization = Organization.objects.create(name="Room Change Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Room Change Test Hotel",
        )
        department = Department.objects.create(
            hotel=cls.hotel,
            code="RCH",
            name="Room Change Frontdesk",
            department_type="FRONTDESK",
        )
        cls.user = User.objects.create_user(
            username="room_change_frontdesk",
            password="test-password",
            role="FRONTDESK",
            hotel=cls.hotel,
            department=department,
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel,
            first_name="Room",
            last_name="Change Guest",
        )
        cls.category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="Room Change Standard",
        )
        cls.other_category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="Room Change Deluxe",
        )
        RoomRate.objects.create(
            category=cls.category,
            price_per_night=Decimal("50000.00"),
        )
        RoomRate.objects.create(
            category=cls.other_category,
            price_per_night=Decimal("75000.00"),
        )

    def setUp(self):
        self.old_room = Room.objects.create(
            hotel=self.hotel,
            room_number="RC-01",
            category=self.category,
            status="OCCUPIED",
        )
        self.new_room = Room.objects.create(
            hotel=self.hotel,
            room_number="RC-02",
            category=self.category,
            status="AVAILABLE",
        )
        self.reservation = Reservation.objects.create(
            hotel=self.hotel,
            guest=self.guest,
            room_category=self.category,
            room=self.old_room,
            number_of_rooms=1,
            check_in_date=date(2027, 8, 1),
            check_out_date=date(2027, 8, 3),
            booked_nightly_rate=Decimal("50000.00"),
            status="CHECKED_IN",
            created_by=self.user,
        )
        self.folio = Folio.objects.create(
            folio_type="ROOM",
            hotel=self.hotel,
            room=self.old_room,
            guest=self.guest,
            reservation=self.reservation,
        )
        self.allocation = ReservationRoomAllocation.objects.create(
            reservation=self.reservation,
            allocation_number=1,
            guest=self.guest,
            room=self.old_room,
            folio=self.folio,
            check_in_date=self.reservation.check_in_date,
            check_out_date=self.reservation.check_out_date,
            status="CHECKED_IN",
        )
        self.old_history = FolioRoomHistory.objects.create(
            folio=self.folio,
            room=self.old_room,
            reason="CHECK_IN",
            assigned_by=self.user,
        )

    def test_room_change_updates_actual_room_and_preserves_booking_rate(self):
        old_room, new_room = change_guest_room(
            room=self.old_room,
            new_room_id=self.new_room.pk,
            user=self.user,
        )

        self.folio.refresh_from_db()
        self.reservation.refresh_from_db()
        self.allocation.refresh_from_db()
        self.old_room.refresh_from_db()
        self.new_room.refresh_from_db()
        self.old_history.refresh_from_db()

        self.assertEqual(old_room.pk, self.old_room.pk)
        self.assertEqual(new_room.pk, self.new_room.pk)
        self.assertEqual(self.folio.room_id, self.new_room.pk)
        self.assertEqual(self.reservation.room_id, self.new_room.pk)
        self.assertEqual(self.allocation.room_id, self.new_room.pk)
        self.assertEqual(self.reservation.room_category_id, self.category.pk)
        self.assertEqual(self.reservation.booked_nightly_rate, Decimal("50000.00"))
        self.assertEqual(self.old_room.status, "VACANT_DIRTY")
        self.assertEqual(self.new_room.status, "OCCUPIED")
        self.assertIsNotNone(self.old_history.ended_at)
        self.assertTrue(
            FolioRoomHistory.objects.filter(
                folio=self.folio,
                room=self.new_room,
                reason="ROOM_CHANGE",
                ended_at__isnull=True,
                assigned_by=self.user,
            ).exists()
        )

    def test_room_change_cannot_silently_change_booked_category_or_rate(self):
        other_room = Room.objects.create(
            hotel=self.hotel,
            room_number="RC-03",
            category=self.other_category,
            status="AVAILABLE",
        )

        with self.assertRaisesMessage(
            ValidationError,
            "Room changes must stay within the guest's booked room category.",
        ):
            change_guest_room(
                room=self.old_room,
                new_room_id=other_room.pk,
                user=self.user,
            )

        self.folio.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(self.folio.room_id, self.old_room.pk)
        self.assertEqual(self.reservation.room_category_id, self.category.pk)
        self.assertEqual(self.reservation.booked_nightly_rate, Decimal("50000.00"))
        self.assertFalse(
            FolioRoomHistory.objects.filter(
                folio=self.folio,
                reason="ROOM_CHANGE",
            ).exists()
        )
