from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from accounting.models import Account
from billing.models import Charge, ChargePaymentAllocation
from gym.models import GymMember, GymMembership, GymMembershipPlan
from gym.services.memberships import create_paid_membership
from inventory.models import Department, Hotel, HotelFeature


class GymMembershipQuantityDateTests(SimpleTestCase):
    def test_six_daily_passes_cover_six_days(self):
        self.assertEqual(
            GymMembership.calculate_end_date(date(2026, 12, 1), GymMembershipPlan.DAILY, 6),
            date(2026, 12, 6),
        )

    def test_two_weekly_passes_cover_fourteen_days(self):
        self.assertEqual(
            GymMembership.calculate_end_date(date(2026, 12, 1), GymMembershipPlan.WEEKLY, 2),
            date(2026, 12, 14),
        )

    def test_multiple_months_use_calendar_month_boundaries(self):
        self.assertEqual(
            GymMembership.calculate_end_date(date(2026, 1, 31), GymMembershipPlan.MONTHLY, 2),
            date(2026, 3, 30),
        )

    def test_quantity_limits_are_enforced(self):
        with self.assertRaises(ValidationError):
            GymMembership.calculate_end_date(date(2026, 12, 1), GymMembershipPlan.DAILY, 32)
        with self.assertRaises(ValidationError):
            GymMembership.calculate_end_date(date(2026, 12, 1), GymMembershipPlan.WEEKLY, 5)


class GymMembershipQuantityCheckoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.hotel = Hotel.objects.create(name="Gym Quantity Test Hotel")
        HotelFeature.objects.get_or_create(
            hotel=cls.hotel, feature="GYM", defaults={"is_active": True}
        )
        cls.department = Department.objects.get(
            hotel=cls.hotel, department_type="GYM"
        )
        cls.user = get_user_model().objects.create_user(
            username="gym-quantity-frontdesk",
            password="test-password",
            role="FRONTDESK",
            department=cls.department,
        )
        cls.member = GymMember.objects.create(
            hotel=cls.hotel,
            first_name="Duration",
            last_name="Member",
            phone="08000000001",
            created_by=cls.user,
        )
        cls.plan = GymMembershipPlan.objects.create(
            hotel=cls.hotel,
            package=GymMembershipPlan.DAILY,
            price=Decimal("2500.00"),
        )

    def test_six_day_checkout_multiplies_price_and_creates_one_paid_membership(self):
        membership = create_paid_membership(
            member_id=self.member.pk,
            plan_id=self.plan.pk,
            hotel=self.hotel,
            user=self.user,
            payment_method="CASH",
            start_date=date(2026, 12, 1),
            duration_quantity=6,
        )

        self.assertEqual(membership.duration_quantity, 6)
        self.assertEqual(membership.plan_name_snapshot, "Daily × 6 days")
        self.assertEqual(membership.end_date, date(2026, 12, 6))
        self.assertEqual(membership.amount_snapshot, Decimal("15000.00"))

        payment = membership.billing_payment
        self.assertEqual(payment.amount, Decimal("15000.00"))
        self.assertEqual(payment.applied_amount, Decimal("15000.00"))
        self.assertEqual(
            Charge.objects.filter(reference=f"GYM-MEM-{membership.pk}").count(), 1
        )
        self.assertEqual(
            ChargePaymentAllocation.objects.filter(payment=payment).count(), 1
        )
        journal = self.hotel.journal_entries.get(
            reference=f"GYM-MEM-{membership.pk}", entry_type="SALE"
        )
        self.assertEqual(journal.lines.count(), 2)
        self.assertTrue(
            Account.objects.filter(
                hotel=self.hotel, system_key="gym_revenue", is_system=True
            ).exists()
        )

    def test_invalid_duration_does_not_create_membership(self):
        with self.assertRaises(ValidationError):
            create_paid_membership(
                member_id=self.member.pk,
                plan_id=self.plan.pk,
                hotel=self.hotel,
                user=self.user,
                payment_method="CASH",
                start_date=date(2026, 12, 1),
                duration_quantity=32,
            )
        self.assertEqual(self.member.memberships.count(), 0)
