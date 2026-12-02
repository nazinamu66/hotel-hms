from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from billing.models import Guest, ReservationRescheduleAudit
from frontdesk.workflows.reservation import create_reservation
from frontdesk.workflows.reschedule import reschedule_ordinary_reservation
from inventory.models import Department, Hotel, Organization
from rooms.models import Room, RoomCategory


class ReservationReschedulingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        organization = Organization.objects.create(name="Reschedule Test Org")
        cls.hotel = Hotel.objects.create(organization=organization, name="Reschedule Test Hotel")
        cls.department = Department.objects.create(
            hotel=cls.hotel, code="RFD", name="Reschedule Frontdesk",
            department_type="FRONTDESK",
        )
        cls.user = User.objects.create_user(
            username="reschedule_frontdesk", password="test-password",
            role="FRONTDESK", hotel=cls.hotel, department=cls.department,
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel, first_name="Test", last_name="Guest",
        )
        cls.category = RoomCategory.objects.create(hotel=cls.hotel, name="Reschedule Category")

    def setUp(self):
        self.room_one = Room.objects.create(
            hotel=self.hotel, room_number="RS-01", category=self.category, status="AVAILABLE",
        )
        self.room_two = Room.objects.create(
            hotel=self.hotel, room_number="RS-02", category=self.category, status="AVAILABLE",
        )

    def make_reservation(self):
        return create_reservation(
            hotel=self.hotel, user=self.user, guest_id=self.guest.pk,
            category_id=self.category.pk, number_of_rooms=2,
            check_in=date(2027, 8, 1), check_out=date(2027, 8, 4),
        )

    def test_reschedule_updates_master_and_every_reserved_allocation_and_audits_change(self):
        reservation = self.make_reservation()

        updated, audit = reschedule_ordinary_reservation(
            reservation_id=reservation.pk, hotel=self.hotel, user=self.user,
            check_in="2027-08-10", check_out="2027-08-14",
            reason="Guest requested a postponement.",
        )

        updated.refresh_from_db()
        allocations = list(updated.room_allocations.order_by("allocation_number"))
        self.assertEqual(updated.check_in_date, date(2027, 8, 10))
        self.assertEqual(updated.check_out_date, date(2027, 8, 14))
        self.assertEqual(len(allocations), 2)
        self.assertTrue(all(row.check_in_date == date(2027, 8, 10) for row in allocations))
        self.assertTrue(all(row.check_out_date == date(2027, 8, 14) for row in allocations))
        self.assertEqual(audit.old_check_in_date, date(2027, 8, 1))
        self.assertEqual(audit.new_check_out_date, date(2027, 8, 14))
        self.assertEqual(audit.changed_by_id, self.user.pk)
        self.assertEqual(ReservationRescheduleAudit.objects.filter(reservation=updated).count(), 1)

    def test_rejects_reschedule_when_assigned_room_is_unavailable_and_rolls_back(self):
        reservation = self.make_reservation()
        allocation = reservation.room_allocations.get(allocation_number=1)
        allocation.room = self.room_one
        allocation.save(update_fields=["room"])
        self.room_one.status = "OUT_OF_ORDER"
        self.room_one.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            reschedule_ordinary_reservation(
                reservation_id=reservation.pk, hotel=self.hotel, user=self.user,
                check_in="2027-08-10", check_out="2027-08-14",
                reason="Guest postponed.",
            )

        reservation.refresh_from_db()
        allocation.refresh_from_db()
        self.assertEqual(reservation.check_in_date, date(2027, 8, 1))
        self.assertEqual(allocation.check_in_date, date(2027, 8, 1))
        self.assertFalse(ReservationRescheduleAudit.objects.filter(reservation=reservation).exists())

    def test_rejects_when_unassigned_room_capacity_is_insufficient(self):
        reservation = self.make_reservation()
        self.room_two.status = "OUT_OF_ORDER"
        self.room_two.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            reschedule_ordinary_reservation(
                reservation_id=reservation.pk, hotel=self.hotel, user=self.user,
                check_in="2027-08-10", check_out="2027-08-14",
                reason="Guest postponed.",
            )

        reservation.refresh_from_db()
        self.assertEqual(reservation.check_in_date, date(2027, 8, 1))

    def test_rejects_checked_in_allocation_and_missing_reason(self):
        reservation = self.make_reservation()
        allocation = reservation.room_allocations.first()
        allocation.status = "CHECKED_IN"
        allocation.save(update_fields=["status"])

        with self.assertRaises(ValidationError):
            reschedule_ordinary_reservation(
                reservation_id=reservation.pk, hotel=self.hotel, user=self.user,
                check_in="2027-08-10", check_out="2027-08-14",
                reason="Guest postponed.",
            )

        allocation.status = "RESERVED"
        allocation.save(update_fields=["status"])
        with self.assertRaises(ValidationError):
            reschedule_ordinary_reservation(
                reservation_id=reservation.pk, hotel=self.hotel, user=self.user,
                check_in="2027-08-10", check_out="2027-08-14", reason=" ",
            )

    def test_audit_record_cannot_be_edited_or_deleted(self):
        reservation = self.make_reservation()
        _updated, audit = reschedule_ordinary_reservation(
            reservation_id=reservation.pk, hotel=self.hotel, user=self.user,
            check_in="2027-08-10", check_out="2027-08-14",
            reason="Guest postponed.",
        )

        audit.reason = "Changed after the fact"
        with self.assertRaises(ValidationError):
            audit.save()
        with self.assertRaises(ValidationError):
            audit.delete()
