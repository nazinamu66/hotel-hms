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
    Reservation,
    ReservationDeposit,
    ReservationGuaranteeReview,
    ReservationRoomAllocation,
)
from billing.services.reservation_deposit import cancel_reservation
from inventory.models import Hotel, Organization
from rooms.models import Room, RoomCategory


class LateReservationCancellationReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        organization = Organization.objects.create(name="Guarantee Review Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Guarantee Review Test Hotel",
        )
        cls.user = User.objects.create_user(
            username="guarantee_review_frontdesk",
            password="test-password",
            role="FRONTDESK",
            hotel=cls.hotel,
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel,
            first_name="Guarantee",
            last_name="Guest",
        )
        cls.category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="Guarantee Review Category",
        )
        cls.room = Room.objects.create(
            hotel=cls.hotel,
            room_number="501",
            category=cls.category,
            status="AVAILABLE",
        )

    def make_guaranteed_reservation(self):
        guest_deposit = GuestDeposit.objects.create(
            hotel=self.hotel,
            guest=self.guest,
            balance=Decimal("20000.00"),
        )
        reservation = Reservation.objects.create(
            hotel=self.hotel,
            guest=self.guest,
            room_category=self.category,
            number_of_rooms=1,
            check_in_date=date(2027, 8, 1),
            check_out_date=date(2027, 8, 2),
            status="RESERVED",
        )
        room_allocation = ReservationRoomAllocation.objects.create(
            reservation=reservation,
            allocation_number=1,
            guest=self.guest,
            room=self.room,
            check_in_date=reservation.check_in_date,
            check_out_date=reservation.check_out_date,
            status="RESERVED",
        )
        reservation_deposit = ReservationDeposit.objects.create(
            reservation=reservation,
            guest_deposit=guest_deposit,
            nightly_rate=Decimal("100000.00"),
            number_of_rooms=1,
            number_of_nights=1,
            reservation_value=Decimal("100000.00"),
            required_amount=Decimal("20000.00"),
            allocated_amount=Decimal("20000.00"),
            cancellation_deadline=datetime(2027, 7, 31, 12, 0, tzinfo=ZoneInfo("Africa/Lagos")),
            status="GUARANTEED",
        )
        return reservation, reservation_deposit, guest_deposit

    @patch("billing.services.reservation_deposit.timezone.localtime")
    def test_after_4pm_cancellation_releases_room_but_keeps_guarantee_for_management_review(self, localtime):
        localtime.return_value = datetime(
            2027, 8, 1, 16, 5, tzinfo=ZoneInfo("Africa/Lagos")
        )
        reservation, guarantee, deposit = self.make_guaranteed_reservation()

        result = cancel_reservation(reservation, self.user)

        reservation.refresh_from_db()
        guarantee.refresh_from_db()
        deposit.refresh_from_db()
        review = ReservationGuaranteeReview.objects.get(
            reservation_deposit=guarantee
        )

        self.assertEqual(reservation.status, "CANCELLED")
        self.assertTrue(result["forfeiture_review_required"])
        self.assertEqual(guarantee.status, "GUARANTEED")
        self.assertEqual(guarantee.allocated_amount, Decimal("20000.00"))
        self.assertEqual(deposit.balance, Decimal("20000.00"))
        self.assertEqual(review.status, "PENDING")
        self.assertEqual(
            reservation.room_allocations.get().status,
            "CANCELLED",
        )
        from frontdesk.services import get_available_rooms
        self.assertTrue(
            get_available_rooms(
                self.hotel, self.category,
                reservation.check_in_date, reservation.check_out_date,
            ).filter(pk=self.room.pk).exists()
        )

    @patch("billing.services.reservation_deposit.timezone.localtime")
    def test_before_2pm_releases_guarantee_without_financial_deduction(self, localtime):
        localtime.return_value = datetime(
            2027, 8, 1, 13, 59, tzinfo=ZoneInfo("Africa/Lagos")
        )
        reservation, guarantee, deposit = self.make_guaranteed_reservation()

        result = cancel_reservation(reservation, self.user)

        reservation.refresh_from_db()
        guarantee.refresh_from_db()
        deposit.refresh_from_db()

        self.assertEqual(reservation.status, "CANCELLED")
        self.assertFalse(result["forfeiture_review_required"])
        self.assertEqual(guarantee.status, "RELEASED")
        self.assertEqual(guarantee.allocated_amount, Decimal("0.00"))
        self.assertEqual(
            reservation.room_allocations.get().status,
            "CANCELLED",
        )
        from frontdesk.services import get_available_rooms
        self.assertTrue(
            get_available_rooms(
                self.hotel, self.category,
                reservation.check_in_date, reservation.check_out_date,
            ).filter(pk=self.room.pk).exists()
        )
        self.assertEqual(deposit.balance, Decimal("20000.00"))
        self.assertFalse(
            ReservationGuaranteeReview.objects.filter(
                reservation_deposit=guarantee
            ).exists()
        )



    @patch("billing.services.reservation_deposit.timezone.localtime")
    def test_at_2pm_on_arrival_date_holds_guarantee_for_management_review(self, localtime):
        localtime.return_value = datetime(
            2027, 8, 1, 14, 0, tzinfo=ZoneInfo("Africa/Lagos")
        )
        reservation, guarantee, deposit = self.make_guaranteed_reservation()

        result = cancel_reservation(reservation, self.user)

        reservation.refresh_from_db()
        guarantee.refresh_from_db()
        deposit.refresh_from_db()
        review = ReservationGuaranteeReview.objects.get(
            reservation_deposit=guarantee
        )

        self.assertEqual(reservation.status, "CANCELLED")
        self.assertTrue(result["forfeiture_review_required"])
        self.assertEqual(guarantee.status, "GUARANTEED")
        self.assertEqual(guarantee.allocated_amount, Decimal("20000.00"))
        self.assertEqual(deposit.balance, Decimal("20000.00"))
        self.assertEqual(review.status, "PENDING")
        self.assertEqual(
            reservation.room_allocations.get().status,
            "CANCELLED",
        )
        from frontdesk.services import get_available_rooms
        self.assertTrue(
            get_available_rooms(
                self.hotel, self.category,
                reservation.check_in_date, reservation.check_out_date,
            ).filter(pk=self.room.pk).exists()
        )

    @patch("billing.services.reservation_deposit.record_transaction")
    @patch("billing.services.reservation_deposit.timezone.localtime")
    def test_management_forfeiture_posts_one_credit_and_audits_decision(self, localtime, record):
        from billing.models import GuestDepositTransaction
        from billing.services.reservation_deposit import decide_reservation_guarantee_review

        localtime.return_value = datetime(
            2027, 8, 1, 17, 0, tzinfo=ZoneInfo("Africa/Lagos")
        )
        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        cancel_reservation(reservation, self.user)
        review = ReservationGuaranteeReview.objects.get(
            reservation_deposit=guarantee
        )

        decided = decide_reservation_guarantee_review(
            review=review,
            user=self.user,
            decision="FORFEITED",
            reason="Guest did not arrive and management approved the guarantee forfeiture.",
        )

        deposit.refresh_from_db()
        guarantee.refresh_from_db()
        self.assertEqual(deposit.balance, Decimal("0.00"))
        self.assertEqual(guarantee.status, "FORFEITED")
        self.assertEqual(
            reservation.room_allocations.get().status,
            "CANCELLED",
        )
        from frontdesk.services import get_available_rooms
        self.assertTrue(
            get_available_rooms(
                self.hotel, self.category,
                reservation.check_in_date, reservation.check_out_date,
            ).filter(pk=self.room.pk).exists()
        )
        self.assertEqual(decided.status, "FORFEITED")
        self.assertEqual(decided.forfeited_amount, Decimal("20000.00"))
        self.assertEqual(
            GuestDepositTransaction.objects.filter(
                deposit=deposit,
                transaction_type="FORFEITED",
                reference=f"RESERVATION-{reservation.pk}-FORFEIT",
            ).count(),
            1,
        )
        record.assert_called_once()

    @patch("billing.services.reservation_deposit.timezone.localtime")
    def test_management_cannot_forfeit_before_4pm_cutoff(self, localtime):
        from billing.services.reservation_deposit import decide_reservation_guarantee_review

        localtime.return_value = datetime(
            2027, 8, 1, 15, 59, tzinfo=ZoneInfo("Africa/Lagos")
        )
        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        cancel_reservation(reservation, self.user)
        review = ReservationGuaranteeReview.objects.get(
            reservation_deposit=guarantee
        )

        with self.assertRaises(ValidationError):
            decide_reservation_guarantee_review(
                review=review,
                user=self.user,
                decision="FORFEITED",
                reason="Attempt before the forfeiture cutoff.",
            )

        deposit.refresh_from_db()
        guarantee.refresh_from_db()
        review.refresh_from_db()
        self.assertEqual(deposit.balance, Decimal("20000.00"))
        self.assertEqual(guarantee.status, "GUARANTEED")
        self.assertEqual(review.status, "PENDING")

    @patch("billing.services.reservation_deposit.timezone.localtime")
    def test_management_release_returns_earmark_without_reducing_deposit(self, localtime):
        from billing.services.reservation_deposit import decide_reservation_guarantee_review

        localtime.return_value = datetime(
            2027, 8, 1, 17, 0, tzinfo=ZoneInfo("Africa/Lagos")
        )
        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        cancel_reservation(reservation, self.user)
        review = ReservationGuaranteeReview.objects.get(
            reservation_deposit=guarantee
        )

        decided = decide_reservation_guarantee_review(
            review=review,
            user=self.user,
            decision="RELEASED",
            reason="Management confirmed the guest was entitled to release.",
        )

        deposit.refresh_from_db()
        guarantee.refresh_from_db()
        self.assertEqual(decided.status, "RELEASED")
        self.assertEqual(guarantee.status, "RELEASED")
        self.assertEqual(guarantee.allocated_amount, Decimal("0.00"))
        self.assertEqual(
            reservation.room_allocations.get().status,
            "CANCELLED",
        )
        from frontdesk.services import get_available_rooms
        self.assertTrue(
            get_available_rooms(
                self.hotel, self.category,
                reservation.check_in_date, reservation.check_out_date,
            ).filter(pk=self.room.pk).exists()
        )
        self.assertEqual(deposit.balance, Decimal("20000.00"))


class ReservationGuaranteeForfeitureReversalTests(LateReservationCancellationReviewTests):
    @patch("billing.services.reservation_deposit.record_transaction")
    def test_reversal_credits_guest_deposit_and_preserves_original_forfeiture(self, record):
        from billing.models import GuestDepositTransaction
        from billing.services.reservation_deposit import reverse_reservation_guarantee_forfeiture

        reservation, guarantee, deposit = self.make_guaranteed_reservation()
        guarantee.status = "FORFEITED"
        guarantee.allocated_amount = Decimal("0.00")
        guarantee.save(update_fields=["status", "allocated_amount"])
        original = GuestDepositTransaction.objects.create(
            deposit=deposit,
            transaction_type="FORFEITED",
            amount=Decimal("20000.00"),
            reference=f"RESERVATION-{reservation.pk}-FORFEIT",
            reservation=reservation,
            created_by=self.user,
        )
        deposit.balance = Decimal("0.00")
        deposit.save(update_fields=["balance"])

        reversal = reverse_reservation_guarantee_forfeiture(
            original_transaction=original,
            user=self.user,
            reason="Management verified the guest arrived within the agreed window.",
        )
        deposit.refresh_from_db()
        guarantee.refresh_from_db()
        original.refresh_from_db()
        self.assertEqual(deposit.balance, Decimal("20000.00"))
        self.assertEqual(original.transaction_type, "FORFEITED")
        self.assertEqual(reversal.transaction_type, "FORFEITURE_REVERSAL")
        self.assertEqual(reversal.reverses_id, original.pk)
        self.assertEqual(guarantee.status, "RELEASED")
        record.assert_called_once()

        with self.assertRaises(ValidationError):
            reverse_reservation_guarantee_forfeiture(
                original_transaction=original,
                user=self.user,
                reason="Attempt duplicate reversal.",
            )
        self.assertEqual(GuestDepositTransaction.objects.filter(reverses=original).count(), 1)
