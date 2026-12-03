from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from inventory.models import Department, Hotel, Organization, Product, Supplier
from kitchen.models import (
    DirectPurchase, DirectPurchaseItem, IngredientRestockItem,
    IngredientRestockRequest,
)


User = get_user_model()


class RequesterDraftPurchaseOrderTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="Draft PO Test Org")
        self.hotel = Hotel.objects.create(
            organization=organization, name="Draft PO Test Hotel"
        )
        self.kitchen = Department.objects.create(
            hotel=self.hotel, code="DPO-K", name="Draft PO Kitchen",
            department_type="KITCHEN",
        )
        self.requester = User.objects.create_user(
            username="draft_po_chef", password="test-password",
            role="KITCHEN", hotel=self.hotel, department=self.kitchen,
            is_department_head=True,
        )
        self.manager = User.objects.create_user(
            username="draft_po_manager", password="test-password",
            role="MANAGER", hotel=self.hotel,
        )
        self.supplier = Supplier.objects.create(
            hotel=self.hotel, name="Draft PO Supplier", is_active=True
        )
        self.ingredient = Product.objects.create(
            hotel=self.hotel, name="Draft PO Tomatoes", sku="DPO-TOMATO",
            product_type="RAW", base_unit="kg", purchase_unit="crate",
            unit_multiplier=10, cost_price=Decimal("0.00"),
        )
        self.request_obj = IngredientRestockRequest.objects.create(
            requested_by=self.requester, note="Tomatoes for service"
        )
        self.request_item = IngredientRestockItem.objects.create(
            request=self.request_obj, ingredient=self.ingredient,
            quantity=Decimal("20.000"), source="DIRECT",
        )
        self.url = reverse(
            "kitchen_ingredient_request_detail", args=[self.request_obj.pk]
        )

    def test_partial_delivery_is_entered_in_purchase_units_and_converted_to_base_stock(self):
        from inventory.models import Stock, StockCostLayer
        from kitchen.models import DirectPurchase
        from django.urls import reverse

        self.client.force_login(self.requester)
        self.client.post(self.url, {
            "action": "create_draft",
            "supplier": str(self.supplier.pk),
            f"purchase_quantity_{self.request_item.pk}": "2",
            f"cost_{self.request_item.pk}": "7000.00",
        })
        purchase = DirectPurchase.objects.get(ingredient_request=self.request_obj)
        self.client.force_login(self.manager)
        self.client.post(self.url, {"action": "approve", "manager_note": "Approved"})
        self.client.force_login(self.requester)

        from unittest.mock import patch
        with (
            patch("accounting.services.direct_purchase_accounting.direct_purchase_paid_value", return_value=Decimal("0.00")),
            patch("accounting.services.direct_purchase_accounting.direct_purchase_received_value", return_value=Decimal("0.00")),
            patch("accounting.services.direct_purchase_accounting.post_direct_purchase_receipt", return_value=Decimal("0.00")),
        ):
            response = self.client.post(
                reverse("direct_purchase_receive", args=[purchase.pk]),
                {f"received_purchase_{purchase.items.get().pk}": "0.5"},
            )

        purchase.refresh_from_db()
        purchase_item = purchase.items.get()
        stock = Stock.objects.get(product=self.ingredient, department=self.kitchen)
        layer = StockCostLayer.objects.get(source_reference=f"DP-{purchase.pk}-ITEM-{purchase_item.pk}")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(purchase.status, "PARTIALLY_RECEIVED")
        self.assertEqual(purchase_item.quantity_received, Decimal("5.000"))
        self.assertEqual(purchase_item.received_purchase_quantity, Decimal("0.5"))
        self.assertEqual(stock.quantity, Decimal("5.000"))
        self.assertEqual(layer.quantity_received, Decimal("5.000"))
        self.assertEqual(layer.unit_cost, Decimal("700.0000"))

    def test_assigned_kitchen_staff_can_open_ingredient_request_form(self):
        staff = User.objects.create_user(
            username="draft_po_regular_staff", password="test-password",
            role="KITCHEN", hotel=self.hotel, department=self.kitchen,
            is_department_head=False,
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("kitchen_ingredient_request_create"))
        self.assertEqual(response.status_code, 200)

    def test_kitchen_requester_can_open_own_request_history_and_detail(self):
        self.client.force_login(self.requester)

        list_response = self.client.get(reverse("kitchen_ingredient_requests"))
        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, f"#{self.request_obj.pk}")
        self.assertContains(
            list_response,
            reverse("kitchen_ingredient_request_detail", args=[self.request_obj.pk]),
        )

        detail_response = self.client.get(self.url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, "Create Draft Purchase Order")

    def test_requester_creates_draft_po_without_approving_the_request(self):
        self.client.force_login(self.requester)
        response = self.client.post(self.url, {
            "action": "create_draft",
            "supplier": str(self.supplier.pk),
            f"purchase_quantity_{self.request_item.pk}": "2",
            f"cost_{self.request_item.pk}": "7000.00",
            "purchase_note": "Supplier quoted for this week",
        })

        purchase = DirectPurchase.objects.get(ingredient_request=self.request_obj)
        purchase_item = purchase.items.get()
        self.request_obj.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("direct_purchase_detail", args=[purchase.pk]))
        detail_response = self.client.get(response.url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, "awaiting management approval")
        self.assertEqual(purchase.status, "DRAFT")
        self.assertIsNone(purchase.approved_by_id)
        self.assertIsNone(purchase.approved_at)
        self.assertEqual(purchase_item.purchase_quantity, Decimal("2"))
        self.assertEqual(purchase_item.purchase_unit, "crate")
        self.assertEqual(purchase_item.purchase_unit_cost, Decimal("7000.00"))
        self.assertEqual(purchase_item.quantity, Decimal("20.000"))
        self.assertEqual(purchase_item.unit_cost, Decimal("700.0000"))
        self.assertEqual(purchase.total_cost, Decimal("14000.00"))
        self.assertEqual(self.request_obj.status, "PENDING")

    def test_management_approves_requester_created_draft_in_one_step(self):
        self.client.force_login(self.requester)
        self.client.post(self.url, {
            "action": "create_draft",
            "supplier": str(self.supplier.pk),
            f"purchase_quantity_{self.request_item.pk}": "2",
            f"cost_{self.request_item.pk}": "7000.00",
        })
        purchase = DirectPurchase.objects.get(ingredient_request=self.request_obj)

        self.client.force_login(self.manager)
        response = self.client.post(self.url, {
            "action": "approve",
            "manager_note": "Supplier and prices reviewed",
        })

        purchase.refresh_from_db()
        self.request_obj.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(purchase.status, "APPROVED")
        self.assertEqual(purchase.approved_by_id, self.manager.pk)
        self.assertIsNotNone(purchase.approved_at)
        self.assertEqual(self.request_obj.status, "APPROVED")

    def test_requester_cannot_approve_own_direct_purchase_request(self):
        manager_request = IngredientRestockRequest.objects.create(
            requested_by=self.manager, note="Manager-originated request"
        )
        IngredientRestockItem.objects.create(
            request=manager_request, ingredient=self.ingredient,
            quantity=Decimal("2.000"), source="DIRECT",
        )
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("kitchen_ingredient_request_detail", args=[manager_request.pk]),
            {
                "action": "approve",
                "supplier": str(self.supplier.pk),
                "cost_%s" % manager_request.items.get().pk: "100.00",
            },
        )

        manager_request.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(manager_request.status, "PENDING")
        self.assertFalse(DirectPurchase.objects.filter(ingredient_request=manager_request).exists())

    def test_management_rejection_rejects_linked_draft_po(self):
        self.client.force_login(self.requester)
        self.client.post(self.url, {
            "action": "create_draft",
            "supplier": str(self.supplier.pk),
            f"purchase_quantity_{self.request_item.pk}": "2",
            f"cost_{self.request_item.pk}": "7000.00",
        })
        purchase = DirectPurchase.objects.get(ingredient_request=self.request_obj)

        self.client.force_login(self.manager)
        response = self.client.post(self.url, {
            "action": "reject", "manager_note": "Price not acceptable",
        })

        purchase.refresh_from_db()
        self.request_obj.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(purchase.status, "REJECTED")
        self.assertEqual(self.request_obj.status, "REJECTED")
