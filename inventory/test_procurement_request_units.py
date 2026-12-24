from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from inventory.models import (
    Department,
    Hotel,
    LowStockRequest,
    Organization,
    Product,
    PurchaseItem,
)


User = get_user_model()


class ProcurementRequestUnitTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Procurement Unit Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Procurement Unit Test Hotel",
        )
        cls.housekeeping, _ = Department.objects.get_or_create(
            hotel=cls.hotel,
            name="Housekeeping",
            defaults={"code": "PUT-HK", "department_type": "HOUSEKEEPING"},
        )
        cls.store, _ = Department.objects.get_or_create(
            hotel=cls.hotel,
            name="Store",
            defaults={"code": "PUT-ST", "department_type": "STORE"},
        )
        cls.manager = User.objects.create_user(
            username="procurement-unit-manager",
            password="test-password",
            role="MANAGER",
            hotel=cls.hotel,
        )
        cls.housekeeping_user = User.objects.create_user(
            username="procurement-unit-housekeeping",
            password="test-password",
            role="HOUSEKEEPING",
            hotel=cls.hotel,
            department=cls.housekeeping,
            is_department_head=True,
        )
        cls.store_user = User.objects.create_user(
            username="procurement-unit-store",
            password="test-password",
            role="STORE",
            hotel=cls.hotel,
            department=cls.store,
        )
        cls.product = Product.objects.create(
            hotel=cls.hotel,
            name="Procurement Unit Cleaning Supply",
            sku="PROCUREMENT-UNIT-CLEANING-SUPPLY",
            product_type="HOUSEKEEPING",
            usage_type="INTERNAL",
            base_unit="bottle",
            purchase_unit="carton",
            unit_multiplier=24,
            purchase_cost=Decimal("12000.00"),
            cost_price=Decimal("500.00"),
        )
        cls.product.departments.add(cls.housekeeping, cls.store)

    def test_purchase_request_quantity_is_saved_in_purchase_units(self):
        self.client.force_login(self.housekeeping_user)

        response = self.client.post(
            reverse("inventory:maintenance_request_stock"),
            {
                "product_id": self.product.pk,
                "quantity": "2",
                "fulfillment_type": "PURCHASE",
            },
        )

        self.assertEqual(response.status_code, 302)
        request_obj = LowStockRequest.objects.get(
            product=self.product,
            fulfillment_type="PURCHASE",
        )
        self.assertEqual(request_obj.requested_quantity, 2)
        self.assertTrue(request_obj.requested_in_purchase_units)

    def test_store_request_quantity_remains_in_base_units(self):
        self.client.force_login(self.housekeeping_user)

        response = self.client.post(
            reverse("inventory:maintenance_request_stock"),
            {
                "product_id": self.product.pk,
                "quantity": "48",
                "fulfillment_type": "STORE",
            },
        )

        self.assertEqual(response.status_code, 302)
        request_obj = LowStockRequest.objects.get(
            product=self.product,
            fulfillment_type="STORE",
        )
        self.assertEqual(request_obj.requested_quantity, 48)
        self.assertFalse(request_obj.requested_in_purchase_units)


    def test_store_replenishment_request_quantity_is_in_purchase_units(self):
        self.client.force_login(self.store_user)

        response = self.client.post(
            reverse("store_request_low_stock"),
            {
                "product_id": [str(self.product.pk)],
                "quantity": ["2"],
            },
        )

        self.assertEqual(response.status_code, 302)
        request_obj = LowStockRequest.objects.get(
            product=self.product,
            department=self.store,
            fulfillment_type="PURCHASE",
        )
        self.assertEqual(request_obj.requested_quantity, 2)
        self.assertTrue(request_obj.requested_in_purchase_units)

    def test_new_purchase_request_creates_po_with_requested_cartons(self):
        request_obj = LowStockRequest.objects.create(
            product=self.product,
            department=self.housekeeping,
            requested_quantity=2,
            requested_in_purchase_units=True,
            fulfillment_type="PURCHASE",
            requested_by=self.housekeeping_user,
        )
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("inventory:manager_review_request", args=[request_obj.pk]),
            {"action": "approve", "approved_quantity": "2", "manager_note": ""},
        )

        self.assertEqual(response.status_code, 302)
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "APPROVED")
        self.assertIsNotNone(request_obj.purchase_order_id)
        item = PurchaseItem.objects.get(purchase_order=request_obj.purchase_order)
        self.assertEqual(item.purchase_quantity, 2)
        self.assertEqual(item.base_quantity, 48)

    def test_legacy_base_unit_request_converts_exactly_to_whole_cartons(self):
        request_obj = LowStockRequest.objects.create(
            product=self.product,
            department=self.housekeeping,
            requested_quantity=48,
            requested_in_purchase_units=False,
            fulfillment_type="PURCHASE",
            requested_by=self.housekeeping_user,
        )
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("inventory:manager_review_request", args=[request_obj.pk]),
            {"action": "approve", "approved_quantity": "48", "manager_note": ""},
        )

        self.assertEqual(response.status_code, 302)
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "APPROVED")
        self.assertIsNotNone(request_obj.purchase_order_id)
        item = PurchaseItem.objects.get(purchase_order=request_obj.purchase_order)
        self.assertEqual(item.purchase_quantity, 2)
        self.assertEqual(item.base_quantity, 48)

    def test_legacy_request_cannot_create_fractional_carton(self):
        request_obj = LowStockRequest.objects.create(
            product=self.product,
            department=self.housekeeping,
            requested_quantity=47,
            requested_in_purchase_units=False,
            fulfillment_type="PURCHASE",
            requested_by=self.housekeeping_user,
        )
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("inventory:manager_review_request", args=[request_obj.pk]),
            {"action": "approve", "approved_quantity": "47", "manager_note": ""},
        )

        self.assertEqual(response.status_code, 302)
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "PENDING")
        self.assertIsNone(request_obj.purchase_order)


    def test_manager_consolidates_multiple_store_requests_into_one_po(self):
        from inventory.models import PurchaseOrder, Supplier

        supplier = Supplier.objects.create(
            hotel=self.hotel,
            name="Consolidated PO Test Supplier",
        )
        first = LowStockRequest.objects.create(
            product=self.product,
            department=self.store,
            requested_quantity=2,
            requested_in_purchase_units=True,
            fulfillment_type="PURCHASE",
            requested_by=self.store_user,
        )
        second = LowStockRequest.objects.create(
            product=self.product,
            department=self.store,
            requested_quantity=3,
            requested_in_purchase_units=True,
            fulfillment_type="PURCHASE",
            requested_by=self.store_user,
        )
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("inventory:manager_bulk_approve_stock_requests"),
            {
                "request_ids": [str(first.pk), str(second.pk)],
                "supplier": str(supplier.pk),
                "manager_note": "Consolidated weekly replenishment",
            },
        )

        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, "APPROVED")
        self.assertEqual(second.status, "APPROVED")
        self.assertEqual(first.purchase_order_id, second.purchase_order_id)
        po = PurchaseOrder.objects.get(pk=first.purchase_order_id)
        self.assertEqual(po.supplier_id, supplier.pk)
        self.assertEqual(po.items.count(), 2)
        self.assertEqual(
            sorted(po.items.values_list("purchase_quantity", flat=True)),
            [2, 3],
        )
        self.assertEqual(po.source_requests.count(), 2)

