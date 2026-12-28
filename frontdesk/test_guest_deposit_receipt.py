from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from billing.models import Guest, GuestDeposit, GuestDepositTransaction, Reservation
from inventory.models import Department, Hotel, Organization
from rooms.models import RoomCategory


User = get_user_model()


class GuestDepositReceiptPdfTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Deposit Receipt Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Deposit Receipt Test Hotel",
            location="Port Harcourt, Nigeria",
        )
        cls.department = Department.objects.filter(
            hotel=cls.hotel,
            department_type="FRONTDESK",
        ).first()
        if cls.department is None:
            cls.department = Department.objects.create(
                hotel=cls.hotel,
                name="Deposit Receipt Test Front Desk",
                code="DEP-RECEIPT-FD",
                department_type="FRONTDESK",
            )
        cls.user = User.objects.create_user(
            username="deposit-receipt-frontdesk",
            password="test",
            role="FRONTDESK",
            hotel=cls.hotel,
            department=cls.department,
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel,
            first_name="Receipt",
            last_name="Guest",
        )
        cls.category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="Receipt Test Category",
        )
        cls.reservation = Reservation.objects.create(
            hotel=cls.hotel,
            guest=cls.guest,
            room_category=cls.category,
            number_of_rooms=1,
            check_in_date=date(2027, 9, 10),
            check_out_date=date(2027, 9, 12),
            status="RESERVED",
            created_by=cls.user,
        )
        cls.deposit = GuestDeposit.objects.create(
            hotel=cls.hotel,
            guest=cls.guest,
            balance=Decimal("50000.00"),
        )
        cls.receipt = GuestDepositTransaction.objects.create(
            deposit=cls.deposit,
            transaction_type="RECEIVED",
            payment_method="TRANSFER",
            amount=Decimal("50000.00"),
            reference="BANK-RECEIPT-001",
            note="Reservation advance",
            reservation=cls.reservation,
            created_by=cls.user,
        )

    def test_receipt_pdf_displays_actual_deposit_transaction(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse(
                "frontdesk_guest_deposit_receipt_pdf",
                args=[self.receipt.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn(
            f'guest-deposit-receipt-{self.receipt.pk}.pdf',
            response["Content-Disposition"],
        )
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_receipt_endpoint_does_not_generate_receipts_for_non_receipt_transactions(self):
        applied = GuestDepositTransaction.objects.create(
            deposit=self.deposit,
            transaction_type="APPLIED",
            amount=Decimal("1000.00"),
            folio_id=None,
            reservation=self.reservation,
            created_by=self.user,
        )
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("frontdesk_guest_deposit_receipt_pdf", args=[applied.pk])
        )
        self.assertEqual(response.status_code, 404)
