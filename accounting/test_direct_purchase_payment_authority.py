from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from inventory.models import Hotel, Organization, Supplier
from kitchen.models import DirectPurchase
from accounting.models import SupplierPayment


User = get_user_model()


class DirectPurchasePaymentAuthorityTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="Direct Payment Authority Org")
        self.hotel = Hotel.objects.create(
            organization=organization, name="Direct Payment Authority Hotel"
        )
        self.accountant = User.objects.create_user(
            username="direct_payment_accountant", password="test-password",
            role="ACCOUNTANT", hotel=self.hotel,
        )
        self.supplier = Supplier.objects.create(
            hotel=self.hotel, name="Direct Payment Supplier", is_active=True
        )
        self.purchase = DirectPurchase.objects.create(
            ingredient_request=None,
            supplier=self.supplier,
            requested_by=self.accountant,
            status="APPROVED",
            total_cost=Decimal("2500.00"),
        )

    def test_accountant_cannot_pay_kitchen_direct_purchase(self):
        self.client.force_login(self.accountant)
        response = self.client.post(
            reverse("accounting:supplier_payments"),
            {
                "hotel": str(self.hotel.pk),
                "source_type": "DIRECT",
                "source_id": str(self.purchase.pk),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            SupplierPayment.objects.filter(
                source_type="DIRECT", source_id=self.purchase.pk
            ).exists()
        )
