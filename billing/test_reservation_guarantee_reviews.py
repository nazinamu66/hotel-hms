from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from billing.models import (
    Guest,
    GuestDeposit,
    GuestDepositTransaction,
    Reservation,
    ReservationDeposit,
    ReservationRoomAllocation,
)
from billing.services.reservation_deposit import (
    cancel_reservation,
    reverse_reservation_guarantee_forfeiture,
)
from inventory.models import Hotel, Organization
from rooms.models import Room, RoomCategory


class ReservationCancellationForfeiturePolicyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        organization = Organization.objects.create(name="Guarantee Policy Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Guarantee Policy Test Hotel",
        )
        cls.user = User.objects.create_user(
            username="guarantee_policy_frontdesk",
            password="test-password",
            role="FRONTDESK",
            hotel=cls.hotel,
        )
        cls.manager = User.objects.create_user(
            username="guarantee_policy_manager",
            password="test-password",
            role="MANAGER",
            hotel=cls.hotel,
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel,
            first_name="Guarantee",
            last_name="Guest",
        )
        cls.category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="Guarantee Policy Category",
        )
        cls.room = Room.objects.create(
            hotel=cls.hotel,
            room_number="501",
            category=cls.category,
            status="AVAILABLE",
        )

    def make_guaranteed_reservation(self, paid_amount=Decimal("100000.00")):
        guest = Guest.objects.create(
            hotel=self.hotel,
            first_name=f"Guarantee Guest {Reservation.objects.count() + 1}",
            last_name="Policy Test",
        )
        guest_deposit = GuestDeposit.objects.create(
            hotel=self.hotel,
            guest=guest,
            balance=paid_amount,
        )
        reservation = Reservation.objects.create(
            hotel=self.hotel,
            guest=guest,
            room_category=self.category,
            number_of_rooms=1,
            check_in_date=date(2027, 8, 1),
            check_out_date=date(2027, 8, 2),
            status="RESERVED",
        )
        ReservationRoomAllocation.objects.create(
            reservation=reservation,
            allocation_number=1,
            guest=guest,
            room=self.room,
            check_in_date=reservation.check_in_date,
            check_out_date=reservation.check_out_date,
            status="RESERVED",
        )
        guaranteed = paid_amount >= Decimal("100000.00")
        reservation_deposit = ReservationDeposit.objects.create(
            reservation=reservation,
            guest_deposit=guest_deposit,
            nightly_rate=Decimal("100000.00"),
            number_of_rooms=1,
            number_of_nights=1,
            reservation_value=Decimal("100000.00"),
            required_amount=Decimal("100000.00"),
            allocated_amount=(
                Decimal("100000.00") if guaranteed else Decimal("0.00")
            ),
            cancellation_deadline=datetime(
                2027, 7, 31, 12, 0, tzinfo=ZoneInfo("Africa/Lagos")
            ),
            status="GUARANTEED" if guaranteed else "PENDING",
        )
        return reservation, reservation_deposit, guest_deposit

    def cancel_at(self, hour, minute=0, day=1):
        return patch(
            "billing.services.reservation_deposit.timezone.localtime",
            return_value=datetime(
                2027, 8, day, hour, minute, tzinfo=ZoneInfo("Africa/Lagos")
            ),
        )

    def assert_forfeiture(self, hour, minute, expected_amount, day=1):
        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        with self.cancel_at(hour, minute, day=day), patch(
            "billing.services.reservation_deposit.record_transaction"
        ) as record:
            result = cancel_reservation(reservation, self.user)

        reservation.refresh_from_db()
        guarantee.refresh_from_db()
        deposit.refresh_from_db()
        self.assertEqual(reservation.status, "CANCELLED")
        self.assertEqual(guarantee.status, "FORFEITED")
        self.assertEqual(guarantee.allocated_amount, Decimal("0.00"))
        self.assertEqual(deposit.balance, Decimal("100000.00") - expected_amount)
        self.assertEqual(result["forfeited_amount"], expected_amount)
        self.assertFalse(result["forfeiture_review_required"])
        self.assertEqual(
            reservation.room_allocations.get().status,
            "CANCELLED",
        )
        transaction = GuestDepositTransaction.objects.get(
            reservation=reservation,
            transaction_type="FORFEITED",
        )
        self.assertEqual(transaction.amount, expected_amount)
        record.assert_called_once()

    def test_before_2pm_releases_full_guarantee_without_deduction(self):
        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        with self.cancel_at(13, 59):
            result = cancel_reservation(reservation, self.user)

        guarantee.refresh_from_db()
        deposit.refresh_from_db()
        self.assertEqual(guarantee.status, "RELEASED")
        self.assertEqual(guarantee.allocated_amount, Decimal("0.00"))
        self.assertEqual(deposit.balance, Decimal("100000.00"))
        self.assertEqual(result["forfeited_amount"], Decimal("0.00"))
        self.assertFalse(
            GuestDepositTransaction.objects.filter(
                reservation=reservation,
                transaction_type="FORFEITED",
            ).exists()
        )

    def test_2pm_to_before_4pm_forfeits_20_percent_of_first_night(self):
        self.assert_forfeiture(14, 0, Decimal("20000.00"))
        self.assert_forfeiture(15, 59, Decimal("20000.00"))

    def test_4pm_to_before_8pm_forfeits_30_percent_of_first_night(self):
        self.assert_forfeiture(16, 0, Decimal("30000.00"))
        self.assert_forfeiture(19, 59, Decimal("30000.00"))

    def test_8pm_onward_forfeits_100_percent_of_first_night(self):
        self.assert_forfeiture(20, 0, Decimal("100000.00"))
        self.assert_forfeiture(23, 59, Decimal("100000.00"))

    def test_cancellation_after_arrival_date_forfeits_100_percent(self):
        self.assert_forfeiture(9, 0, Decimal("100000.00"), day=2)
        
    def test_reservation_without_full_first_night_payment_is_not_forfeited(self):
        reservation, guarantee, deposit = self.make_guaranteed_reservation(
            paid_amount=Decimal("20000.00")
        )
        with self.cancel_at(17, 0):
            result = cancel_reservation(reservation, self.user)

        guarantee.refresh_from_db()
        deposit.refresh_from_db()
        self.assertEqual(guarantee.status, "RELEASED")
        self.assertEqual(deposit.balance, Decimal("20000.00"))
        self.assertEqual(result["forfeited_amount"], Decimal("0.00"))
        self.assertFalse(
            GuestDepositTransaction.objects.filter(
                reservation=reservation,
                transaction_type="FORFEITED",
            ).exists()
        )

    @patch("billing.services.reservation_deposit.record_transaction")
    def test_management_can_reverse_automatic_forfeiture_once(self, record):
        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        with self.cancel_at(17, 0):
            cancel_reservation(reservation, self.user)

        original = GuestDepositTransaction.objects.get(
            reservation=reservation,
            transaction_type="FORFEITED",
        )
        record.reset_mock()
        reversal = reverse_reservation_guarantee_forfeiture(
            original_transaction=original,
            user=self.manager,
            reason="Management approved reversal after reviewing the guest's circumstances.",
        )

        deposit.refresh_from_db()
        guarantee.refresh_from_db()
        self.assertEqual(deposit.balance, Decimal("100000.00"))
        self.assertEqual(original.transaction_type, "FORFEITED")
        self.assertEqual(reversal.transaction_type, "FORFEITURE_REVERSAL")
        self.assertEqual(reversal.reverses_id, original.pk)
        self.assertEqual(guarantee.status, "RELEASED")
        record.assert_called_once()

        with self.assertRaises(ValidationError):
            reverse_reservation_guarantee_forfeiture(
                original_transaction=original,
                user=self.manager,
                reason="Attempt duplicate reversal.",
            )
        self.assertEqual(
            GuestDepositTransaction.objects.filter(reverses=original).count(),
            1,
        )
