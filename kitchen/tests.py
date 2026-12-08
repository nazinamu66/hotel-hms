import csv
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from inventory.models import Department, Hotel, Organization, Product, Stock, StockCostLayer, StockMovement, StockMovementCostAllocation, StockTransfer, Supplier, stock_out
from accounting.models import Account, StaffReimbursement, JournalEntry, SupplierPayment
from billing.models import Folio, Guest
from restaurant.models import MenuItem, POSOrder, POSOrderItem, Shift

from kitchen.models import (
    DirectPurchase,
    DirectPurchaseItem,
    IngredientRestockItem,
    IngredientRestockRequest,
    ProductionBatch,
    ProductionIngredientUsage,
    Recipe,
    RecipeItem,
    RecipeVersion,
    RecipeVersionItem,
    KitchenSpoilageRecord,
    KitchenRestaurantTransfer,
    KitchenStorageLocation,
    KitchenRestrictedStockRecord,
    KitchenRestrictedStockLayer,
    PreparedIngredientStock,
    MealCombination,
    MealCombinationComponent,
)


User = get_user_model()


class IngredientRequestApprovalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Approval Test Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Approval Test Hotel",
        )
        cls.other_hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Other Approval Hotel",
        )
        cls.kitchen_department, _ = Department.objects.get_or_create(
            hotel=cls.hotel,
            department_type="KITCHEN",
            defaults={
                "code": "KAT",
                "name": "Kitchen Approval Tests",
            },
        )
        cls.requester = User.objects.create_user(
            username="kitchen_head",
            password="test-password",
            role="KITCHEN",
            hotel=cls.hotel,
            department=cls.kitchen_department,
            is_department_head=True,
        )
        cls.manager = User.objects.create_user(
            username="hotel_manager",
            password="test-password",
            role="MANAGER",
            hotel=cls.hotel,
        )
        cls.supplier = Supplier.objects.create(
            hotel=cls.hotel,
            name="Local Supplier",
            is_active=True,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel,
            name="Rice",
            sku="RICE-APPROVAL",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("100.00"),
        )
        cls.other_ingredient = Product.objects.create(
            hotel=cls.other_hotel,
            name="Other Rice",
            sku="OTHER-RICE-APPROVAL",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("100.00"),
        )

    def make_direct_request(self, *, ingredient=None, requester=None):
        request_obj = IngredientRestockRequest.objects.create(
            requested_by=requester or self.requester,
            note="Test request",
        )
        IngredientRestockItem.objects.create(
            request=request_obj,
            ingredient=ingredient or self.ingredient,
            quantity=Decimal("5.000"),
            source="DIRECT",
        )
        return request_obj

    def approve_payload(self, request_obj, *, cost="12.50", supplier=None):
        item = request_obj.items.select_related("ingredient").get()
        multiplier = Decimal(str(item.ingredient.unit_multiplier or 1))
        purchase_quantity = (item.quantity / multiplier).quantize(Decimal("0.001"))
        return {
            "action": "approve",
            "supplier": str((supplier or self.supplier).pk),
            f"cost_{item.pk}": cost,
            f"purchase_quantity_{item.pk}": str(purchase_quantity),
            "manager_note": "Reviewed",
        }

    def test_ingredient_request_form_shows_product_base_unit(self):
        self.client.force_login(self.requester)
        response = self.client.get(reverse("kitchen_ingredient_request_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rice — kg")
        self.assertContains(response, "Quantity (base unit)")

    def test_ingredient_request_detail_displays_quantity_in_base_unit(self):
        request_obj = self.make_direct_request()
        self.client.force_login(self.requester)
        response = self.client.get(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "5.000 kg")

        self.client.force_login(self.manager)
        manager_response = self.client.get(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk])
        )
        self.assertEqual(manager_response.status_code, 200)
        self.assertContains(manager_response, "Purchase-unit price — Rice (₦ per kg)")

    def test_kitchen_head_can_submit_urgent_purchase_without_posting_stock(self):
        self.client.force_login(self.requester)
        before_stock = Stock.objects.filter(product=self.ingredient).count()
        response = self.client.post(
            reverse("urgent_purchase_create"),
            {
                "supplier": str(self.supplier.pk),
                "purchase_date": "2026-10-26",
                "payment_source": "STAFF_FUNDS",
                "urgent_reason": "Immediate service requirement",
                "receipt_reference": "RCPT-URG-01",
                "goods_already_received": "on",
                "product_0": str(self.ingredient.pk),
                "quantity_0": "2.500",
                "unit_cost_0": "125.00",
            },
        )
        purchase = DirectPurchase.objects.get(urgent_purchase=True)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(purchase.status, "RECONCILIATION_PENDING")
        self.assertIsNone(purchase.ingredient_request)
        self.assertEqual(purchase.total_cost, Decimal("312.50"))
        self.assertEqual(purchase.payment_source, "STAFF_FUNDS")
        self.assertTrue(purchase.goods_already_received)
        self.assertEqual(purchase.items.count(), 1)
        self.assertEqual(Stock.objects.filter(product=self.ingredient).count(), before_stock)
        self.assertFalse(StockMovement.objects.filter(reference__contains=f"DP-{purchase.pk}").exists())

    def test_regular_kitchen_staff_cannot_submit_urgent_purchase(self):
        staff = User.objects.create_user(
            username="kitchen_staff_urgent",
            password="test-password",
            role="KITCHEN",
            hotel=self.hotel,
            department=self.kitchen_department,
            is_department_head=False,
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("urgent_purchase_create"))
        self.assertEqual(response.status_code, 403)

    def test_management_can_review_urgent_purchase_but_kitchen_cannot(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None,
            supplier=self.supplier,
            requested_by=self.requester,
            status="RECONCILIATION_PENDING",
            urgent_purchase=True,
            payment_source="STAFF_FUNDS",
            urgent_reason="Emergency restock",
            total_cost=Decimal("25.00"),
        )
        self.client.force_login(self.requester)
        self.assertEqual(self.client.get(reverse("urgent_purchase_review")).status_code, 403)
        self.client.force_login(self.manager)
        response = self.client.get(reverse("urgent_purchase_review"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"DP-{purchase.pk}")
        self.assertContains(response, "Emergency restock")

    def test_invalid_direct_purchase_cost_does_not_approve_or_create_purchase(self):
        request_obj = self.make_direct_request()
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk]),
            data=self.approve_payload(request_obj, cost="NaN"),
        )

        request_obj.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(request_obj.status, "PENDING")
        self.assertFalse(
            DirectPurchase.objects.filter(ingredient_request=request_obj).exists()
        )
        self.assertEqual(DirectPurchaseItem.objects.count(), 0)

    def test_manager_purchase_unit_price_is_converted_to_base_unit_cost(self):
        self.ingredient.purchase_unit = "bag"
        self.ingredient.unit_multiplier = 10
        self.ingredient.save()
        request_obj = self.make_direct_request()
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk]),
            data=self.approve_payload(request_obj, cost="1000.00"),
        )

        purchase = DirectPurchase.objects.get(ingredient_request=request_obj)
        item = purchase.items.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item.quantity, Decimal("5.000"))
        self.assertEqual(item.unit_cost, Decimal("100.0000"))
        self.assertEqual(purchase.total_cost, Decimal("500.00"))

    def test_urgent_purchase_converts_purchase_quantity_and_cost_to_base_units(self):
        self.ingredient.purchase_unit = "carton"
        self.ingredient.unit_multiplier = 12
        self.ingredient.save()
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse("urgent_purchase_create"),
            {
                "supplier": str(self.supplier.pk),
                "purchase_date": "2026-10-26",
                "payment_source": "STAFF_FUNDS",
                "urgent_reason": "Immediate service requirement",
                "product_0": str(self.ingredient.pk),
                "quantity_0": "2",
                "unit_cost_0": "24000.00",
            },
        )

        purchase = DirectPurchase.objects.get(urgent_purchase=True)
        item = purchase.items.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item.quantity, Decimal("24.000"))
        self.assertEqual(item.unit_cost, Decimal("2000.0000"))
        self.assertEqual(purchase.total_cost, Decimal("48000.00"))

    def test_valid_approval_creates_one_purchase_with_validated_total(self):
        request_obj = self.make_direct_request()
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk]),
            data=self.approve_payload(request_obj, cost="12.50"),
        )

        request_obj.refresh_from_db()
        purchase = DirectPurchase.objects.get(ingredient_request=request_obj)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("direct_purchase_detail", args=[purchase.pk]))
        self.assertEqual(request_obj.status, "APPROVED")
        self.assertEqual(purchase.status, "APPROVED")
        self.assertEqual(purchase.total_cost, Decimal("62.50"))
        self.assertEqual(purchase.items.count(), 1)

    def test_approved_direct_purchase_request_leaves_manager_approval_queue(self):
        request_obj = self.make_direct_request()
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk]),
            data=self.approve_payload(request_obj, cost="12.50"),
        )
        self.assertEqual(response.status_code, 302)

        queue_response = self.client.get(reverse("manager_ingredient_requests"))
        self.assertEqual(queue_response.status_code, 200)
        self.assertNotContains(queue_response, f"Request #{request_obj.pk}")

    def test_repeated_approval_does_not_create_duplicate_purchase(self):
        request_obj = self.make_direct_request()
        self.client.force_login(self.manager)
        url = reverse("kitchen_ingredient_request_detail", args=[request_obj.pk])
        payload = self.approve_payload(request_obj, cost="12.50")

        first_response = self.client.post(url, data=payload)
        second_response = self.client.post(url, data=payload)

        self.assertEqual(first_response.status_code, 302)
        self.assertEqual(second_response.status_code, 302)
        self.assertEqual(
            DirectPurchase.objects.filter(ingredient_request=request_obj).count(),
            1,
        )
        self.assertEqual(DirectPurchaseItem.objects.count(), 1)

    def test_manager_cannot_approve_request_containing_other_hotel_ingredient(self):
        request_obj = self.make_direct_request(ingredient=self.other_ingredient)
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk]),
            data=self.approve_payload(request_obj),
        )

        request_obj.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(request_obj.status, "PENDING")
        self.assertFalse(
            DirectPurchase.objects.filter(ingredient_request=request_obj).exists()
        )

    def test_manager_cannot_view_another_hotel_request(self):
        request_obj = self.make_direct_request(
            ingredient=self.other_ingredient,
            requester=User.objects.create_user(
                username="other_kitchen_head",
                password="test-password",
                role="KITCHEN",
                department=Department.objects.get_or_create(
                    hotel=self.other_hotel,
                    department_type="KITCHEN",
                    defaults={
                        "code": "OKT",
                        "name": "Other Approval Kitchen",
                    },
                )[0],
                is_department_head=True,
            ),
        )
        self.client.force_login(self.manager)

        response = self.client.get(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk])
        )

        self.assertEqual(response.status_code, 404)

    def make_store_request(self, quantities=(("Rice", Decimal("5.000")),)):
        request_obj = IngredientRestockRequest.objects.create(
            requested_by=self.requester,
            note="Store request",
            status="APPROVED",
        )
        for _name, quantity in quantities:
            IngredientRestockItem.objects.create(
                request=request_obj,
                ingredient=self.ingredient,
                quantity=quantity,
                source="STORE",
            )
        return request_obj

    def make_transfer_record(self, item, quantity):
        store_department, _ = Department.objects.get_or_create(
            hotel=self.hotel,
            department_type="STORE",
            defaults={"code": "STK", "name": "Approval Test Store"},
        )
        transfer = StockTransfer.objects.create(
            product=item.ingredient,
            from_department=store_department,
            to_department=self.kitchen_department,
            quantity=quantity,
            created_by=self.manager,
            ingredient_request_item=item,
        )
        # These status tests model transfers that have already executed.
        StockMovement.objects.create(
            product=item.ingredient,
            from_department=store_department,
            to_department=self.kitchen_department,
            quantity=quantity,
            movement_type="TRANSFER",
            created_by=self.manager,
            reference=f"TRANSFER-{transfer.pk}",
        )
        return transfer

    def test_unexecuted_transfer_does_not_count_as_issued(self):
        request_obj = self.make_store_request(
            quantities=(("Rice", Decimal("2.000")),)
        )
        item = request_obj.items.get()
        self.make_transfer_record(item, 2)
        # Remove the simulated movement so the transfer remains a draft.
        StockMovement.objects.filter(reference__startswith="TRANSFER-").delete()

        request_obj.update_issue_status()
        request_obj.refresh_from_db()

        self.assertEqual(request_obj.status, "APPROVED")
        self.assertIsNone(request_obj.received_at)

    def test_one_fully_issued_line_and_one_unissued_line_is_partial(self):
        request_obj = self.make_store_request(
            quantities=(
                ("Rice", Decimal("2.000")),
                ("Rice", Decimal("5.000")),
            )
        )
        items = list(request_obj.items.all())
        self.make_transfer_record(items[0], 2)

        request_obj.update_issue_status()
        request_obj.refresh_from_db()

        self.assertEqual(request_obj.status, "PARTIALLY_ISSUED")
        self.assertIsNone(request_obj.received_at)

    def test_store_request_becomes_received_only_when_all_lines_are_fulfilled(self):
        request_obj = self.make_store_request(
            quantities=(
                ("Rice", Decimal("2.000")),
                ("Rice", Decimal("3.000")),
            )
        )
        for item in request_obj.items.all():
            self.make_transfer_record(item, int(item.quantity))

        request_obj.update_issue_status()
        request_obj.refresh_from_db()

        self.assertEqual(request_obj.status, "RECEIVED")
        self.assertIsNotNone(request_obj.received_at)

    def make_paid_direct_purchase(self, *, quantity="5.000", unit_cost="12.50", request_obj=None):
        request_obj = request_obj or self.make_direct_request()
        request_obj.status = "APPROVED"
        request_obj.save(update_fields=["status"])
        purchase = DirectPurchase.objects.create(
            ingredient_request=request_obj,
            supplier=self.supplier,
            requested_by=self.requester,
            approved_by=self.manager,
            status="PAID",
            total_cost=Decimal(quantity) * Decimal(unit_cost),
        )
        item = DirectPurchaseItem.objects.create(
            purchase=purchase,
            product=self.ingredient,
            quantity=Decimal(quantity),
            unit_cost=Decimal(unit_cost),
        )
        return request_obj, purchase, item

    def test_approved_direct_request_links_kitchen_to_incoming_deliveries(self):
        request_obj = self.make_direct_request()
        purchase = DirectPurchase.objects.create(
            ingredient_request=request_obj,
            supplier=self.supplier,
            requested_by=self.requester,
            approved_by=self.manager,
            status="PAID",
            total_cost=Decimal("12.50"),
        )
        request_obj.status = "APPROVED"
        request_obj.approved_by = self.manager
        request_obj.save(update_fields=["status", "approved_by"])

        self.client.force_login(self.requester)
        response = self.client.get(
            reverse("kitchen_ingredient_request_detail", args=[request_obj.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("kitchen_incoming_deliveries"))
        self.assertNotContains(
            response,
            reverse("direct_purchase_detail", args=[purchase.pk]),
        )

    def test_kitchen_uses_delivery_queue_not_financial_purchase_pages(self):
        _, purchase, item = self.make_paid_direct_purchase()
        self.client.force_login(self.requester)

        register_response = self.client.get(reverse("direct_purchase_list"))
        detail_response = self.client.get(reverse("direct_purchase_detail", args=[purchase.pk]))
        deliveries_response = self.client.get(reverse("kitchen_incoming_deliveries"))

        self.assertNotEqual(register_response.status_code, 200)
        self.assertNotEqual(detail_response.status_code, 200)
        self.assertEqual(deliveries_response.status_code, 200)
        self.assertContains(deliveries_response, f"DP-{purchase.pk}")
        self.assertContains(deliveries_response, f"received_purchase_{item.pk}")
        self.assertNotContains(deliveries_response, "Payment summary")
        self.assertNotContains(deliveries_response, "Balance due")

    def test_approved_regular_direct_purchase_appears_in_incoming_deliveries(self):
        request_obj = self.make_direct_request()
        request_obj.status = "APPROVED"
        request_obj.approved_by = self.manager
        request_obj.save(update_fields=["status", "approved_by"])
        purchase = DirectPurchase.objects.create(
            ingredient_request=request_obj,
            supplier=self.supplier,
            requested_by=self.requester,
            approved_by=self.manager,
            status="APPROVED",
            urgent_purchase=False,
            total_cost=Decimal("25.00"),
        )
        item = DirectPurchaseItem.objects.create(
            purchase=purchase,
            product=self.ingredient,
            quantity=Decimal("2.000"),
            unit_cost=Decimal("12.50"),
        )
        self.client.force_login(self.requester)

        response = self.client.get(reverse("kitchen_incoming_deliveries"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"DP-{purchase.pk}")
        self.assertContains(response, f"received_purchase_{item.pk}")
        self.assertNotContains(response, "Incoming Purchase Orders")

    def test_kitchen_head_can_view_same_department_purchase_from_another_staff_member(self):
        colleague = User.objects.create_user(
            username="kitchen_colleague",
            password="test-password",
            role="KITCHEN",
            hotel=self.hotel,
            department=self.kitchen_department,
            is_department_head=False,
        )
        purchase = DirectPurchase.objects.create(
            ingredient_request=None,
            supplier=self.supplier,
            requested_by=colleague,
            approved_by=self.manager,
            status="APPROVED",
            urgent_purchase=False,
            total_cost=Decimal("25.00"),
        )
        DirectPurchaseItem.objects.create(
            purchase=purchase,
            product=self.ingredient,
            quantity=Decimal("2.000"),
            unit_cost=Decimal("12.50"),
        )
        self.client.force_login(self.requester)

        response = self.client.get(reverse("kitchen_incoming_deliveries"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"DP-{purchase.pk}")

    def test_kitchen_receipt_redirects_to_incoming_deliveries(self):
        _, purchase, item = self.make_paid_direct_purchase()
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse("direct_purchase_receive", args=[purchase.pk]),
            {f"received_purchase_{item.pk}": "1.000"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("kitchen_incoming_deliveries"))

    def test_direct_purchase_can_be_received_in_multiple_deliveries(self):
        request_obj, purchase, item = self.make_paid_direct_purchase()
        self.client.force_login(self.requester)
        url = reverse("direct_purchase_receive", args=[purchase.pk])

        first_response = self.client.post(url, {f"received_purchase_{item.pk}": "2.000"})
        item.refresh_from_db()
        purchase.refresh_from_db()
        request_obj.refresh_from_db()

        self.assertEqual(first_response.status_code, 302)
        self.assertEqual(item.quantity_received, Decimal("2.000"))
        self.assertEqual(purchase.status, "PARTIALLY_RECEIVED")
        self.assertEqual(request_obj.status, "PARTIALLY_ISSUED")
        self.assertIsNone(purchase.received_at)
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=self.kitchen_department).quantity,
            Decimal("2.000"),
        )
        self.assertEqual(
            StockCostLayer.objects.filter(product=self.ingredient, department=self.kitchen_department).count(),
            1,
        )

        second_response = self.client.post(url, {f"received_purchase_{item.pk}": "3.000"})
        item.refresh_from_db()
        purchase.refresh_from_db()
        request_obj.refresh_from_db()

        self.assertEqual(second_response.status_code, 302)
        self.assertEqual(item.quantity_received, Decimal("5.000"))
        self.assertEqual(purchase.status, "RECEIVED")
        self.assertIsNotNone(purchase.received_at)
        self.assertEqual(request_obj.status, "RECEIVED")
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=self.kitchen_department).quantity,
            Decimal("5.000"),
        )
        self.assertEqual(
            StockMovement.objects.filter(
                product=self.ingredient,
                movement_type="IN",
                reference__startswith=f"DP-{purchase.pk}-",
            ).count(),
            2,
        )
        self.assertEqual(
            StockCostLayer.objects.filter(product=self.ingredient, department=self.kitchen_department).count(),
            2,
        )

    def test_direct_purchase_rejects_quantity_above_outstanding(self):
        _request_obj, purchase, item = self.make_paid_direct_purchase(quantity="5.000")
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse("direct_purchase_receive", args=[purchase.pk]),
            {f"received_purchase_{item.pk}": "5.001"},
        )

        item.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item.quantity_received, Decimal("0.000"))
        self.assertEqual(purchase.status, "PAID")
        self.assertFalse(Stock.objects.filter(product=self.ingredient, department=self.kitchen_department).exists())
        self.assertFalse(StockMovement.objects.filter(reference__startswith=f"DP-{purchase.pk}-").exists())

    def test_direct_purchase_rejects_empty_receipt(self):
        _request_obj, purchase, item = self.make_paid_direct_purchase(quantity="5.000")
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse("direct_purchase_receive", args=[purchase.pk]),
            {f"received_purchase_{item.pk}": "0"},
        )

        item.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item.quantity_received, Decimal("0.000"))
        self.assertFalse(Stock.objects.filter(product=self.ingredient, department=self.kitchen_department).exists())

    def test_mixed_request_waits_for_direct_purchase_receipt(self):
        request_obj = self.make_store_request(
            quantities=(("Rice", Decimal("2.000")),)
        )
        IngredientRestockItem.objects.create(
            request=request_obj,
            ingredient=self.ingredient,
            quantity=Decimal("1.000"),
            source="DIRECT",
        )
        store_item = request_obj.items.get(source="STORE")
        self.make_transfer_record(store_item, 2)
        purchase = DirectPurchase.objects.create(
            ingredient_request=request_obj,
            supplier=self.supplier,
            requested_by=self.requester,
            approved_by=self.manager,
            status="PAID",
            total_cost=Decimal("12.50"),
        )

        request_obj.update_issue_status()
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "PARTIALLY_ISSUED")
        self.assertIsNone(request_obj.received_at)

        purchase.status = "RECEIVED"
        purchase.save(update_fields=["status"])
        request_obj.update_issue_status()
        request_obj.refresh_from_db()

        self.assertEqual(request_obj.status, "RECEIVED")
        self.assertIsNotNone(request_obj.received_at)



    def test_management_approval_records_audit_note_without_posting_stock(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None, supplier=self.supplier,
            requested_by=self.requester, status="RECONCILIATION_PENDING",
            urgent_purchase=True, payment_source="STAFF_FUNDS",
            urgent_reason="Urgent need", total_cost=Decimal("25.00"),
            goods_already_received=True,
        )
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("urgent_purchase_reconcile", args=[purchase.pk]),
            {"decision": "APPROVE", "reconciliation_note": "Receipt and cost checked."},
        )
        purchase.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(purchase.status, "APPROVED")
        self.assertEqual(purchase.reconciled_by, self.manager)
        self.assertIsNotNone(purchase.reconciled_at)
        self.assertEqual(purchase.reconciliation_note, "Receipt and cost checked.")
        self.assertFalse(StockMovement.objects.filter(reference__contains=f"DP-{purchase.pk}").exists())
        self.assertFalse(Stock.objects.filter(product=self.ingredient, department=self.kitchen_department).exists())

    def test_management_can_reject_urgent_purchase_with_reason(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None, supplier=self.supplier,
            requested_by=self.requester, status="RECONCILIATION_PENDING",
            urgent_purchase=True, payment_source="UNPAID",
            urgent_reason="Urgent need", total_cost=Decimal("25.00"),
        )
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("urgent_purchase_reconcile", args=[purchase.pk]),
            {"decision": "REJECT", "reconciliation_note": "Supplier receipt could not be verified."},
        )
        purchase.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(purchase.status, "REJECTED")
        self.assertEqual(purchase.reconciliation_note, "Supplier receipt could not be verified.")
        self.assertFalse(StockMovement.objects.filter(reference__contains=f"DP-{purchase.pk}").exists())

    def test_approved_urgent_purchase_can_be_received_once_and_partial_delivery_is_supported(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None, supplier=self.supplier,
            requested_by=self.requester, status="APPROVED",
            urgent_purchase=True, payment_source="STAFF_FUNDS",
            urgent_reason="Urgent need", total_cost=Decimal("25.00"),
        )
        item = DirectPurchaseItem.objects.create(
            purchase=purchase, product=self.ingredient,
            quantity=Decimal("2.000"), unit_cost=Decimal("12.50"),
        )
        self.client.force_login(self.requester)
        url = reverse("direct_purchase_receive", args=[purchase.pk])
        response = self.client.post(url, {f"received_purchase_{item.pk}": "1.000"})
        item.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item.quantity_received, Decimal("1.000"))
        self.assertEqual(purchase.status, "PARTIALLY_RECEIVED")
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=self.kitchen_department).quantity,
            Decimal("1.000"),
        )
        self.assertEqual(
            StockMovement.objects.filter(reference__contains=f"DP-{purchase.pk}").count(),
            1,
        )


    def test_staff_funded_urgent_purchase_creates_one_reimbursement_claim(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None,
            supplier=self.supplier,
            requested_by=self.requester,
            status="RECEIVED",
            urgent_purchase=True,
            payment_source="STAFF_FUNDS",
            urgent_reason="Emergency purchase",
            total_cost=Decimal("312.50"),
        )
        self.client.force_login(self.manager)
        url = reverse("accounting:staff_reimbursements")
        first = self.client.get(url)
        second = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        claim = StaffReimbursement.objects.get(direct_purchase=purchase)
        self.assertEqual(claim.claimant, self.requester)
        self.assertEqual(claim.amount, Decimal("312.50"))
        self.assertEqual(claim.status, "PENDING")
        self.assertEqual(StaffReimbursement.objects.filter(direct_purchase=purchase).count(), 1)


    def test_full_staff_funded_receipt_posts_inventory_and_payable_once(self):
        from accounting.models import Account, BusinessDay, JournalEntry, JournalLine, StaffReimbursement
        from django.utils import timezone
        from datetime import date

        for code, name, key, kind in [
            ("1200", "Inventory Asset", "inventory_asset", "inventory"),
            ("2000", "Accounts Payable", "accounts_payable", "current_liability"),
        ]:
            Account.objects.get_or_create(
                hotel=self.hotel, system_key=key,
                defaults={"code": code, "name": name, "account_type": kind, "is_system": True, "allow_posting": True},
            )
        BusinessDay.objects.get_or_create(hotel=self.hotel, date=date.today())
        purchase = DirectPurchase.objects.create(
            ingredient_request=None, supplier=self.supplier, requested_by=self.requester,
            status="APPROVED", urgent_purchase=True, payment_source="STAFF_FUNDS",
            urgent_reason="Emergency purchase", total_cost=Decimal("25.00"),
        )
        item = DirectPurchaseItem.objects.create(
            purchase=purchase, product=self.ingredient,
            quantity=Decimal("2.000"), unit_cost=Decimal("12.50"),
        )
        self.client.force_login(self.requester)
        response = self.client.post(reverse("direct_purchase_receive", args=[purchase.pk]), {f"received_purchase_{item.pk}": "2.000"})
        self.assertEqual(response.status_code, 302)
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, "RECEIVED")
        claim = StaffReimbursement.objects.get(direct_purchase=purchase)
        self.assertIsNotNone(claim.liability_journal_id)
        journal = claim.liability_journal
        lines = list(JournalLine.objects.filter(journal=journal).select_related("account"))
        self.assertEqual(sum((line.debit for line in lines), Decimal("0.00")), Decimal("25.00"))
        self.assertEqual(sum((line.credit for line in lines), Decimal("0.00")), Decimal("25.00"))
        self.assertTrue(any(line.account.system_key == "inventory_asset" and line.debit == Decimal("25.00") for line in lines))
        self.assertTrue(any(line.account.system_key == "accounts_payable" and line.credit == Decimal("25.00") for line in lines))
        self.client.post(reverse("direct_purchase_receive", args=[purchase.pk]), {f"received_purchase_{item.pk}": "1.000"})
        self.assertEqual(JournalEntry.objects.filter(hotel=self.hotel, reference=f"STAFF-REIMB-{claim.pk}-OBL", entry_type="PURCHASE").count(), 1)

    def test_kitchen_head_can_view_urgent_purchase_history(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None, supplier=self.supplier, requested_by=self.requester,
            status="RECONCILIATION_PENDING", urgent_purchase=True,
            payment_source="STAFF_FUNDS", urgent_reason="Emergency", total_cost=Decimal("10.00"),
        )
        self.client.force_login(self.requester)
        response = self.client.get(reverse("urgent_purchase_history"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"DP-{purchase.pk}")
        self.assertContains(response, "Awaiting Reconciliation")

    def test_approved_urgent_purchase_appears_in_incoming_deliveries(self):
        purchase = DirectPurchase.objects.create(
            ingredient_request=None, supplier=self.supplier, requested_by=self.requester,
            status="APPROVED", urgent_purchase=True, payment_source="STAFF_FUNDS",
            urgent_reason="Emergency", total_cost=Decimal("20.00"),
        )
        DirectPurchaseItem.objects.create(
            purchase=purchase, product=self.ingredient,
            quantity=Decimal("2.000"), unit_cost=Decimal("10.00"),
        )
        self.client.force_login(self.requester)
        response = self.client.get(reverse("kitchen_incoming_deliveries"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"DP-{purchase.pk}")
        self.assertContains(response, "Record received quantities")


    def test_real_partial_store_transfers_update_stock_fifo_and_request_status(self):
        request_obj = self.make_store_request(
            quantities=(("Rice", Decimal("5.000")),)
        )
        item = request_obj.items.get()
        store, _ = Department.objects.get_or_create(
            hotel=self.hotel,
            department_type="STORE",
            defaults={"code": "STK", "name": "Approval Test Store"},
        )
        Stock.objects.create(
            product=self.ingredient, department=store, quantity=Decimal("10.000")
        )
        StockCostLayer.objects.create(
            product=self.ingredient, department=store,
            quantity_received=Decimal("10.000"), quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("100.0000"),
        )

        first = StockTransfer.objects.create(
            product=self.ingredient, from_department=store,
            to_department=self.kitchen_department, quantity=Decimal("2.000"),
            created_by=self.manager, ingredient_request_item=item,
        )
        first.execute()
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "PARTIALLY_ISSUED")
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=store).quantity,
            Decimal("8.000"),
        )
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=self.kitchen_department).quantity,
            Decimal("2.000"),
        )
        self.assertEqual(
            StockCostLayer.objects.get(product=self.ingredient, department=store).quantity_remaining,
            Decimal("8.000"),
        )
        self.assertEqual(
            StockCostLayer.objects.get(product=self.ingredient, department=self.kitchen_department).quantity_remaining,
            Decimal("2.000"),
        )

        second = StockTransfer.objects.create(
            product=self.ingredient, from_department=store,
            to_department=self.kitchen_department, quantity=Decimal("3.000"),
            created_by=self.manager, ingredient_request_item=item,
        )
        second.execute()
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "RECEIVED")
        self.assertIsNotNone(request_obj.received_at)
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=store).quantity,
            Decimal("5.000"),
        )
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=self.kitchen_department).quantity,
            Decimal("5.000"),
        )
        self.assertEqual(
            StockMovement.objects.filter(
                reference__in=[f"TRANSFER-{first.pk}", f"TRANSFER-{second.pk}"],
                movement_type="TRANSFER",
            ).count(),
            2,
        )

    def test_store_transfer_cannot_over_issue_remaining_request_quantity(self):
        request_obj = self.make_store_request(
            quantities=(("Rice", Decimal("5.000")),)
        )
        item = request_obj.items.get()
        store, _ = Department.objects.get_or_create(
            hotel=self.hotel,
            department_type="STORE",
            defaults={"code": "STK", "name": "Approval Test Store"},
        )
        Stock.objects.create(
            product=self.ingredient, department=store, quantity=Decimal("10.000")
        )
        StockCostLayer.objects.create(
            product=self.ingredient, department=store,
            quantity_received=Decimal("10.000"), quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("100.0000"),
        )
        first = StockTransfer.objects.create(
            product=self.ingredient, from_department=store,
            to_department=self.kitchen_department, quantity=Decimal("2.000"),
            created_by=self.manager, ingredient_request_item=item,
        )
        first.execute()

        over_issue = StockTransfer.objects.create(
            product=self.ingredient, from_department=store,
            to_department=self.kitchen_department, quantity=Decimal("4.000"),
            created_by=self.manager, ingredient_request_item=item,
        )
        with self.assertRaisesMessage(ValidationError, "exceeds the remaining requested quantity"):
            over_issue.execute()

        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, "PARTIALLY_ISSUED")
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=store).quantity,
            Decimal("8.000"),
        )
        self.assertEqual(
            Stock.objects.get(product=self.ingredient, department=self.kitchen_department).quantity,
            Decimal("2.000"),
        )
        self.assertFalse(
            StockMovement.objects.filter(reference=f"TRANSFER-{over_issue.pk}").exists()
        )


class ProductionOverrideSecurityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Recipe Override Org")
        cls.hotel = Hotel.objects.create(organization=cls.organization, name="Recipe Override Hotel")
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, department_type="KITCHEN", code="ROK", name="Override Kitchen"
        )
        cls.producer = User.objects.create_user(
            username="override_kitchen", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.kitchen,
        )
        cls.manager = User.objects.create_user(
            username="override_manager", password="test-password", role="MANAGER", hotel=cls.hotel,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel, name="Override Flour", sku="OVERRIDE-FLOUR",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        cls.ingredient.departments.add(cls.kitchen)
        cls.finished = Product.objects.create(
            hotel=cls.hotel, name="Override Bread", sku="OVERRIDE-BREAD",
            product_type="FOOD", base_unit="each", cost_price=Decimal("0.00"),
        )
        cls.recipe = Recipe.objects.create(name="Override Bread Recipe", product=cls.finished)
        cls.version = RecipeVersion.objects.create(
            recipe=cls.recipe, version_number=1, status="APPROVED",
            created_by=cls.producer, approved_by=cls.manager,
        )
        RecipeVersionItem.objects.create(
            recipe_version=cls.version, ingredient=cls.ingredient,
            quantity=Decimal("1.000"), unit="kg", control_mode="STRICT",
        )
        cls.recipe.active_version = cls.version
        cls.recipe.version = 1
        cls.recipe.save(update_fields=["active_version", "version"])

    def make_pending_batch(self, *, requester=None, producer=None):
        return ProductionBatch.objects.create(
            recipe=self.recipe,
            recipe_version=self.version,
            quantity_produced=2,
            produced_by=producer or self.producer,
            override_status="PENDING",
            override_requested_by=requester or self.producer,
            override_reason="Approved variance test",
            pending_actual_quantities={
                str(self.ingredient.pk): {"quantity": "2.500", "reason": "Documented variance"}
            },
        )

    def test_kitchen_user_cannot_approve_strict_override(self):
        batch = self.make_pending_batch()
        self.client.force_login(self.producer)
        response = self.client.post(reverse("production_override_approve", args=[batch.pk]))
        batch.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(batch.override_status, "PENDING")
        self.assertFalse(batch.is_executed)

    def test_requester_cannot_approve_own_strict_override(self):
        batch = self.make_pending_batch()
        self.client.force_login(self.manager)
        # The requester's identity is also checked independently of producer.
        batch.override_requested_by = self.manager
        batch.save(update_fields=["override_requested_by"])
        response = self.client.post(reverse("production_override_approve", args=[batch.pk]))
        batch.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(batch.override_status, "PENDING")
        self.assertFalse(batch.is_executed)

    def test_manager_cannot_reject_request_they_submitted(self):
        batch = self.make_pending_batch()
        batch.override_requested_by = self.manager
        batch.save(update_fields=["override_requested_by"])
        self.client.force_login(self.manager)
        response = self.client.post(reverse("production_override_reject", args=[batch.pk]))
        batch.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(batch.override_status, "PENDING")
        self.assertIsNone(batch.override_rejected_by)



    def test_strict_override_cannot_be_executed_by_its_requester(self):
        from django.core.exceptions import ValidationError
        from django.utils import timezone

        batch = self.make_pending_batch(requester=self.manager)
        batch.override_status = "APPROVED"
        batch.override_approved_by = self.manager
        batch.override_approved_at = timezone.now()
        batch.save(update_fields=["override_status", "override_approved_by", "override_approved_at"])

        with self.assertRaisesMessage(ValidationError, "variance requires an authorized manager override"):
            batch._collect_ingredient_rows(
                {str(self.ingredient.pk): {"quantity": "2.500", "reason": "Test"}},
                allow_strict_override=True,
            )

    def test_independent_manager_approval_executes_strict_override_and_records_usage(self):
        from inventory.models import Stock

        # Production requires cost-layer coverage so the finished-food layer
        # and subsequent POS COGS cannot be understated.
        Account.objects.create(
            hotel=self.hotel, code="INV-RAW-OVR", name="Inventory Asset",
            slug="inventory-asset", account_type="inventory",
        )
        Account.objects.create(
            hotel=self.hotel, code="INV-FG-OVR", name="Finished Goods Inventory",
            slug="finished-goods-inventory", account_type="inventory",
        )
        Stock.objects.create(
            product=self.ingredient, department=self.kitchen,
            quantity=Decimal("10.000"),
        )
        StockCostLayer.objects.create(
            product=self.ingredient, department=self.kitchen,
            quantity_received=Decimal("10.000"), quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("10.0000"),
        )
        batch = self.make_pending_batch()
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("production_override_approve", args=[batch.pk])
        )

        batch.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(batch.override_status, "APPROVED")
        self.assertEqual(batch.override_approved_by, self.manager)
        self.assertIsNotNone(batch.override_approved_at)
        self.assertTrue(batch.is_executed)

        usage = batch.ingredient_usages.get(ingredient=self.ingredient)
        self.assertEqual(usage.expected_quantity, Decimal("2.000"))
        self.assertEqual(usage.actual_quantity, Decimal("2.500"))
        self.assertEqual(usage.variance, Decimal("0.500"))
        self.assertEqual(usage.variance_reason, "Documented variance")
        self.assertEqual(usage.shortage_quantity, Decimal("0.000"))

        self.assertTrue(
            StockMovement.objects.filter(
                reference=f"PROD-{batch.pk}",
                movement_type="OUT",
                product=self.ingredient,
            ).exists()
        )
        finished_stock = Stock.objects.get(
            product=self.finished, department=self.kitchen
        )
        self.assertEqual(finished_stock.quantity, Decimal("2"))
        self.assertTrue(
            StockMovement.objects.filter(
                reference=f"PROD-{batch.pk}",
                movement_type="IN",
                product=self.finished,
            ).exists()
        )
        finished_layer = StockCostLayer.objects.get(
            product=self.finished,
            department=self.kitchen,
            source_reference=f"PROD-{batch.pk}",
        )
        self.assertEqual(finished_layer.quantity_received, Decimal("2.000"))
        self.assertEqual(finished_layer.quantity_remaining, Decimal("2.000"))
        self.assertEqual(finished_layer.unit_cost, Decimal("12.5000"))

    def test_uncosted_ingredient_stock_blocks_production_and_rolls_back_all_changes(self):
        from inventory.models import Stock

        stock = Stock.objects.create(
            product=self.ingredient, department=self.kitchen,
            quantity=Decimal("10.000"),
        )
        batch = ProductionBatch.objects.create(
            recipe=self.recipe,
            recipe_version=self.version,
            quantity_produced=2,
            produced_by=self.producer,
        )

        with self.assertRaisesMessage(ValidationError, "has no FIFO cost-layer coverage"):
            batch.execute(actual_quantities={
                str(self.ingredient.pk): {"quantity": "2.000", "unit": "kg"}
            })

        stock.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("10.000"))
        self.assertFalse(batch.is_executed)
        self.assertEqual(batch.ingredient_usages.count(), 0)
        self.assertFalse(StockMovement.objects.filter(reference=f"PROD-{batch.pk}").exists())
        self.assertFalse(Stock.objects.filter(
            product=self.finished, department=self.kitchen
        ).exists())
        self.assertFalse(StockCostLayer.objects.filter(
            product=self.finished, department=self.kitchen
        ).exists())

    def test_insufficient_ingredient_stock_blocks_batch_without_partial_changes(self):
        from inventory.models import Stock

        batch = ProductionBatch.objects.create(
            recipe=self.recipe,
            recipe_version=self.version,
            quantity_produced=1,
            produced_by=self.producer,
        )

        with self.assertRaisesMessage(ValidationError, "Insufficient stock"):
            batch.execute(actual_quantities={
                str(self.ingredient.pk): {"quantity": "1.000", "unit": "kg"}
            })

        batch.refresh_from_db()
        self.assertFalse(batch.is_executed)
        self.assertEqual(batch.ingredient_usages.count(), 0)
        self.assertFalse(StockMovement.objects.filter(reference=f"PROD-{batch.pk}").exists())
        self.assertFalse(Stock.objects.filter(
            product=self.finished, department=self.kitchen
        ).exists())
        self.assertFalse(Stock.objects.filter(
            product=self.ingredient, department=self.kitchen
        ).exists())

    def test_batch_execution_pins_version_before_validating_recipe_ingredients(self):
        batch = ProductionBatch.objects.create(
            recipe=self.recipe, quantity_produced=1, produced_by=self.producer,
        )
        # The source recipe has no mutable RecipeItem rows. Validation must
        # still enforce department assignment from the pinned approved snapshot.
        self.ingredient.departments.remove(self.kitchen)
        from django.core.exceptions import ValidationError
        # The error must come from the snapshot's ingredient assignment, not
        # from the empty mutable RecipeItem relation. The surrounding atomic
        # transaction rolls the temporary version pin back with the failure.
        with self.assertRaisesMessage(ValidationError, "is not assigned to this kitchen"):
            batch.execute(actual_quantities={str(self.ingredient.pk): "1.000"})
        batch.refresh_from_db()
        self.assertIsNone(batch.recipe_version_id)
        self.assertFalse(batch.is_executed)


class DraftRecipeUnitEditingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Draft Unit Org")
        cls.hotel = Hotel.objects.create(organization=cls.organization, name="Draft Unit Hotel")
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, department_type="KITCHEN", code="DUK", name="Draft Unit Kitchen"
        )
        cls.head = User.objects.create_user(
            username="draft_unit_head", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.kitchen, is_department_head=True,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel, name="Draft Unit Flour", sku="DRAFT-UNIT-FLOUR",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        cls.ingredient.departments.add(cls.kitchen)
        cls.finished = Product.objects.create(
            hotel=cls.hotel, name="Draft Unit Bread", sku="DRAFT-UNIT-BREAD",
            product_type="FOOD", base_unit="each", cost_price=Decimal("0.00"),
        )
        cls.recipe = Recipe.objects.create(name="Draft Unit Bread Recipe", product=cls.finished)
        cls.draft = RecipeVersion.objects.create(
            recipe=cls.recipe, version_number=1, status="DRAFT", created_by=cls.head,
        )
        cls.item = RecipeVersionItem.objects.create(
            recipe_version=cls.draft, ingredient=cls.ingredient,
            quantity=Decimal("1.000"), unit="kg", control_mode="STRICT",
        )

    def setUp(self):
        self.client.force_login(self.head)

    def test_draft_quantity_in_grams_is_saved_in_inventory_kilograms(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_item_update", args=[self.draft.pk, self.item.pk]),
            {"quantity": "250", "unit": "g"},
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("0.250"))
        self.assertEqual(self.item.unit, "kg")

    def test_incompatible_unit_is_rejected_without_changing_draft(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_item_update", args=[self.draft.pk, self.item.pk]),
            {"quantity": "250", "unit": "ml"},
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("1.000"))
        self.assertEqual(self.item.unit, "kg")

    def test_approved_recipe_version_cannot_be_edited(self):
        self.draft.status = "APPROVED"
        self.draft.save(update_fields=["status"])
        response = self.client.post(
            reverse("kitchen_recipe_version_item_update", args=[self.draft.pk, self.item.pk]),
            {"quantity": "250", "unit": "g"},
        )
        self.assertEqual(response.status_code, 403)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, Decimal("1.000"))
    def test_can_add_ingredient_to_draft_without_changing_live_recipe(self):
        salt = Product.objects.create(
            hotel=self.hotel, name="Draft Unit Salt", sku="DRAFT-UNIT-SALT",
            product_type="RAW", base_unit="kg", cost_price=Decimal("2.00"),
        )
        response = self.client.post(
            reverse("kitchen_recipe_version_item_add", args=[self.draft.pk]),
            {
                "ingredient_id": str(salt.pk),
                "quantity": "500",
                "unit": "g",
                "control_mode": "TOLERANCE",
                "tolerance_percent": "5",
                "tolerance_quantity": "0.100",
            },
        )
        self.assertEqual(response.status_code, 302)
        added = RecipeVersionItem.objects.get(recipe_version=self.draft, ingredient=salt)
        self.assertEqual(added.quantity, Decimal("0.500"))
        self.assertEqual(added.unit, "kg")
        self.assertEqual(added.control_mode, "TOLERANCE")
        self.assertEqual(added.tolerance_percent, Decimal("5.00"))
        self.assertEqual(added.tolerance_quantity, Decimal("0.100"))
        self.assertFalse(self.recipe.items.filter(ingredient=salt).exists())

    def test_can_remove_ingredient_from_draft_without_changing_live_recipe(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_item_remove", args=[self.draft.pk, self.item.pk]),
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(RecipeVersionItem.objects.filter(pk=self.item.pk).exists())
        self.assertFalse(self.recipe.items.exists())

    def test_approved_recipe_version_cannot_add_or_remove_ingredients(self):
        salt = Product.objects.create(
            hotel=self.hotel, name="Draft Unit Salt Approved", sku="DRAFT-UNIT-SALT-APP",
            product_type="RAW", base_unit="kg", cost_price=Decimal("2.00"),
        )
        self.draft.status = "APPROVED"
        self.draft.save(update_fields=["status"])
        add_response = self.client.post(
            reverse("kitchen_recipe_version_item_add", args=[self.draft.pk]),
            {"ingredient_id": str(salt.pk), "quantity": "1", "unit": "kg"},
        )
        remove_response = self.client.post(
            reverse("kitchen_recipe_version_item_remove", args=[self.draft.pk, self.item.pk]),
        )
        self.assertEqual(add_response.status_code, 403)
        self.assertEqual(remove_response.status_code, 403)
        self.assertFalse(RecipeVersionItem.objects.filter(recipe_version=self.draft, ingredient=salt).exists())
        self.assertTrue(RecipeVersionItem.objects.filter(pk=self.item.pk).exists())

    def test_draft_item_update_saves_absolute_tolerance(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_item_update", args=[self.draft.pk, self.item.pk]),
            {
                "quantity": "1",
                "unit": "kg",
                "control_mode": "TOLERANCE",
                "tolerance_percent": "10",
                "tolerance_quantity": "0.250",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual(self.item.control_mode, "TOLERANCE")
        self.assertEqual(self.item.tolerance_percent, Decimal("10"))
        self.assertEqual(self.item.tolerance_quantity, Decimal("0.250"))

    def test_absolute_tolerance_blocks_tolerance_mode_even_when_percentage_passes(self):
        self.item.control_mode = "TOLERANCE"
        self.item.tolerance_percent = Decimal("100.00")
        self.item.tolerance_quantity = Decimal("0.100")
        self.item.save(update_fields=["control_mode", "tolerance_percent", "tolerance_quantity"])
        batch = ProductionBatch(
            recipe=self.recipe,
            recipe_version=self.draft,
            quantity_produced=1,
            produced_by=self.head,
        )
        with self.assertRaises(ValidationError):
            batch._collect_ingredient_rows({
                str(self.ingredient.pk): {"quantity": "1.200", "unit": "kg"}
            })

    def test_flexible_absolute_tolerance_requires_reason_when_exceeded(self):
        self.item.control_mode = "FLEXIBLE"
        self.item.tolerance_percent = Decimal("100.00")
        self.item.tolerance_quantity = Decimal("0.100")
        self.item.save(update_fields=["control_mode", "tolerance_percent", "tolerance_quantity"])
        batch = ProductionBatch(
            recipe=self.recipe,
            recipe_version=self.draft,
            quantity_produced=1,
            produced_by=self.head,
        )
        with self.assertRaises(ValidationError):
            batch._collect_ingredient_rows({
                str(self.ingredient.pk): {"quantity": "1.200", "unit": "kg"}
            })
        Stock.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            quantity=Decimal("2.000"),
        )
        rows = batch._collect_ingredient_rows({
            str(self.ingredient.pk): {
                "quantity": "1.200",
                "unit": "kg",
                "reason": "Ingredient spilled during preparation",
            }
        })
        self.assertEqual(rows[0][2], Decimal("1.200"))
        self.assertEqual(rows[0][3], "Ingredient spilled during preparation")



class RecipeVersionSourceOfTruthTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Recipe Version Regression Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization, name="Recipe Version Regression Hotel"
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, department_type="KITCHEN",
            code="RVRK", name="Recipe Version Regression Kitchen",
        )
        cls.head = User.objects.create_user(
            username="recipe_version_regression_head", password="test-password",
            role="KITCHEN", hotel=cls.hotel, department=cls.kitchen,
            is_department_head=True,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel, name="Regression Flour", sku="RVR-FLOUR",
            product_type="RAW", base_unit="kg", cost_price=Decimal("5.00"),
        )
        cls.ingredient.departments.add(cls.kitchen)
        cls.finished = Product.objects.create(
            hotel=cls.hotel, name="Regression Bread", sku="RVR-BREAD",
            product_type="FOOD", base_unit="each", cost_price=Decimal("0.00"),
        )
        cls.recipe = Recipe.objects.create(name="Regression Bread Recipe", product=cls.finished)
        cls.version_one = RecipeVersion.objects.create(
            recipe=cls.recipe, version_number=1, status="APPROVED", created_by=cls.head,
            approved_by=cls.head,
        )
        RecipeVersionItem.objects.create(
            recipe_version=cls.version_one, ingredient=cls.ingredient,
            quantity=Decimal("0.750"), unit="kg", control_mode="TOLERANCE",
            tolerance_percent=Decimal("5.00"), tolerance_quantity=Decimal("0.100"),
        )
        cls.recipe.active_version = cls.version_one
        cls.recipe.version = 1
        cls.recipe.save(update_fields=["active_version", "version"])
        # Deliberately stale legacy data: it must not override the approved snapshot.
        RecipeItem.objects.create(
            recipe=cls.recipe, ingredient=cls.ingredient, quantity=Decimal("9.000"),
            control_mode="STRICT", created_by=cls.head,
        )

    def setUp(self):
        self.client.force_login(self.head)

    def test_new_draft_copies_active_approved_snapshot_not_stale_legacy_items(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_draft_create", args=[self.recipe.pk]),
            {"change_note": "Test next revision"},
        )
        self.assertEqual(response.status_code, 302)
        new_version = RecipeVersion.objects.get(recipe=self.recipe, version_number=2)
        copied = new_version.items.get(ingredient=self.ingredient)
        self.assertEqual(copied.quantity, Decimal("0.750"))
        self.assertEqual(copied.unit, "kg")
        self.assertEqual(copied.control_mode, "TOLERANCE")
        self.assertEqual(copied.tolerance_percent, Decimal("5.00"))
        self.assertEqual(copied.tolerance_quantity, Decimal("0.100"))

    def test_approval_rejects_ingredient_not_assigned_to_kitchen(self):
        draft = RecipeVersion.objects.create(
            recipe=self.recipe, version_number=2, status="DRAFT", created_by=self.head,
        )
        RecipeVersionItem.objects.create(
            recipe_version=draft, ingredient=self.ingredient,
            quantity=Decimal("1.000"), unit="kg", control_mode="STRICT",
        )
        self.ingredient.departments.remove(self.kitchen)

        response = self.client.post(
            reverse("kitchen_recipe_version_approve", args=[draft.pk]),
        )
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.recipe.refresh_from_db()
        self.assertEqual(draft.status, "DRAFT")
        self.assertEqual(self.recipe.active_version_id, self.version_one.pk)



class KitchenSpoilageWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Spoilage Test Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization, name="Spoilage Test Hotel",
        )
        cls.other_hotel = Hotel.objects.create(
            organization=cls.organization, name="Other Spoilage Hotel",
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, department_type="KITCHEN",
            code="SPK", name="Spoilage Test Kitchen",
        )
        cls.other_kitchen = Department.objects.create(
            hotel=cls.other_hotel, department_type="KITCHEN",
            code="OSPK", name="Other Spoilage Kitchen",
        )
        cls.kitchen_user = User.objects.create_user(
            username="spoilage_kitchen", password="test-password",
            role="KITCHEN", hotel=cls.hotel, department=cls.kitchen,
        )
        cls.kitchen_head = User.objects.create_user(
            username="spoilage_kitchen_head", password="test-password",
            role="KITCHEN", hotel=cls.hotel, department=cls.kitchen,
            is_department_head=True,
        )
        cls.other_kitchen_head = User.objects.create_user(
            username="other_spoilage_kitchen_head", password="test-password",
            role="KITCHEN", hotel=cls.other_hotel, department=cls.other_kitchen,
            is_department_head=True,
        )
        cls.manager = User.objects.create_user(
            username="spoilage_manager", password="test-password",
            role="MANAGER", hotel=cls.hotel,
        )
        cls.other_manager = User.objects.create_user(
            username="other_spoilage_manager", password="test-password",
            role="MANAGER", hotel=cls.other_hotel,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel, name="Spoilage Flour", sku="SPOILAGE-FLOUR",
            product_type="RAW", base_unit="kg", cost_price=Decimal("5.00"),
        )
        cls.ingredient.departments.add(cls.kitchen)
        cls.finished_food = Product.objects.create(
            hotel=cls.hotel, name="Spoilage Bread", sku="SPOILAGE-BREAD",
            product_type="FOOD", base_unit="each", cost_price=Decimal("0.00"),
        )
        cls.finished_food.departments.add(cls.kitchen)
        cls.other_ingredient = Product.objects.create(
            hotel=cls.other_hotel, name="Other Hotel Flour",
            sku="OTHER-SPOILAGE-FLOUR", product_type="RAW",
            base_unit="kg", cost_price=Decimal("5.00"),
        )

        cls.spoilage_expense, _ = Account.objects.get_or_create(
            hotel=cls.hotel, system_key="spoilage_expense", is_system=True,
            defaults={
                "code": "SP-EXP", "name": "Spoilage Expense",
                "slug": "spoilage-expense-workflow-test",
                "account_type": "expense",
            },
        )
        cls.inventory_asset, _ = Account.objects.get_or_create(
            hotel=cls.hotel, system_key="inventory_asset", is_system=True,
            defaults={
                "code": "SP-INV", "name": "Inventory Asset",
                "slug": "inventory-asset-workflow-test",
                "account_type": "inventory",
            },
        )
        cls.finished_goods, _ = Account.objects.get_or_create(
            hotel=cls.hotel, system_key="finished_goods_inventory", is_system=True,
            defaults={
                "code": "SP-FG", "name": "Finished Goods Inventory",
                "slug": "finished-goods-workflow-test",
                "account_type": "inventory",
            },
        )

    def setUp(self):
        self.client.force_login(self.kitchen_user)

    def add_stock(self, product=None, quantity="10.000", unit_cost="5.0000"):
        product = product or self.ingredient
        stock = Stock.objects.create(
            product=product, department=self.kitchen, quantity=Decimal(quantity),
        )
        StockCostLayer.objects.create(
            product=product, department=self.kitchen,
            quantity_received=Decimal(quantity),
            quantity_remaining=Decimal(quantity),
            unit_cost=Decimal(unit_cost),
        )
        return stock

    def spoilage_payload(self, product=None, quantity="2.000"):
        return {
            "product": str((product or self.ingredient).pk),
            "quantity": quantity,
            "reason_code": "SPOILED",
            "notes": "Automated workflow test",
        }

    def test_valid_spoilage_deducts_stock_and_posts_fifo_cost_journal(self):
        stock = self.add_stock()
        response = self.client.post(
            reverse("kitchen_spoilage"), self.spoilage_payload(quantity="2.000"),
        )

        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("8.000"))

        record = KitchenSpoilageRecord.objects.get()
        self.assertEqual(record.quantity, Decimal("2.000"))
        self.assertEqual(record.cost_amount, Decimal("10.00"))
        self.assertEqual(record.recorded_by, self.kitchen_user)
        self.assertEqual(record.review_status, "PENDING")
        self.assertIsNotNone(record.stock_movement)
        self.assertEqual(record.stock_movement.movement_type, "OUT")
        self.assertEqual(record.stock_movement.quantity, Decimal("2.000"))
        self.assertEqual(record.stock_movement.reference, f"SPOILAGE-{record.pk}")
        self.assertEqual(record.stock_movement.cost_allocations.count(), 1)

        journal = JournalEntry.objects.get(reference=f"SPOILAGE-{record.pk}")
        lines = list(journal.lines.select_related("account").order_by("id"))
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            (lines[0].account.system_key, lines[0].debit, lines[0].credit),
            ("spoilage_expense", Decimal("10.00"), Decimal("0.00")),
        )
        self.assertEqual(
            (lines[1].account.system_key, lines[1].debit, lines[1].credit),
            ("inventory_asset", Decimal("0.00"), Decimal("10.00")),
        )

    def test_reposting_same_spoilage_journal_reference_returns_existing_entry(self):
        self.add_stock()
        response = self.client.post(
            reverse("kitchen_spoilage"),
            self.spoilage_payload(quantity="2.000"),
        )
        self.assertEqual(response.status_code, 302)

        record = KitchenSpoilageRecord.objects.get()
        original = JournalEntry.objects.get(reference=f"SPOILAGE-{record.pk}")
        from accounting.services.journal import post_journal_entry

        duplicate_attempt = post_journal_entry(
            hotel=self.hotel,
            description="Duplicate attempt for test",
            created_by=self.kitchen_user,
            entry_type="NORMAL",
            reference=f"SPOILAGE-{record.pk}",
            lines=[
                {"account": self.spoilage_expense, "debit": Decimal("10.00")},
                {"account": self.inventory_asset, "credit": Decimal("10.00")},
            ],
        )

        self.assertEqual(duplicate_attempt.pk, original.pk)
        self.assertEqual(
            JournalEntry.objects.filter(reference=f"SPOILAGE-{record.pk}").count(),
            1,
        )
        self.assertEqual(original.lines.count(), 2)

    def test_journal_posting_failure_rolls_back_spoilage_stock_and_records(self):
        stock = self.add_stock()
        layer = StockCostLayer.objects.get(
            product=self.ingredient,
            department=self.kitchen,
        )

        with patch(
            "accounting.services.journal.post_journal_entry",
            side_effect=RuntimeError("Simulated journal posting failure"),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "Simulated journal posting failure"
            ):
                self.client.post(
                    reverse("kitchen_spoilage"),
                    self.spoilage_payload(quantity="2.000"),
                )

        stock.refresh_from_db()
        layer.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("10.000"))
        self.assertEqual(layer.quantity_remaining, Decimal("10.000"))
        self.assertEqual(KitchenSpoilageRecord.objects.count(), 0)
        self.assertEqual(
            StockMovement.objects.filter(reference__startswith="SPOILAGE-").count(),
            0,
        )
        self.assertEqual(
            JournalEntry.objects.filter(reference__startswith="SPOILAGE-").count(),
            0,
        )

    def test_partially_uncosted_spoilage_rolls_back_stock_layers_and_records(self):
        stock = Stock.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            quantity=Decimal("10.000"),
        )
        layer = StockCostLayer.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            quantity_received=Decimal("1.000"),
            quantity_remaining=Decimal("1.000"),
            unit_cost=Decimal("5.0000"),
        )

        response = self.client.post(
            reverse("kitchen_spoilage"),
            self.spoilage_payload(quantity="2.000"),
        )

        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        layer.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("10.000"))
        self.assertEqual(layer.quantity_remaining, Decimal("1.000"))
        self.assertEqual(KitchenSpoilageRecord.objects.count(), 0)
        self.assertEqual(
            StockMovement.objects.filter(reference__startswith="SPOILAGE-").count(),
            0,
        )
        self.assertEqual(
            JournalEntry.objects.filter(reference__startswith="SPOILAGE-").count(),
            0,
        )

    def test_insufficient_stock_creates_no_record_movement_or_journal(self):
        stock = self.add_stock(quantity="2.000")
        response = self.client.post(
            reverse("kitchen_spoilage"), self.spoilage_payload(quantity="3.000"),
        )

        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("2.000"))
        self.assertEqual(KitchenSpoilageRecord.objects.count(), 0)
        self.assertEqual(StockMovement.objects.filter(reference__startswith="SPOILAGE-").count(), 0)
        self.assertEqual(JournalEntry.objects.filter(reference__startswith="SPOILAGE-").count(), 0)

    def test_zero_cost_spoilage_deducts_stock_without_creating_zero_value_journal(self):
        stock = self.add_stock(unit_cost="0.0000")
        response = self.client.post(
            reverse("kitchen_spoilage"), self.spoilage_payload(quantity="1.000"),
        )

        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("9.000"))
        record = KitchenSpoilageRecord.objects.get()
        self.assertEqual(record.cost_amount, Decimal("0.00"))
        self.assertFalse(JournalEntry.objects.filter(reference=f"SPOILAGE-{record.pk}").exists())

    def test_kitchen_user_cannot_submit_product_from_another_hotel(self):
        self.add_stock()
        response = self.client.post(
            reverse("kitchen_spoilage"),
            self.spoilage_payload(product=self.other_ingredient),
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(KitchenSpoilageRecord.objects.count(), 0)
        stock = Stock.objects.get(product=self.ingredient, department=self.kitchen)
        self.assertEqual(stock.quantity, Decimal("10.000"))

    def test_kitchen_user_cannot_review_spoilage(self):
        self.add_stock()
        self.client.post(reverse("kitchen_spoilage"), self.spoilage_payload())
        record = KitchenSpoilageRecord.objects.get()

        response = self.client.post(
            reverse("kitchen_spoilage_review", args=[record.pk]),
            {"review_note": "Not authorized"},
        )

        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.review_status, "PENDING")
        self.assertIsNone(record.reviewed_by)

    def test_kitchen_head_can_review_spoilage_they_personally_recorded(self):
        self.add_stock()
        self.client.force_login(self.kitchen_head)
        self.client.post(
            reverse("kitchen_spoilage"),
            self.spoilage_payload(quantity="1.000"),
        )
        record = KitchenSpoilageRecord.objects.get()
        self.assertEqual(record.recorded_by, self.kitchen_head)
        self.assertEqual(record.review_status, "PENDING")

        response = self.client.post(
            reverse("kitchen_spoilage_review", args=[record.pk]),
            {"review_note": "Kitchen Head verified the spoilage."},
        )

        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.review_status, "REVIEWED")
        self.assertEqual(record.reviewed_by, self.kitchen_head)
        self.assertEqual(record.review_note, "Kitchen Head verified the spoilage.")

    def test_kitchen_head_cannot_review_spoilage_from_another_kitchen(self):
        self.add_stock()
        record = KitchenSpoilageRecord.objects.create(
            product=self.ingredient, department=self.kitchen,
            quantity=Decimal("1.000"), reason_code="SPOILED",
            recorded_by=self.kitchen_user,
        )
        self.client.force_login(self.other_kitchen_head)

        response = self.client.post(
            reverse("kitchen_spoilage_review", args=[record.pk]),
            {"review_note": "Cross-kitchen attempt"},
        )

        self.assertEqual(response.status_code, 404)
        record.refresh_from_db()
        self.assertEqual(record.review_status, "PENDING")
        self.assertIsNone(record.reviewed_by)

    def test_manager_can_open_spoilage_review_register_but_cannot_log_spoilage(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_spoilage"))
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            reverse("kitchen_spoilage"),
            self.spoilage_payload(quantity="1.000"),
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(KitchenSpoilageRecord.objects.count(), 0)

    def test_manager_can_review_once_and_existing_review_cannot_be_overwritten(self):
        self.add_stock()
        self.client.post(reverse("kitchen_spoilage"), self.spoilage_payload())
        record = KitchenSpoilageRecord.objects.get()
        self.client.force_login(self.manager)

        first_response = self.client.post(
            reverse("kitchen_spoilage_review", args=[record.pk]),
            {"review_note": "Checked against kitchen log"},
        )
        self.assertEqual(first_response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.review_status, "REVIEWED")
        self.assertEqual(record.reviewed_by, self.manager)
        self.assertEqual(record.review_note, "Checked against kitchen log")
        reviewed_at = record.reviewed_at

        second_response = self.client.post(
            reverse("kitchen_spoilage_review", args=[record.pk]),
            {"review_note": "Attempt to overwrite"},
        )
        self.assertEqual(second_response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.review_note, "Checked against kitchen log")
        self.assertEqual(record.reviewed_at, reviewed_at)

    def test_manager_cannot_review_spoilage_from_another_hotel(self):
        self.add_stock()
        record = KitchenSpoilageRecord.objects.create(
            product=self.other_ingredient, department=self.other_kitchen,
            quantity=Decimal("1.000"), reason_code="SPOILED",
            recorded_by=self.kitchen_user,
        )
        self.client.force_login(self.manager)

        response = self.client.post(
            reverse("kitchen_spoilage_review", args=[record.pk]),
            {"review_note": "Cross-hotel attempt"},
        )

        self.assertEqual(response.status_code, 404)
        record.refresh_from_db()
        self.assertEqual(record.review_status, "PENDING")
        self.assertIsNone(record.reviewed_by)


    def test_prepared_food_spoilage_credits_finished_goods_inventory(self):
        stock = self.add_stock(
            product=self.finished_food, quantity="4.000", unit_cost="12.5000",
        )
        response = self.client.post(
            reverse("kitchen_spoilage"),
            self.spoilage_payload(product=self.finished_food, quantity="1.000"),
        )

        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal("3.000"))
        record = KitchenSpoilageRecord.objects.get()
        self.assertEqual(record.cost_amount, Decimal("12.50"))
        journal = JournalEntry.objects.get(reference=f"SPOILAGE-{record.pk}")
        lines = list(journal.lines.select_related("account"))
        self.assertEqual(len(lines), 2)
        credit_line = next(line for line in lines if line.credit > 0)
        self.assertEqual(credit_line.account.system_key, "finished_goods_inventory")
        self.assertEqual(credit_line.credit, Decimal("12.50"))



class KitchenManagementReportAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Management Reports Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Management Reports Hotel",
        )
        cls.other_organization = Organization.objects.create(name="Other Management Org")
        cls.other_hotel = Hotel.objects.create(
            organization=cls.other_organization,
            name="Other Management Hotel",
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel,
            code="KMR",
            name="Management Reports Kitchen",
            department_type="KITCHEN",
        )
        cls.manager = User.objects.create_user(
            username="management_report_manager",
            password="test-password",
            role="MANAGER",
            hotel=cls.hotel,
        )
        cls.director = User.objects.create_user(
            username="management_report_director",
            password="test-password",
            role="DIRECTOR",
            organization=cls.organization,
        )
        cls.admin = User.objects.create_user(
            username="management_report_admin",
            password="test-password",
            role="ADMIN",
            hotel=cls.hotel,
        )
        cls.kitchen_head = User.objects.create_user(
            username="management_report_head",
            password="test-password",
            role="KITCHEN",
            hotel=cls.hotel,
            department=cls.kitchen,
            is_department_head=True,
        )

    def test_manager_can_open_management_report(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_management_report"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kitchen Management Reports")
        self.assertContains(response, "Food sales revenue")
        self.assertContains(response, "Production batch profitability")
        self.assertContains(response, "Open Batch Profitability Report")
        self.assertNotIn("batch_rows", response.context)

    def test_batch_profitability_report_is_management_only_and_hotel_scoped(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_batch_profitability_report"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Production Batch Profitability")
        self.assertEqual(response.context["batch_count"], 0)

        self.client.force_login(self.kitchen_head)
        denied = self.client.get(reverse("kitchen_batch_profitability_report"))
        self.assertEqual(denied.status_code, 403)

        self.client.force_login(self.director)
        denied_hotel = self.client.get(
            reverse("kitchen_batch_profitability_report"),
            {"hotel": self.other_hotel.pk},
        )
        self.assertEqual(denied_hotel.status_code, 403)

    def test_director_sees_kitchen_reports_but_not_operational_ingredient_requests_link(self):
        self.client.force_login(self.director)
        response = self.client.get(reverse("kitchen_management_report"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kitchen Reports")
        self.assertContains(response, "Management Overview")
        self.assertContains(response, "Purchasing & Fulfilment", html=False)
        self.assertNotContains(response, "manager_ingredient_requests")

    def test_open_request_from_hotel_assigned_user_is_counted_without_department(self):
        IngredientRestockRequest.objects.create(
            requested_by=self.manager,
            status="PENDING",
        )
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_management_report"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["pending_requests"], 1)

    def test_batch_profitability_reconciles_fifo_sales_spoilage_and_remaining_stock(self):
        restaurant = Department.objects.create(
            hotel=self.hotel,
            code="RPT",
            name="Management Reports Restaurant",
            department_type="RESTAURANT",
        )
        raw_product = Product.objects.create(
            hotel=self.hotel,
            name="Batch Test Flour",
            sku="BATCH-TEST-FLOUR",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("10.00"),
        )
        food_product = Product.objects.create(
            hotel=self.hotel,
            name="Batch Test Bread",
            sku="BATCH-TEST-BREAD",
            product_type="FOOD",
            base_unit="unit",
            cost_price=Decimal("0.00"),
        )
        recipe = Recipe.objects.create(
            name="Batch Test Bread Recipe",
            product=food_product,
        )
        batch = ProductionBatch.objects.create(
            recipe=recipe,
            quantity_produced=10,
            produced_by=self.kitchen_head,
            is_executed=True,
        )

        # The production movement records the actual FIFO ingredient cost.
        raw_layer = StockCostLayer.objects.create(
            product=raw_product,
            department=self.kitchen,
            quantity_received=Decimal("10.000"),
            quantity_remaining=Decimal("0.000"),
            unit_cost=Decimal("10.0000"),
        )
        production_movement = StockMovement.objects.create(
            product=raw_product,
            from_department=self.kitchen,
            quantity=Decimal("10.000"),
            movement_type="OUT",
            created_by=self.kitchen_head,
            reference=f"PROD-{batch.pk}",
        )
        StockMovementCostAllocation.objects.create(
            movement=production_movement,
            cost_layer=raw_layer,
            quantity=Decimal("10.000"),
            unit_cost=Decimal("10.0000"),
            total_cost=Decimal("100.00"),
        )

        # Finished output layer: 4 sold, 2 spoiled, 4 still on hand.
        finished_layer = StockCostLayer.objects.create(
            product=food_product,
            department=self.kitchen,
            source_reference=f"PROD-{batch.pk}",
            quantity_received=Decimal("10.000"),
            quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("10.0000"),
        )
        menu_item = MenuItem.objects.create(
            name="Batch Test Bread",
            product=food_product,
            price=Decimal("25.00"),
            category="FOOD",
        )
        folio = Folio.objects.create(
            hotel=self.hotel,
            folio_type="WALKIN",
        )
        order = POSOrder.objects.create(
            department=restaurant,
            created_by=self.manager,
            folio=folio,
            status="CHARGED",
            total_amount=Decimal("100.00"),
        )
        POSOrderItem.objects.create(
            order=order,
            menu_item=menu_item,
            quantity=4,
            price=Decimal("25.00"),
            cost_at_sale=Decimal("10.000000"),
        )
        # Exercise the real FIFO consumer rather than inserting allocations
        # by hand. This must reduce both the physical stock and the batch layer.
        Stock.objects.create(
            product=food_product,
            department=self.kitchen,
            quantity=Decimal("10.000"),
        )
        sale_result = stock_out(
            product=food_product,
            department=self.kitchen,
            quantity=Decimal("4.000"),
            user=self.manager,
            reference=f"POS-{order.pk}",
        )
        sale_movement = sale_result["movement"]
        self.assertEqual(sale_result["total_cost"], Decimal("40.00"))
        self.assertEqual(
            list(sale_movement.cost_allocations.values_list("quantity", flat=True)),
            [Decimal("4.000")],
        )

        spoilage_result = stock_out(
            product=food_product,
            department=self.kitchen,
            quantity=Decimal("2.000"),
            user=self.manager,
            reference="SPOILAGE-BATCH-TEST",
        )
        spoilage_movement = spoilage_result["movement"]
        self.assertEqual(spoilage_result["total_cost"], Decimal("20.00"))
        KitchenSpoilageRecord.objects.create(
            product=food_product,
            department=self.kitchen,
            quantity=Decimal("2.000"),
            reason_code="SPOILED",
            notes="Batch profitability regression fixture",
            recorded_by=self.manager,
            stock_movement=spoilage_movement,
            cost_amount=Decimal("20.00"),
        )

        self.assertEqual(
            Stock.objects.get(product=food_product, department=self.kitchen).quantity,
            Decimal("4.000"),
        )
        finished_layer.refresh_from_db()
        self.assertEqual(finished_layer.quantity_remaining, Decimal("4.000"))

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("kitchen_batch_profitability_report"),
            {"from": "2026-01-01", "to": "2026-12-31"},
        )

        self.assertEqual(response.status_code, 200)
        rows = response.context["batch_rows"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["batch_id"], batch.pk)
        self.assertEqual(row["quantity_produced"], 10)
        self.assertEqual(row["production_cost"], Decimal("100.00"))
        self.assertEqual(row["quantity_sold"], Decimal("4.000"))
        self.assertEqual(row["sales_revenue"], Decimal("100.00"))
        self.assertEqual(row["sales_cogs"], Decimal("40.00"))
        self.assertEqual(row["gross_profit"], Decimal("60.00"))
        self.assertEqual(row["quantity_spoiled"], Decimal("2.000"))
        self.assertEqual(row["spoilage_cost"], Decimal("20.00"))
        self.assertEqual(row["remaining_quantity"], Decimal("4.000"))
        self.assertEqual(row["remaining_value"], Decimal("40.00"))
        self.assertEqual(row["reconciliation_gap"], Decimal("0.000"))

    def test_batch_profitability_attributes_sales_to_oldest_fifo_batch_first(self):
        restaurant = Department.objects.create(
            hotel=self.hotel,
            code="RPF",
            name="FIFO Report Restaurant",
            department_type="RESTAURANT",
        )
        food_product = Product.objects.create(
            hotel=self.hotel,
            name="FIFO Test Rice Bowl",
            sku="FIFO-TEST-RICE-BOWL",
            product_type="FOOD",
            base_unit="unit",
            cost_price=Decimal("0.00"),
        )
        recipe = Recipe.objects.create(
            name="FIFO Test Rice Bowl Recipe",
            product=food_product,
        )
        first_batch = ProductionBatch.objects.create(
            recipe=recipe,
            quantity_produced=5,
            produced_by=self.kitchen_head,
            is_executed=True,
        )
        second_batch = ProductionBatch.objects.create(
            recipe=recipe,
            quantity_produced=5,
            produced_by=self.kitchen_head,
            is_executed=True,
        )

        # Each batch has its own actual ingredient-cost movement and finished
        # goods layer. The first layer is received before the second.
        for batch, cost in (
            (first_batch, Decimal("50.00")),
            (second_batch, Decimal("70.00")),
        ):
            ingredient = Product.objects.create(
                hotel=self.hotel,
                name=f"Ingredient for batch {batch.pk}",
                sku=f"FIFO-ING-{batch.pk}",
                product_type="RAW",
                base_unit="kg",
                cost_price=cost / Decimal("5.000"),
            )
            ingredient_layer = StockCostLayer.objects.create(
                product=ingredient,
                department=self.kitchen,
                quantity_received=Decimal("5.000"),
                quantity_remaining=Decimal("0.000"),
                unit_cost=cost / Decimal("5.000"),
            )
            production_movement = StockMovement.objects.create(
                product=ingredient,
                from_department=self.kitchen,
                quantity=Decimal("5.000"),
                movement_type="OUT",
                created_by=self.kitchen_head,
                reference=f"PROD-{batch.pk}",
            )
            StockMovementCostAllocation.objects.create(
                movement=production_movement,
                cost_layer=ingredient_layer,
                quantity=Decimal("5.000"),
                unit_cost=cost / Decimal("5.000"),
                total_cost=cost,
            )
            StockCostLayer.objects.create(
                product=food_product,
                department=self.kitchen,
                source_reference=f"PROD-{batch.pk}",
                quantity_received=Decimal("5.000"),
                quantity_remaining=Decimal("5.000"),
                unit_cost=cost / Decimal("5.000"),
            )

        menu_item = MenuItem.objects.create(
            name="FIFO Test Rice Bowl",
            product=food_product,
            price=Decimal("25.00"),
            category="FOOD",
        )
        folio = Folio.objects.create(hotel=self.hotel, folio_type="WALKIN")
        order = POSOrder.objects.create(
            department=restaurant,
            created_by=self.manager,
            folio=folio,
            status="CHARGED",
            total_amount=Decimal("175.00"),
        )
        POSOrderItem.objects.create(
            order=order,
            menu_item=menu_item,
            quantity=7,
            price=Decimal("25.00"),
            cost_at_sale=Decimal("10.000000"),
        )
        Stock.objects.create(
            product=food_product,
            department=self.kitchen,
            quantity=Decimal("10.000"),
        )
        sale_result = stock_out(
            product=food_product,
            department=self.kitchen,
            quantity=Decimal("7.000"),
            user=self.manager,
            reference=f"POS-{order.pk}",
        )
        self.assertEqual(sale_result["total_cost"], Decimal("78.00"))
        self.assertEqual(
            list(
                sale_result["movement"].cost_allocations.order_by("id").values_list(
                    "cost_layer__source_reference", "quantity", "total_cost"
                )
            ),
            [
                (f"PROD-{first_batch.pk}", Decimal("5.000"), Decimal("50.00")),
                (f"PROD-{second_batch.pk}", Decimal("2.000"), Decimal("28.00")),
            ],
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("kitchen_batch_profitability_report"),
            {"from": "2026-01-01", "to": "2026-12-31"},
        )

        self.assertEqual(response.status_code, 200)
        rows = {
            row["batch_id"]: row
            for row in response.context["batch_rows"]
        }
        first = rows[first_batch.pk]
        second = rows[second_batch.pk]
        self.assertEqual(first["quantity_sold"], Decimal("5.000"))
        self.assertEqual(first["sales_revenue"], Decimal("125.00"))
        self.assertEqual(first["sales_cogs"], Decimal("50.00"))
        self.assertEqual(first["gross_profit"], Decimal("75.00"))
        self.assertEqual(first["remaining_quantity"], Decimal("0.000"))
        self.assertEqual(first["reconciliation_gap"], Decimal("0.000"))
        self.assertEqual(second["quantity_sold"], Decimal("2.000"))
        self.assertEqual(second["sales_revenue"], Decimal("50.00"))
        self.assertEqual(second["sales_cogs"], Decimal("28.00"))
        self.assertEqual(second["gross_profit"], Decimal("22.00"))
        self.assertEqual(second["remaining_quantity"], Decimal("3.000"))
        self.assertEqual(second["remaining_value"], Decimal("42.00"))
        self.assertEqual(second["reconciliation_gap"], Decimal("0.000"))

    def test_batch_without_identifiable_finished_layer_is_marked_unattributed(self):
        food_product = Product.objects.create(
            hotel=self.hotel,
            name="Legacy Unattributed Food",
            sku="LEGACY-UNATTRIBUTED-FOOD",
            product_type="FOOD",
            base_unit="unit",
            cost_price=Decimal("0.00"),
        )
        recipe = Recipe.objects.create(
            name="Legacy Unattributed Recipe",
            product=food_product,
        )
        batch = ProductionBatch.objects.create(
            recipe=recipe,
            quantity_produced=10,
            produced_by=self.kitchen_head,
            is_executed=True,
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("kitchen_batch_profitability_report"),
            {"from": "2026-01-01", "to": "2026-12-31"},
        )

        self.assertEqual(response.status_code, 200)
        row = next(
            row for row in response.context["batch_rows"]
            if row["batch_id"] == batch.pk
        )
        self.assertEqual(row["traceability_status"], "UNATTRIBUTED")
        self.assertIsNone(row["reconciliation_gap"])
        self.assertContains(response, "Unattributed legacy")

    def test_production_detail_shows_fifo_cost_and_recipe_variance_analysis(self):
        ingredient = Product.objects.create(
            hotel=self.hotel,
            name="Detail Report Rice",
            sku="DETAIL-REPORT-RICE",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("100.00"),
        )
        food = Product.objects.create(
            hotel=self.hotel,
            name="Detail Report Meal",
            sku="DETAIL-REPORT-MEAL",
            product_type="FOOD",
            base_unit="portion",
        )
        recipe = Recipe.objects.create(name="Detail Report Recipe", product=food)
        RecipeItem.objects.create(
            recipe=recipe,
            ingredient=ingredient,
            quantity=Decimal("1.000"),
        )
        batch = ProductionBatch.objects.create(
            recipe=recipe,
            quantity_produced=2,
            produced_by=self.kitchen_head,
            is_executed=True,
        )
        ProductionIngredientUsage.objects.create(
            production=batch,
            ingredient=ingredient,
            expected_quantity=Decimal("2.000"),
            actual_quantity=Decimal("2.500"),
            variance=Decimal("0.500"),
            variance_reason="Extra liquid absorption",
        )
        layer = StockCostLayer.objects.create(
            product=ingredient,
            department=self.kitchen,
            quantity_received=Decimal("5.000"),
            quantity_remaining=Decimal("2.500"),
            unit_cost=Decimal("100.0000"),
        )
        movement = StockMovement.objects.create(
            product=ingredient,
            from_department=self.kitchen,
            quantity=Decimal("2.500"),
            movement_type="OUT",
            created_by=self.kitchen_head,
            reference=f"PROD-{batch.pk}",
        )
        StockMovementCostAllocation.objects.create(
            movement=movement,
            cost_layer=layer,
            quantity=Decimal("2.500"),
            unit_cost=Decimal("100.0000"),
            total_cost=Decimal("250.00"),
        )

        second_ingredient = Product.objects.create(
            hotel=self.hotel,
            name="Detail Report Oil",
            sku="DETAIL-REPORT-OIL",
            product_type="RAW",
            base_unit="litre",
            cost_price=Decimal("50.00"),
        )
        RecipeItem.objects.create(
            recipe=recipe,
            ingredient=second_ingredient,
            quantity=Decimal("0.500"),
        )
        ProductionIngredientUsage.objects.create(
            production=batch,
            ingredient=second_ingredient,
            expected_quantity=Decimal("1.000"),
            actual_quantity=Decimal("1.000"),
            variance=Decimal("0.000"),
        )
        second_layer = StockCostLayer.objects.create(
            product=second_ingredient,
            department=self.kitchen,
            quantity_received=Decimal("2.000"),
            quantity_remaining=Decimal("1.000"),
            unit_cost=Decimal("50.0000"),
        )
        second_movement = StockMovement.objects.create(
            product=second_ingredient,
            from_department=self.kitchen,
            quantity=Decimal("1.000"),
            movement_type="OUT",
            created_by=self.kitchen_head,
            reference=f"PROD-{batch.pk}",
        )
        StockMovementCostAllocation.objects.create(
            movement=second_movement,
            cost_layer=second_layer,
            quantity=Decimal("1.000"),
            unit_cost=Decimal("50.0000"),
            total_cost=Decimal("50.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_production_detail", args=[batch.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["production_cost"], Decimal("300.00"))
        self.assertEqual(response.context["cost_per_portion"], Decimal("150.00"))
        self.assertEqual(response.context["variance_cost_estimate"], Decimal("50.000"))
        self.assertEqual(len(response.context["ingredient_cost_rows"]), 2)
        row = next(
            item
            for item in response.context["ingredient_cost_rows"]
            if item["usage"].ingredient_id == ingredient.pk
        )
        self.assertEqual(row["fifo_cost"], Decimal("250.00"))
        self.assertEqual(row["costed_quantity"], Decimal("2.500"))
        self.assertEqual(row["estimated_variance_cost"], Decimal("50.000"))

        oil_row = next(
            item
            for item in response.context["ingredient_cost_rows"]
            if item["usage"].ingredient_id == second_ingredient.pk
        )
        self.assertEqual(oil_row["fifo_cost"], Decimal("50.00"))
        self.assertEqual(oil_row["costed_quantity"], Decimal("1.000"))
        self.assertContains(response, "Ingredient Cost")
        self.assertContains(response, "Extra liquid absorption")

    def test_manager_cannot_open_production_detail_from_another_hotel(self):
        other_food = Product.objects.create(
            hotel=self.other_hotel,
            name="Other Hotel Food",
            sku="OTHER-HOTEL-DETAIL-FOOD",
            product_type="FOOD",
            base_unit="portion",
        )
        other_recipe = Recipe.objects.create(
            name="Other Hotel Detail Recipe",
            product=other_food,
        )
        other_kitchen = Department.objects.create(
            hotel=self.other_hotel,
            code="OKD",
            name="Other Hotel Detail Kitchen",
            department_type="KITCHEN",
        )
        other_producer = User.objects.create_user(
            username="other_hotel_detail_producer",
            password="test-password",
            role="KITCHEN",
            hotel=self.other_hotel,
            department=other_kitchen,
        )
        batch = ProductionBatch.objects.create(
            recipe=other_recipe,
            quantity_produced=1,
            produced_by=other_producer,
            is_executed=True,
        )
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_production_detail", args=[batch.pk]))
        self.assertEqual(response.status_code, 404)

    def test_management_users_cannot_open_kitchen_production_history(self):
        for user in (self.manager, self.director, self.admin):
            self.client.force_login(user)
            response = self.client.get(reverse("kitchen_production_history"))
            self.assertEqual(response.status_code, 403)

    def test_kitchen_staff_can_open_operational_production_history(self):
        self.client.force_login(self.kitchen_head)
        response = self.client.get(reverse("kitchen_production_history"))
        self.assertEqual(response.status_code, 200)

    def test_kitchen_head_can_open_own_production_history(self):
        self.client.force_login(self.kitchen_head)
        response = self.client.get(reverse("kitchen_production_history"))
        self.assertEqual(response.status_code, 200)

    def test_management_users_can_open_separate_production_variance_approval_queue(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("production_override_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "kitchen/production/override_queue.html")

    def test_kitchen_head_cannot_open_management_report(self):
        self.client.force_login(self.kitchen_head)
        response = self.client.get(reverse("kitchen_management_report"))
        self.assertEqual(response.status_code, 403)

    def test_manager_cannot_select_another_hotel(self):
        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("kitchen_management_report"),
            {"hotel": self.other_hotel.pk},
        )
        self.assertEqual(response.status_code, 403)

    def test_director_sees_only_hotels_in_their_organization(self):
        self.client.force_login(self.director)
        response = self.client.get(reverse("kitchen_management_report"))
        self.assertEqual(response.status_code, 200)
        accessible_hotels = list(response.context["hotels"])
        self.assertIn(self.hotel, accessible_hotels)
        self.assertNotIn(self.other_hotel, accessible_hotels)
        # The authorized scope should be visible even when only one hotel
        # is available, without exposing hotels from another organization.
        self.assertContains(response, self.hotel.name)
        self.assertNotContains(response, self.other_hotel.name)

    def test_management_overview_renders_daily_trend_series_with_selected_hotel_scope(self):
        self.client.force_login(self.director)
        response = self.client.get(
            reverse("kitchen_management_report"),
            {"from": "2026-10-01", "to": "2026-10-14"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["trend_rows"]), 14)
        self.assertContains(response, "Daily trends")
        self.assertContains(response, "Food sales")
        self.assertContains(response, "Production output")
        self.assertContains(response, "Spoilage cost")
        self.assertNotContains(response, self.other_hotel.name)

    def test_spoilage_report_shows_audit_fields_and_only_authorized_hotel_records(self):
        own_product = Product.objects.create(
            hotel=self.hotel,
            name="Report Test Chicken",
            sku="RPT-CHICKEN",
            base_unit="kg",
            product_type="RAW",
        )
        own_record = KitchenSpoilageRecord.objects.create(
            product=own_product,
            department=self.kitchen,
            quantity=Decimal("2.500"),
            reason_code="SPOILED",
            notes="Temperature issue",
            recorded_by=self.manager,
            cost_amount=Decimal("1250.00"),
            review_status="REVIEWED",
            reviewed_by=self.director,
        )

        other_kitchen = Department.objects.create(
            hotel=self.other_hotel,
            code="OTHK",
            name="Other Hotel Kitchen",
            department_type="KITCHEN",
        )
        other_product = Product.objects.create(
            hotel=self.other_hotel,
            name="Other Hotel Spoilage Product",
            sku="OTHER-SPOIL",
            base_unit="kg",
            product_type="RAW",
        )
        KitchenSpoilageRecord.objects.create(
            product=other_product,
            department=other_kitchen,
            quantity=Decimal("9.000"),
            reason_code="EXPIRED",
            cost_amount=Decimal("9999.00"),
        )

        self.client.force_login(self.director)
        response = self.client.get(reverse("kitchen_spoilage_report"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kitchen Spoilage Report")
        self.assertContains(response, "Report Test Chicken")
        self.assertContains(response, "Temperature issue")
        self.assertContains(response, self.manager.username)
        self.assertContains(response, self.director.username)
        self.assertContains(response, "1250.00")
        self.assertNotContains(response, "Other Hotel Spoilage Product")
        self.assertEqual(list(response.context["records"]), [own_record])

    def test_spoilage_report_builds_monthly_and_weekly_cost_comparisons(self):
        product = Product.objects.create(
            hotel=self.hotel,
            name="Comparison Test Rice",
            sku="SPOIL-COMP-RICE",
            base_unit="kg",
            product_type="RAW",
        )
        for recorded, cost in (
            (datetime(2026, 10, 5, 10, 0), "100.00"),
            (datetime(2026, 10, 12, 10, 0), "50.00"),
            (datetime(2026, 11, 3, 10, 0), "200.00"),
        ):
            KitchenSpoilageRecord.objects.create(
                product=product,
                department=self.kitchen,
                quantity=Decimal("1.000"),
                reason_code="SPOILED",
                cost_amount=Decimal(cost),
                recorded_at=timezone.make_aware(recorded),
            )

        self.client.force_login(self.director)
        response = self.client.get(
            reverse("kitchen_spoilage_report"),
            {"from": "2026-10-01", "to": "2026-11-30"},
        )

        self.assertEqual(response.status_code, 200)
        monthly = response.context["monthly_spoilage_rows"]
        weekly = response.context["weekly_spoilage_rows"]
        self.assertEqual([row["cost"] for row in monthly], [
            Decimal("150.00"), Decimal("200.00")
        ])
        self.assertEqual([row["record_count"] for row in monthly], [2, 1])
        self.assertEqual([row["cost"] for row in weekly], [
            Decimal("100.00"), Decimal("50.00"), Decimal("200.00")
        ])
        self.assertContains(response, "Month-to-month spoilage cost")
        self.assertContains(response, "Week-to-week spoilage cost")

    def test_spoilage_report_rejects_hotel_outside_director_scope(self):
        self.client.force_login(self.director)
        response = self.client.get(
            reverse("kitchen_spoilage_report"),
            {"hotel": self.other_hotel.pk},
        )
        self.assertEqual(response.status_code, 403)


    def test_inventory_product_drilldown_shows_fifo_layers_and_movements(self):
        product = Product.objects.create(
            hotel=self.hotel, name="Drilldown Rice", sku="DRILL-RICE",
            product_type="RAW", base_unit="kg",
        )
        Stock.objects.create(product=product, department=self.kitchen, quantity=Decimal("4.000"))
        layer = StockCostLayer.objects.create(
            product=product, department=self.kitchen,
            quantity_received=Decimal("5.000"), quantity_remaining=Decimal("4.000"),
            unit_cost=Decimal("12.5000"), source_reference="OPENING-DRILL",
        )
        movement = StockMovement.objects.create(
            product=product, to_department=self.kitchen, quantity=Decimal("5.000"),
            movement_type="IN", created_by=self.manager, reference="DRILL-RECEIPT",
        )
        StockMovementCostAllocation.objects.create(
            movement=movement, cost_layer=layer, quantity=Decimal("5.000"),
            unit_cost=Decimal("12.5000"), total_cost=Decimal("62.50"),
        )
        self.client.force_login(self.director)
        response = self.client.get(reverse(
            "kitchen_inventory_product_detail", args=[product.pk, self.kitchen.pk]
        ))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["physical_quantity"], Decimal("4.000"))
        self.assertEqual(response.context["layer_quantity"], Decimal("4.000"))
        self.assertEqual(response.context["fifo_value"], Decimal("50.000000"))
        self.assertContains(response, "OPENING-DRILL")
        self.assertContains(response, "DRILL-RECEIPT")

    def test_inventory_product_drilldown_cannot_cross_hotel_scope(self):
        product = Product.objects.create(
            hotel=self.other_hotel, name="Foreign Drilldown Rice",
            sku="FOREIGN-DRILL-RICE", product_type="RAW", base_unit="kg",
        )
        foreign_kitchen = Department.objects.create(
            hotel=self.other_hotel, code="FDK", name="Foreign Kitchen",
            department_type="KITCHEN",
        )
        self.client.force_login(self.director)
        response = self.client.get(reverse(
            "kitchen_inventory_product_detail", args=[product.pk, foreign_kitchen.pk]
        ))
        self.assertEqual(response.status_code, 404)

    def test_kitchen_inventory_report_uses_fifo_layers_and_flags_quantity_gap(self):
        product = Product.objects.create(
            hotel=self.hotel,
            name="Inventory Report Rice",
            sku="INV-REPORT-RICE",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("999.00"),
            reorder_level=5,
        )
        stock = Stock.objects.create(
            product=product,
            department=self.kitchen,
            quantity=Decimal("5.000"),
            reorder_level=5,
        )
        first_layer = StockCostLayer.objects.create(
            product=product,
            department=self.kitchen,
            quantity_received=Decimal("2.000"),
            quantity_remaining=Decimal("2.000"),
            unit_cost=Decimal("10.0000"),
        )
        second_layer = StockCostLayer.objects.create(
            product=product,
            department=self.kitchen,
            quantity_received=Decimal("1.000"),
            quantity_remaining=Decimal("1.000"),
            unit_cost=Decimal("20.0000"),
        )
        movement = StockMovement.objects.create(
            product=product,
            from_department=self.kitchen,
            quantity=Decimal("1.000"),
            movement_type="OUT",
            created_by=self.manager,
            reference="INV-REPORT-ISSUE",
        )
        StockMovementCostAllocation.objects.create(
            movement=movement,
            cost_layer=first_layer,
            quantity=Decimal("1.000"),
            unit_cost=Decimal("10.0000"),
            total_cost=Decimal("10.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_inventory_report"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kitchen Inventory Report")
        self.assertEqual(response.context["total_products"], 1)
        self.assertEqual(response.context["total_physical_quantity"], Decimal("5.000"))
        self.assertEqual(response.context["total_layer_quantity"], Decimal("3.000"))
        self.assertEqual(response.context["total_fifo_value"], Decimal("40.00"))
        self.assertEqual(response.context["raw_fifo_value"], Decimal("40.00"))
        self.assertEqual(response.context["food_fifo_value"], Decimal("0.00"))
        self.assertEqual(response.context["raw_unvalued_quantity"], Decimal("2.000"))
        self.assertEqual(response.context["food_unvalued_quantity"], Decimal("0.000"))
        self.assertEqual(response.context["unvalued_quantity"], Decimal("2.000"))
        self.assertEqual(response.context["low_stock_count"], 1)
        self.assertEqual(response.context["discrepancy_count"], 1)
        row = response.context["inventory_rows"][0]
        self.assertEqual(row["physical_quantity"], stock.quantity)
        self.assertEqual(row["fifo_value"], Decimal("40.000000"))
        self.assertEqual(row["reconciliation_status"], "MISSING_LAYERS")
        self.assertEqual(response.context["movement_count"], 1)
        self.assertEqual(response.context["movement_rows"][0]["fifo_cost"], Decimal("10.00"))

    def test_kitchen_inventory_report_rejects_hotel_outside_director_scope(self):
        self.client.force_login(self.director)
        response = self.client.get(
            reverse("kitchen_inventory_report"),
            {"hotel": self.other_hotel.pk},
        )
        self.assertEqual(response.status_code, 403)

    def test_kitchen_inventory_report_excludes_other_hotel_stock(self):
        other_kitchen = Department.objects.create(
            hotel=self.other_hotel,
            code="OTHINV",
            name="Other Inventory Kitchen",
            department_type="KITCHEN",
        )
        other_product = Product.objects.create(
            hotel=self.other_hotel,
            name="Other Hotel Inventory Rice",
            sku="OTHER-INV-RICE",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("10.00"),
        )
        Stock.objects.create(
            product=other_product,
            department=other_kitchen,
            quantity=Decimal("99.000"),
        )
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_inventory_report"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Other Hotel Inventory Rice")
        self.assertEqual(response.context["inventory_rows"], [])


class KitchenPurchasingReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Purchasing Report Org")
        cls.hotel = Hotel.objects.create(organization=cls.organization, name="Purchasing Report Hotel")
        cls.other_org = Organization.objects.create(name="Other Purchasing Org")
        cls.other_hotel = Hotel.objects.create(organization=cls.other_org, name="Other Purchasing Hotel")
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, code="KPR", name="Purchasing Report Kitchen",
            department_type="KITCHEN",
        )
        cls.manager = User.objects.create_user(
            username="purchasing_report_manager", password="test-password",
            role="MANAGER", hotel=cls.hotel,
        )
        cls.director = User.objects.create_user(
            username="purchasing_report_director", password="test-password",
            role="DIRECTOR", organization=cls.organization,
        )
        cls.kitchen_user = User.objects.create_user(
            username="purchasing_report_kitchen", password="test-password",
            role="KITCHEN", hotel=cls.hotel, department=cls.kitchen,
            is_department_head=True,
        )

    def test_management_user_can_open_purchasing_report(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_purchasing_report"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kitchen Purchasing & Fulfilment")
        self.assertEqual(response.context["request_count"], 0)
        self.assertEqual(response.context["purchase_count"], 0)

    def test_kitchen_staff_cannot_open_management_purchasing_report(self):
        self.client.force_login(self.kitchen_user)
        response = self.client.get(reverse("kitchen_purchasing_report"))
        self.assertNotEqual(response.status_code, 200)

    def test_director_cannot_select_another_organization_hotel(self):
        self.client.force_login(self.director)
        response = self.client.get(
            reverse("kitchen_purchasing_report"),
            {"hotel": self.other_hotel.pk},
        )
        self.assertEqual(response.status_code, 403)

    def test_report_shows_request_store_issue_and_direct_purchase_values(self):
        supplier = Supplier.objects.create(
            hotel=self.hotel, name="Purchasing Report Supplier", is_active=True
        )
        ingredient = Product.objects.create(
            hotel=self.hotel, name="Report Rice", sku="KPR-RICE",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        request_obj = IngredientRestockRequest.objects.create(
            requested_by=self.manager, status="APPROVED"
        )
        store_item = IngredientRestockItem.objects.create(
            request=request_obj, ingredient=ingredient,
            quantity=Decimal("10.000"), source="STORE",
        )
        direct_item = IngredientRestockItem.objects.create(
            request=request_obj, ingredient=ingredient,
            quantity=Decimal("4.000"), source="DIRECT",
        )
        transfer = StockTransfer.objects.create(
            product=ingredient, from_department=self.kitchen,
            to_department=self.kitchen, quantity=Decimal("3.000"),
            created_by=self.manager, ingredient_request_item=store_item,
        )
        StockMovement.objects.create(
            product=ingredient, from_department=self.kitchen,
            to_department=self.kitchen, quantity=Decimal("3.000"),
            movement_type="TRANSFER", created_by=self.manager,
            reference=f"TRANSFER-{transfer.pk}",
        )
        purchase = DirectPurchase.objects.create(
            ingredient_request=request_obj, supplier=supplier,
            requested_by=self.manager, status="PARTIALLY_RECEIVED",
            total_cost=Decimal("40.00"), payment_source="HOTEL_FUNDS",
        )
        DirectPurchaseItem.objects.create(
            purchase=purchase, product=ingredient,
            quantity=Decimal("4.000"), quantity_received=Decimal("2.000"),
            unit_cost=Decimal("10.00"),
        )

        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_purchasing_report"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["store_requested"], Decimal("10.000"))
        self.assertEqual(response.context["store_issued"], Decimal("3.000"))
        self.assertEqual(response.context["store_outstanding"], Decimal("7.000"))
        self.assertEqual(response.context["ordered_value"], Decimal("40.00"))
        self.assertEqual(response.context["received_value"], Decimal("20.000"))
        self.assertEqual(response.context["outstanding_delivery_value"], Decimal("20.000"))

    def test_report_reconciles_supplier_payments_and_staff_reimbursement_separately(self):
        supplier = Supplier.objects.create(
            hotel=self.hotel, name="Financial Audit Supplier", is_active=True
        )
        ingredient = Product.objects.create(
            hotel=self.hotel, name="Financial Audit Oil", sku="KPR-OIL",
            product_type="RAW", base_unit="litre", cost_price=Decimal("15.00"),
        )
        purchase = DirectPurchase.objects.create(
            supplier=supplier,
            requested_by=self.kitchen_user,
            status="PARTIALLY_RECEIVED",
            urgent_purchase=True,
            payment_source="STAFF_FUNDS",
            total_cost=Decimal("150.00"),
        )
        DirectPurchaseItem.objects.create(
            purchase=purchase,
            product=ingredient,
            quantity=Decimal("10.000"),
            quantity_received=Decimal("6.000"),
            unit_cost=Decimal("15.00"),
        )
        cash_account = Account.objects.create(
            hotel=self.hotel,
            code="KPR-CASH",
            name="Purchasing Report Cash",
            account_type="cash",
        )
        SupplierPayment.objects.create(
            hotel=self.hotel,
            supplier=supplier,
            source_type="DIRECT",
            source_id=purchase.pk,
            amount=Decimal("100.00"),
            payment_account=cash_account,
            payment_date="2026-10-20",
            reference="KPR-PAY-001",
            created_by=self.manager,
        )
        StaffReimbursement.objects.create(
            hotel=self.hotel,
            direct_purchase=purchase,
            claimant=self.kitchen_user,
            amount=Decimal("150.00"),
            status="PENDING",
        )

        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("kitchen_purchasing_report"),
            
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["ordered_value"], Decimal("150.000"))
        self.assertEqual(response.context["received_value"], Decimal("90.000"))
        self.assertEqual(response.context["outstanding_delivery_value"], Decimal("60.000"))
        self.assertEqual(response.context["paid_value"], Decimal("100.00"))
        self.assertEqual(response.context["supplier_balance"], Decimal("-10.000"))
        self.assertEqual(response.context["reimbursement_pending"], Decimal("150.00"))
        row = response.context["purchase_rows"][0]
        self.assertEqual(row["payments"].count(), 1)
        self.assertEqual(row["payments"].get().reference, "KPR-PAY-001")
        self.assertEqual(row["reimbursement"].status, "PENDING")



class KitchenRestrictedStockAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Restricted Stock Test Org")
        cls.hotel = Hotel.objects.create(organization=cls.org, name="Restricted Stock Test Hotel")
        cls.department = Department.objects.get(
            hotel=cls.hotel,
            department_type="KITCHEN",
        )
        cls.head = User.objects.create_user(
            username="restricted_head", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.department, is_department_head=True,
        )
        cls.staff = User.objects.create_user(
            username="restricted_staff", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.department, is_department_head=False,
        )
        cls.freezer = KitchenStorageLocation.objects.create(
            department=cls.department, name="Locked Freezer 1", access_level="RESTRICTED",
            created_by=cls.head,
        )
        cls.freezer_two = KitchenStorageLocation.objects.create(
            department=cls.department, name="Locked Freezer 2", access_level="RESTRICTED",
            created_by=cls.head,
        )
        cls.general = KitchenStorageLocation.objects.create(
            department=cls.department, name="General Fridge", access_level="SHARED",
            created_by=cls.head,
        )

    def test_only_head_chef_can_view_restricted_register(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("kitchen_restricted_stock")).status_code, 403)
        self.client.force_login(self.head)
        response = self.client.get(reverse("kitchen_restricted_stock"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Locked Freezer 1")
        self.assertContains(response, "Locked Freezer 2")

    def test_regular_staff_cannot_post_restricted_stock_record(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse("kitchen_restricted_stock"), {
            "record_type": "COUNT",
            "source_location": str(self.freezer.pk),
            "item_name": "Raw fish",
            "quantity": "5",
            "unit": "lb",
            "reason": "Shift count",
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(KitchenRestrictedStockRecord.objects.exists())

    def test_head_chef_can_record_count_without_inventory_movement(self):
        movement_count = StockMovement.objects.count()
        self.client.force_login(self.head)
        response = self.client.post(reverse("kitchen_restricted_stock"), {
            "action": "COUNT",
            "source_location": str(self.freezer.pk),
            "item_name": "Raw fish",
            "quantity": "5.000",
            "unit": "lb",
            "reason": "Opening physical count",
        })
        self.assertEqual(response.status_code, 302)
        record = KitchenRestrictedStockRecord.objects.get()
        self.assertEqual(record.record_type, "COUNT")
        self.assertEqual(record.quantity, Decimal("5.000"))
        self.assertEqual(record.recorded_by, self.head)
        self.assertEqual(StockMovement.objects.count(), movement_count)

    def test_head_chef_moves_general_stock_into_restricted_fifo_ledger(self):
        product = Product.objects.create(
            hotel=self.hotel, name="Raw Fish", sku="RESTRICTED-FISH-001",
            product_type="RAW", base_unit="kg", cost_price=Decimal("20.00"),
        )
        stock = Stock.objects.create(product=product, department=self.department, quantity=Decimal("10.000"))
        source_layer = StockCostLayer.objects.create(
            product=product, department=self.department,
            quantity_received=Decimal("10.000"), quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("20.0000"), source_reference="DP-12-ITEM-3",
        )
        self.client.force_login(self.head)
        response = self.client.post(reverse("kitchen_restricted_stock"), {
            "action": "TO_RESTRICTED", "source_location": str(self.general.pk),
            "destination_location": str(self.freezer.pk), "product": str(product.pk),
            "quantity": "4", "reason": "Reserve for service",
        })
        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        source_layer.refresh_from_db()
        restricted = KitchenRestrictedStockLayer.objects.get(product=product, location=self.freezer)
        self.assertEqual(stock.quantity, Decimal("6.000"))
        self.assertEqual(source_layer.quantity_remaining, Decimal("6.000"))
        self.assertEqual(restricted.quantity_remaining, Decimal("4.000"))
        self.assertEqual(restricted.unit_cost, Decimal("20.0000"))
        self.assertEqual(restricted.source_reference, "DP-12-ITEM-3")
        record = KitchenRestrictedStockRecord.objects.get(record_type="TRANSFER")
        self.assertEqual(record.source_location, self.general)
        self.assertEqual(record.destination_location, self.freezer)

    def test_head_chef_releases_restricted_stock_with_original_fifo_provenance(self):
        product = Product.objects.create(
            hotel=self.hotel, name="Prepared Rice", sku="RESTRICTED-RICE-001",
            product_type="FOOD", base_unit="portion", usage_type="RESALE",
        )
        stock = Stock.objects.create(product=product, department=self.department, quantity=Decimal("0.000"))
        source_layer = StockCostLayer.objects.create(
            product=product, department=self.department,
            quantity_received=Decimal("5.000"), quantity_remaining=Decimal("0.000"),
            unit_cost=Decimal("145.5000"), source_reference="PROD-77",
        )
        KitchenRestrictedStockLayer.objects.create(
            department=self.department, location=self.freezer, product=product,
            source_cost_layer=source_layer, source_reference="PROD-77",
            quantity_received=Decimal("5.000"), quantity_remaining=Decimal("5.000"),
            unit_cost=Decimal("145.5000"),
        )
        self.client.force_login(self.head)
        response = self.client.post(reverse("kitchen_restricted_stock"), {
            "action": "RELEASE", "source_location": str(self.freezer.pk),
            "destination_location": str(self.general.pk), "product": str(product.pk),
            "quantity": "2", "reason": "Release for lunch",
        })
        self.assertEqual(response.status_code, 302)
        stock.refresh_from_db()
        restricted = KitchenRestrictedStockLayer.objects.get(product=product, location=self.freezer)
        restored = StockCostLayer.objects.filter(
            product=product, department=self.department,
            quantity_remaining=Decimal("2.000"),
        ).latest("id")
        self.assertEqual(stock.quantity, Decimal("2.000"))
        self.assertEqual(restricted.quantity_remaining, Decimal("3.000"))
        self.assertEqual(restored.unit_cost, Decimal("145.5000"))
        self.assertEqual(restored.source_reference, "PROD-77")

    def test_prepared_food_can_be_counted_but_foreign_hotel_products_are_rejected(self):
        other_hotel = Hotel.objects.create(
            organization=self.org, name="Other Restricted Stock Hotel",
        )
        food_product = Product.objects.create(
            hotel=self.hotel, name="Prepared Rice", sku="RESTRICTED-FOOD-001",
            product_type="FOOD", base_unit="portion", usage_type="RESALE",
        )
        foreign_raw_product = Product.objects.create(
            hotel=other_hotel, name="Foreign Raw Fish", sku="RESTRICTED-RAW-001",
            product_type="RAW", base_unit="kg",
        )
        self.client.force_login(self.head)
        response = self.client.post(reverse("kitchen_restricted_stock"), {
            "action": "COUNT", "source_location": str(self.freezer.pk),
            "product": str(food_product.pk), "quantity": "2", "reason": "Count check",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(KitchenRestrictedStockRecord.objects.filter(product=food_product).exists())

        response = self.client.post(reverse("kitchen_restricted_stock"), {
            "action": "COUNT", "source_location": str(self.freezer.pk),
            "product": str(foreign_raw_product.pk), "quantity": "2", "reason": "Foreign product",
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(KitchenRestrictedStockRecord.objects.filter(product=foreign_raw_product).exists())

    def test_restricted_register_is_scoped_to_current_kitchen_department(self):
        other_department = Department.objects.create(
            hotel=self.hotel, department_type="KITCHEN",
            code="RST2", name="Other Restricted Kitchen",
        )
        KitchenStorageLocation.objects.create(
            department=other_department, name="Other Hotel Freezer",
            access_level="RESTRICTED", created_by=self.head,
        )
        self.client.force_login(self.head)
        response = self.client.get(reverse("kitchen_restricted_stock"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Other Hotel Freezer")


    def _create_stock_product(self, *, name, sku, general_qty="8.000", restricted_qty="3.000"):
        product = Product.objects.create(
            hotel=self.hotel, name=name, sku=sku, product_type="RAW",
            base_unit="kg", cost_price=Decimal("20.00"),
        )
        product.departments.add(self.department)
        Stock.objects.create(
            product=product, department=self.department,
            quantity=Decimal(general_qty),
        )
        if Decimal(restricted_qty) > 0:
            source_layer = StockCostLayer.objects.create(
                product=product, department=self.department,
                quantity_received=Decimal(restricted_qty),
                quantity_remaining=Decimal("0.000"),
                unit_cost=Decimal("20.0000"),
                source_reference=f"TEST-{sku}",
            )
            KitchenRestrictedStockLayer.objects.create(
                department=self.department, location=self.freezer,
                product=product, source_cost_layer=source_layer,
                source_reference=f"TEST-{sku}",
                quantity_received=Decimal(restricted_qty),
                quantity_remaining=Decimal(restricted_qty),
                unit_cost=Decimal("20.0000"),
            )
        return product

    def test_kitchen_staff_stock_page_shows_general_stock_only(self):
        product = self._create_stock_product(
            name="Shared Raw Fish", sku="STOCK-SHARED-001",
        )
        self.client.force_login(self.staff)
        response = self.client.get(reverse("kitchen_stock"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Shared Raw Fish")
        self.assertContains(response, "8.000")
        self.assertNotContains(response, "3.000")
        self.assertFalse(response.context["is_head"])
        self.assertEqual(response.context["selected_scope"], "GENERAL")

    def test_preparation_required_raw_ingredient_displays_prepared_portions_as_kitchen_stock(self):
        product = Product.objects.create(
            hotel=self.hotel, name="Prepared Egg Stock", sku="STOCK-PREP-EGG-001",
            product_type="RAW", base_unit="Piece", purchase_unit="Crate",
            unit_multiplier=Decimal("30"), requires_preparation=True,
            portion_unit="portion",
        )
        product.departments.add(self.department)
        Stock.objects.create(
            product=product, department=self.department,
            quantity=Decimal("120.000"),
        )
        PreparedIngredientStock.objects.create(
            product=product, department=self.department,
            quantity=Decimal("15.000"),
        )
        self.client.force_login(self.staff)
        response = self.client.get(reverse("kitchen_stock"))
        self.assertEqual(response.status_code, 200)
        row = next(item for item in response.context["stock_rows"] if item["product"].pk == product.pk)
        self.assertEqual(row["general_quantity"], Decimal("15.000"))
        self.assertEqual(row["bulk_quantity"], Decimal("120.000"))
        self.assertEqual(row["display_unit"], "portion")
        self.assertTrue(row["requires_preparation"])
        self.assertContains(response, "Prepared portions")
        self.assertContains(response, "Raw bulk: 120.000 Piece")
        self.assertContains(response, "15.000")

    def test_kitchen_staff_cannot_use_query_parameter_to_view_restricted_stock(self):
        self._create_stock_product(
            name="Private Freezer Fish", sku="STOCK-PRIVATE-001",
            general_qty="0.000",
        )
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("kitchen_stock"), {"scope": "RESTRICTED"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Private Freezer Fish")
        self.assertFalse(response.context["is_head"])
        self.assertEqual(response.context["selected_scope"], "GENERAL")

    def test_head_chef_can_view_general_and_restricted_stock_together(self):
        self._create_stock_product(
            name="Head Chef Fish", sku="STOCK-HEAD-001",
        )
        self.client.force_login(self.head)
        response = self.client.get(reverse("kitchen_stock"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Head Chef Fish")
        self.assertContains(response, "8.000")
        self.assertContains(response, "3.000")
        row = response.context["stock_rows"][0]
        self.assertEqual(row["general_quantity"], Decimal("8.000"))
        self.assertEqual(row["restricted_quantity"], Decimal("3.000"))
        self.assertEqual(row["total_quantity"], Decimal("11.000"))

    def test_head_chef_can_filter_to_restricted_balances(self):
        self._create_stock_product(
            name="Restricted Filter Fish", sku="STOCK-RESTRICTED-002",
        )
        self.client.force_login(self.head)
        response = self.client.get(
            reverse("kitchen_stock"), {"scope": "RESTRICTED"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Restricted Filter Fish")
        self.assertNotContains(response, "8.000")
        self.assertEqual(response.context["selected_scope"], "RESTRICTED")


    def test_handover_form_displays_current_general_stock_for_outgoing_shift(self):
        product = self._create_stock_product(
            name="Handover Shared Rice", sku="STOCK-HANDOVER-001",
            general_qty="12.000", restricted_qty="0.000",
        )
        self.client.force_login(self.staff)
        response = self.client.get(reverse("kitchen_handover_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Registered Kitchen stock")
        self.assertContains(response, "Handover Shared Rice")
        self.assertContains(response, "12.000")
        self.assertEqual(
            list(response.context["general_stock"].values_list("product_id", flat=True)),
            [product.pk],
        )


class KitchenHandoverAcknowledgementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Handover Acknowledgement Org")
        cls.hotel = Hotel.objects.create(organization=cls.organization, name="Handover Acknowledgement Hotel")
        cls.department = Department.objects.create(
            hotel=cls.hotel, code="KHA", name="Handover Acknowledgement Kitchen",
            department_type="KITCHEN",
        )
        cls.outgoing = User.objects.create_user(
            username="handover_outgoing", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.department,
        )
        cls.incoming = User.objects.create_user(
            username="handover_incoming", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.department,
        )
        cls.location = KitchenStorageLocation.objects.create(
            department=cls.department, name="Shared Pantry", access_level="SHARED",
        )

    def create_handover(self):
        from kitchen.models import KitchenShiftHandover, KitchenShiftHandoverLine
        handover = KitchenShiftHandover.objects.create(
            department=self.department, outgoing_user=self.outgoing, incoming_user=self.incoming,
            status="AWAITING_RECEIPT", outgoing_acknowledged=True,
        )
        KitchenShiftHandoverLine.objects.create(
            handover=handover, location=self.location, item_name="Rice", unit="kg",
            outgoing_quantity=Decimal("10.000"),
        )
        return handover

    def test_outgoing_acknowledgement_is_required_to_submit(self):
        self.client.force_login(self.outgoing)
        response = self.client.post(reverse("kitchen_handover_create"), {
            "incoming_user": str(self.incoming.pk), "item_name_0": "Rice",
            "quantity_0": "10", "unit_0": "kg", "location_0": str(self.location.pk),
        })
        self.assertRedirects(response, reverse("kitchen_handover_create"))
        from kitchen.models import KitchenShiftHandover
        self.assertFalse(KitchenShiftHandover.objects.exists())

    def test_outgoing_acknowledgement_is_saved_on_submission(self):
        self.client.force_login(self.outgoing)
        response = self.client.post(reverse("kitchen_handover_create"), {
            "incoming_user": str(self.incoming.pk), "item_name_0": "Rice",
            "quantity_0": "10", "unit_0": "kg", "location_0": str(self.location.pk),
            "outgoing_acknowledged": "on",
        })
        from kitchen.models import KitchenShiftHandover
        handover = KitchenShiftHandover.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(handover.outgoing_acknowledged)
        self.assertIsNotNone(handover.outgoing_acknowledged_at)

    def test_incoming_acknowledgement_is_required_to_confirm(self):
        handover = self.create_handover()
        self.client.force_login(self.incoming)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"received_{handover.lines.get().pk}": "10",
        })
        handover.refresh_from_db()
        self.assertRedirects(response, reverse("kitchen_handover_detail", args=[handover.pk]))
        self.assertEqual(handover.status, "AWAITING_RECEIPT")
        self.assertFalse(handover.incoming_acknowledged)

    def test_incoming_acknowledgement_is_saved_on_confirmation(self):
        handover = self.create_handover()
        self.client.force_login(self.incoming)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"received_{handover.lines.get().pk}": "10",
            "incoming_acknowledged": "on", "incoming_note": "Count checked.",
        })
        handover.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "CONFIRMED")
        self.assertTrue(handover.incoming_acknowledged)
        self.assertIsNotNone(handover.incoming_acknowledged_at)

    def test_outgoing_staff_cannot_confirm_on_behalf_of_incoming_staff(self):
        handover = self.create_handover()
        self.client.force_login(self.outgoing)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"received_{handover.lines.get().pk}": "10", "incoming_acknowledged": "on",
        })
        self.assertEqual(response.status_code, 403)

    def test_incoming_can_confirm_physical_count_matches_outgoing(self):
        handover = self.create_handover()
        line = handover.lines.get()
        self.client.force_login(self.incoming)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"matches_outgoing_{line.pk}": "on",
            "incoming_acknowledged": "on",
        })
        handover.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "CONFIRMED")
        self.assertEqual(line.incoming_quantity, line.outgoing_quantity)

    def test_incoming_actual_count_requires_explanation_when_different(self):
        handover = self.create_handover()
        line = handover.lines.get()
        self.client.force_login(self.incoming)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"received_{line.pk}": "9",
            "incoming_acknowledged": "on",
        })
        handover.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "AWAITING_RECEIPT")
        self.assertFalse(handover.incoming_acknowledged)

    def test_incoming_actual_count_and_explanation_record_variance(self):
        handover = self.create_handover()
        line = handover.lines.get()
        self.client.force_login(self.incoming)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"received_{line.pk}": "9",
            f"note_{line.pk}": "One kg missing at physical count.",
            "incoming_acknowledged": "on",
        })
        handover.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "VARIANCE")
        self.assertEqual(line.incoming_quantity, Decimal("9"))
        self.assertEqual(line.discrepancy_note, "One kg missing at physical count.")

    def test_registered_product_matching_count_uses_server_balance_snapshot(self):
        product = Product.objects.create(
            hotel=self.hotel, name="Handover Test Rice", sku="HANDOVER-RICE-01",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        Stock.objects.create(
            product=product, department=self.department, quantity=Decimal("17.500"),
        )
        self.client.force_login(self.outgoing)
        response = self.client.post(reverse("kitchen_handover_create"), {
            "incoming_user": str(self.incoming.pk),
            "product_id_0": str(product.pk),
            "matches_system_0": "on",
            "product_location_0": str(self.location.pk),
            "outgoing_acknowledged": "on",
        })
        from kitchen.models import KitchenShiftHandoverLine
        line = KitchenShiftHandoverLine.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(line.product, product)
        self.assertEqual(line.system_quantity, Decimal("17.500"))
        self.assertEqual(line.outgoing_quantity, Decimal("17.500"))

    def test_registered_product_mismatch_records_actual_count_without_adjusting_stock(self):
        product = Product.objects.create(
            hotel=self.hotel, name="Handover Test Beans", sku="HANDOVER-BEANS-01",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        stock = Stock.objects.create(
            product=product, department=self.department, quantity=Decimal("17.500"),
        )
        self.client.force_login(self.outgoing)
        response = self.client.post(reverse("kitchen_handover_create"), {
            "incoming_user": str(self.incoming.pk),
            "product_id_0": str(product.pk),
            "actual_quantity_0": "15.250",
            "product_location_0": str(self.location.pk),
            "outgoing_acknowledged": "on",
        })
        from kitchen.models import KitchenShiftHandoverLine
        line = KitchenShiftHandoverLine.objects.get()
        stock.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(line.system_quantity, Decimal("17.500"))
        self.assertEqual(line.outgoing_quantity, Decimal("15.250"))
        self.assertEqual(stock.quantity, Decimal("17.500"))

    def test_prepared_portions_are_listed_and_saved_separately_from_bulk_stock(self):
        from kitchen.models import KitchenShiftHandoverLine
        product = Product.objects.create(
            hotel=self.hotel, name="Handover Prepared Potato", sku="HANDOVER-PREP-POTATO",
            product_type="RAW", base_unit="kg", portion_unit="basket",
            requires_preparation=True, cost_price=Decimal("10.00"),
        )
        balance = PreparedIngredientStock.objects.create(
            product=product, department=self.department, quantity=Decimal("12.000"),
        )
        self.client.force_login(self.outgoing)
        get_response = self.client.get(reverse("kitchen_handover_create"))
        self.assertEqual(get_response.status_code, 200)
        self.assertContains(get_response, "Handover Prepared Potato")
        self.assertContains(get_response, "12.000 basket")
        response = self.client.post(reverse("kitchen_handover_create"), {
            "incoming_user": str(self.incoming.pk),
            "prepared_product_id_0": str(product.pk),
            "matches_prepared_system_0": "on",
            "prepared_product_location_0": str(self.location.pk),
            "outgoing_acknowledged": "on",
        })
        line = KitchenShiftHandoverLine.objects.get()
        balance.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(line.product, product)
        self.assertEqual(line.stock_kind, "PREPARED")
        self.assertEqual(line.unit, "basket")
        self.assertEqual(line.system_quantity, Decimal("12.000"))
        self.assertEqual(line.outgoing_quantity, Decimal("12.000"))
        self.assertEqual(balance.quantity, Decimal("12.000"))
        self.assertFalse(Stock.objects.filter(product=product, department=self.department).exists())

    def test_incoming_staff_can_confirm_prepared_portion_count_and_record_variance(self):
        from kitchen.models import KitchenShiftHandover, KitchenShiftHandoverLine
        product = Product.objects.create(
            hotel=self.hotel, name="Handover Prepared Sugar", sku="HANDOVER-PREP-SUGAR",
            product_type="RAW", base_unit="cube", portion_unit="room portion",
            requires_preparation=True, cost_price=Decimal("1.00"),
        )
        handover = KitchenShiftHandover.objects.create(
            department=self.department, outgoing_user=self.outgoing,
            incoming_user=self.incoming, status="AWAITING_RECEIPT",
            outgoing_acknowledged=True,
        )
        line = KitchenShiftHandoverLine.objects.create(
            handover=handover, location=self.location, product=product,
            item_name=product.name, unit=product.portion_unit, stock_kind="PREPARED",
            system_quantity=Decimal("15.000"), outgoing_quantity=Decimal("15.000"),
        )
        self.client.force_login(self.incoming)
        response = self.client.post(reverse("kitchen_handover_detail", args=[handover.pk]), {
            f"received_{line.pk}": "14",
            f"note_{line.pk}": "One portion was missing at handover.",
            "incoming_acknowledged": "on",
        })
        handover.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "VARIANCE")
        self.assertEqual(line.incoming_quantity, Decimal("14"))
        self.assertEqual(line.discrepancy_note, "One portion was missing at handover.")



class KitchenHandoverManagementReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from kitchen.models import (
            KitchenShiftHandover,
            KitchenShiftHandoverLine,
            KitchenHandoverReconciliation,
            KitchenHandoverReconciliationLine,
        )

        cls.organization = Organization.objects.create(name="Handover Review Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization, name="Handover Review Hotel",
        )
        cls.other_hotel = Hotel.objects.create(
            organization=cls.organization, name="Other Handover Review Hotel",
        )
        cls.department = Department.objects.create(
            hotel=cls.hotel, code="KHR", name="Review Kitchen",
            department_type="KITCHEN",
        )
        cls.other_department = Department.objects.create(
            hotel=cls.other_hotel, code="KHR2", name="Other Review Kitchen",
            department_type="KITCHEN",
        )
        cls.location = KitchenStorageLocation.objects.create(
            department=cls.department, name="Review Pantry", access_level="SHARED",
        )
        cls.head = User.objects.create_user(
            username="review_head_chef", password="test-password",
            role="KITCHEN", department=cls.department, is_department_head=True,
        )
        cls.incoming = User.objects.create_user(
            username="review_incoming", password="test-password",
            role="KITCHEN", department=cls.department,
        )
        cls.manager = User.objects.create_user(
            username="review_manager", password="test-password",
            role="MANAGER", hotel=cls.hotel,
        )
        cls.director = User.objects.create_user(
            username="review_director", password="test-password",
            role="DIRECTOR", organization=cls.organization,
        )
        cls.admin = User.objects.create_user(
            username="review_admin", password="test-password", role="ADMIN",
        )
        cls.general_manager = User.objects.create_user(
            username="review_general_manager", password="test-password",
            role="GENERAL_MANAGER", organization=cls.organization,
        )
        cls.chief_accountant = User.objects.create_user(
            username="review_chief_accountant", password="test-password",
            role="CHIEF_ACCOUNTANT", organization=cls.organization,
        )

        product = Product.objects.create(
            hotel=cls.hotel, name="Review Rice", sku="REVIEW-RICE-001",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        cls.stock = Stock.objects.create(
            product=product, department=cls.department, quantity=Decimal("20.000"),
        )
        handover = KitchenShiftHandover.objects.create(
            department=cls.department, outgoing_user=cls.head,
            incoming_user=cls.incoming, status="VARIANCE",
            incoming_acknowledged=True,
        )
        handover_line = KitchenShiftHandoverLine.objects.create(
            handover=handover, location=cls.location, product=product,
            item_name="Review Rice", unit="kg",
            outgoing_quantity=Decimal("20.000"),
            incoming_quantity=Decimal("18.000"),
        )
        cls.reconciliation = KitchenHandoverReconciliation.objects.create(
            handover=handover, department=cls.department, opened_by=cls.head,
            status="SUBMITTED", investigation_notes="Recounted and checked movements.",
        )
        KitchenHandoverReconciliationLine.objects.create(
            reconciliation=cls.reconciliation, handover_line=handover_line,
            verified_quantity=Decimal("18.000"),
            investigation_note="Fresh recount confirmed 18 kg.",
        )

        other_handover = KitchenShiftHandover.objects.create(
            department=cls.other_department, outgoing_user=cls.head,
            incoming_user=cls.incoming, status="VARIANCE",
            incoming_acknowledged=True,
        )
        other_line = KitchenShiftHandoverLine.objects.create(
            handover=other_handover,
            location=KitchenStorageLocation.objects.create(
                department=cls.other_department, name="Other Pantry", access_level="SHARED",
            ),
            item_name="Other Rice", unit="kg",
            outgoing_quantity=Decimal("5.000"),
            incoming_quantity=Decimal("4.000"),
        )
        cls.other_reconciliation = KitchenHandoverReconciliation.objects.create(
            handover=other_handover, department=cls.other_department,
            opened_by=cls.head, status="SUBMITTED",
            investigation_notes="Other hotel investigation.",
        )
        KitchenHandoverReconciliationLine.objects.create(
            reconciliation=cls.other_reconciliation, handover_line=other_line,
            verified_quantity=Decimal("4.000"),
        )

    def test_manager_sees_reconciliation_history_only_for_own_hotel(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_handover_reconciliation_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"REC-{self.reconciliation.pk}")
        self.assertNotContains(response, f"REC-{self.other_reconciliation.pk}")

    def test_history_includes_approved_records_and_supports_status_filter(self):
        self.reconciliation.status = "APPROVED"
        self.reconciliation.save(update_fields=["status"])
        self.client.force_login(self.manager)
        response = self.client.get(reverse("kitchen_handover_reconciliation_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"REC-{self.reconciliation.pk}")
        filtered = self.client.get(
            reverse("kitchen_handover_reconciliation_queue"), {"status": "APPROVED"}
        )
        self.assertContains(filtered, f"REC-{self.reconciliation.pk}")
        self.assertNotContains(filtered, f"REC-{self.other_reconciliation.pk}")

    def test_director_and_admin_can_open_management_queue(self):
        for user in (self.director, self.admin):
            self.client.force_login(user)
            response = self.client.get(reverse("kitchen_handover_reconciliation_queue"))
            self.assertEqual(response.status_code, 200)

    def test_general_manager_and_chief_accountant_cannot_review(self):
        for user in (self.general_manager, self.chief_accountant):
            self.client.force_login(user)
            response = self.client.get(reverse("kitchen_handover_reconciliation_queue"))
            self.assertEqual(response.status_code, 403)

    def test_manager_approval_records_decision_without_changing_stock(self):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("kitchen_handover_reconciliation_review", args=[self.reconciliation.pk]),
            {"action": "APPROVE", "approval_note": "Approved after review."},
        )
        self.assertEqual(response.status_code, 302)
        self.reconciliation.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.reconciliation.status, "APPROVED")
        self.assertEqual(self.reconciliation.reviewed_by, self.manager)
        self.assertIsNotNone(self.reconciliation.reviewed_at)
        self.assertEqual(self.reconciliation.approval_note, "Approved after review.")
        self.assertEqual(self.stock.quantity, Decimal("20.000"))
        self.assertEqual(StockMovement.objects.count(), 0)
        self.assertEqual(JournalEntry.objects.count(), 0)

    def test_approval_of_prepared_portion_only_reconciliation_closes_without_stock_adjustment(self):
        from kitchen.models import (
            KitchenShiftHandover,
            KitchenShiftHandoverLine,
            KitchenHandoverReconciliation,
            KitchenHandoverReconciliationLine,
        )
        product = Product.objects.create(
            hotel=self.hotel, name="Review Prepared Sugar", sku="REVIEW-PREP-SUGAR",
            product_type="RAW", base_unit="cube", portion_unit="room portion",
            requires_preparation=True, cost_price=Decimal("1.00"),
        )
        handover = KitchenShiftHandover.objects.create(
            department=self.department, outgoing_user=self.head,
            incoming_user=self.incoming, status="VARIANCE",
            incoming_acknowledged=True,
        )
        handover_line = KitchenShiftHandoverLine.objects.create(
            handover=handover, location=self.location, product=product,
            item_name=product.name, unit=product.portion_unit, stock_kind="PREPARED",
            outgoing_quantity=Decimal("15.000"), incoming_quantity=Decimal("14.000"),
        )
        reconciliation = KitchenHandoverReconciliation.objects.create(
            handover=handover, department=self.department, opened_by=self.head,
            status="SUBMITTED", investigation_notes="Prepared portion count verified.",
        )
        KitchenHandoverReconciliationLine.objects.create(
            reconciliation=reconciliation, handover_line=handover_line,
            verified_quantity=Decimal("14.000"),
        )
        movements_before = StockMovement.objects.count()
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("kitchen_handover_reconciliation_review", args=[reconciliation.pk]),
            {"action": "APPROVE", "approval_note": "Count discrepancy acknowledged."},
        )
        reconciliation.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(reconciliation.status, "CLOSED")
        self.assertIsNotNone(reconciliation.closed_at)
        self.assertEqual(StockMovement.objects.count(), movements_before)

    def test_reject_and_close_are_terminal_and_require_a_note(self):
        self.client.force_login(self.manager)
        url = reverse("kitchen_handover_reconciliation_review", args=[self.reconciliation.pk])
        response = self.client.post(url, {"action": "REJECT", "approval_note": ""})
        self.assertEqual(response.status_code, 302)
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.reconciliation.status, "SUBMITTED")

        response = self.client.post(url, {"action": "REJECT", "approval_note": "Evidence insufficient."})
        self.assertEqual(response.status_code, 302)
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.reconciliation.status, "REJECTED")
        self.assertIsNotNone(self.reconciliation.closed_at)

        response = self.client.post(url, {"action": "CLOSE", "approval_note": "Not a stock loss."})
        self.assertEqual(response.status_code, 302)
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.reconciliation.status, "REJECTED")



class KitchenHandoverAdjustmentPostingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from kitchen.models import (
            KitchenShiftHandover, KitchenShiftHandoverLine,
            KitchenHandoverReconciliation, KitchenHandoverReconciliationLine,
        )

        cls.organization = Organization.objects.create(name="Adjustment Posting Org")
        cls.hotel = Hotel.objects.create(organization=cls.organization, name="Adjustment Posting Hotel")
        cls.department = Department.objects.create(
            hotel=cls.hotel, code="KAP", name="Adjustment Kitchen", department_type="KITCHEN",
        )
        cls.location = KitchenStorageLocation.objects.create(
            department=cls.department, name="Adjustment Pantry", access_level="SHARED",
        )
        cls.head = User.objects.create_user(
            username="adjustment_head", password="test-password",
            role="KITCHEN", department=cls.department, is_department_head=True,
        )
        cls.approver = User.objects.create_user(
            username="adjustment_approver", password="test-password",
            role="MANAGER", hotel=cls.hotel,
        )
        cls.poster = User.objects.create_user(
            username="adjustment_poster", password="test-password",
            role="DIRECTOR", organization=cls.organization,
        )
        cls.product = Product.objects.create(
            hotel=cls.hotel, name="Adjustment Rice", sku="ADJUST-RICE",
            product_type="RAW", base_unit="kg", cost_price=Decimal("999.00"),
        )
        cls.stock = Stock.objects.create(
            product=cls.product, department=cls.department, quantity=Decimal("20.000"),
        )
        cls.layer = StockCostLayer.objects.create(
            product=cls.product, department=cls.department,
            quantity_received=Decimal("20.000"), quantity_remaining=Decimal("20.000"),
            unit_cost=Decimal("12.5000"), source_reference="TEST-RECEIPT",
        )
        handover = KitchenShiftHandover.objects.create(
            department=cls.department, outgoing_user=cls.head,
            incoming_user=cls.head, status="VARIANCE", incoming_acknowledged=True,
        )
        handover_line = KitchenShiftHandoverLine.objects.create(
            handover=handover, location=cls.location, product=cls.product,
            item_name=cls.product.name, unit="kg",
            outgoing_quantity=Decimal("20.000"), incoming_quantity=Decimal("18.000"),
        )
        cls.reconciliation = KitchenHandoverReconciliation.objects.create(
            handover=handover, department=cls.department, opened_by=cls.head,
            status="APPROVED", reviewed_by=cls.approver,
            reviewed_at=timezone.now(), approval_note="Approved for adjustment.",
            investigation_notes="Verified during investigation.",
        )
        cls.line = KitchenHandoverReconciliationLine.objects.create(
            reconciliation=cls.reconciliation, handover_line=handover_line,
            verified_quantity=Decimal("18.000"),
        )

    def test_shortage_consumes_fifo_and_posts_balanced_variance_journal(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        result = post_kitchen_handover_adjustment(
            reconciliation_line=self.line, verified_quantity=Decimal("18.000"), user=self.poster,
        )
        self.stock.refresh_from_db()
        self.layer.refresh_from_db()
        self.line.refresh_from_db()
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("18.000"))
        self.assertEqual(self.layer.quantity_remaining, Decimal("18.000"))
        self.assertEqual(result["total_cost"], Decimal("25.00"))
        self.assertEqual(self.line.adjustment_cost, Decimal("25.00"))
        self.assertEqual(self.line.book_quantity_at_adjustment, Decimal("20.000"))
        self.assertEqual(self.line.adjustment_quantity, Decimal("2.000"))
        self.assertEqual(self.line.adjusted_by, self.poster)
        self.assertIsNotNone(self.line.adjustment_journal_id)
        self.assertEqual(self.reconciliation.status, "ADJUSTED")
        journal_lines = list(self.line.adjustment_journal.lines.all())
        self.assertEqual(sum(x.debit for x in journal_lines), Decimal("25.00"))
        self.assertEqual(sum(x.credit for x in journal_lines), Decimal("25.00"))

    def test_surplus_uses_latest_layer_not_product_cost_price_and_creates_layer(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        newer_layer = StockCostLayer.objects.create(
            product=self.product, department=self.department,
            quantity_received=Decimal("5.000"), quantity_remaining=Decimal("5.000"),
            unit_cost=Decimal("15.7500"), source_reference="NEWER-RECEIPT",
        )
        result = post_kitchen_handover_adjustment(
            reconciliation_line=self.line, verified_quantity=Decimal("23.000"), user=self.poster,
        )
        self.stock.refresh_from_db()
        self.line.refresh_from_db()
        adjustment_layer = StockCostLayer.objects.get(source_reference__startswith="KHR-")
        self.assertEqual(self.stock.quantity, Decimal("23.000"))
        self.assertEqual(result["unit_cost"], Decimal("15.7500"))
        self.assertEqual(result["total_cost"], Decimal("47.25"))
        self.assertEqual(adjustment_layer.quantity_remaining, Decimal("3.000"))
        self.assertEqual(adjustment_layer.unit_cost, newer_layer.unit_cost)
        self.assertEqual(self.line.adjustment_journal.lines.count(), 2)

    def test_duplicate_adjustment_is_blocked(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        post_kitchen_handover_adjustment(
            reconciliation_line=self.line, verified_quantity=Decimal("18.000"), user=self.poster,
        )
        with self.assertRaises(ValidationError):
            post_kitchen_handover_adjustment(
                reconciliation_line=self.line, verified_quantity=Decimal("18.000"), user=self.poster,
            )

    def test_surplus_without_positive_fifo_cost_layer_is_blocked(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        self.layer.quantity_remaining = Decimal("0.000")
        self.layer.save(update_fields=["quantity_remaining"])
        with self.assertRaises(ValidationError):
            post_kitchen_handover_adjustment(
                reconciliation_line=self.line, verified_quantity=Decimal("23.000"), user=self.poster,
            )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("20.000"))

    def test_approving_manager_can_post_their_own_adjustment(self):
        self.client.force_login(self.approver)
        response = self.client.post(
            reverse("kitchen_handover_reconciliation_adjust", args=[self.reconciliation.pk, self.line.pk]),
            {"physical_quantity": "18.000"},
        )
        self.assertEqual(response.status_code, 302)
        self.stock.refresh_from_db()
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("18.000"))
        self.assertEqual(self.reconciliation.status, "ADJUSTED")

    def test_surplus_fifo_layer_has_no_historical_purchase_attribution(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        post_kitchen_handover_adjustment(
            reconciliation_line=self.line,
            verified_quantity=Decimal("23.000"),
            user=self.poster,
        )
        adjustment_layer = StockCostLayer.objects.get(source_reference__startswith="KHR-")
        self.assertIsNone(adjustment_layer.purchase_item)

    def test_adjustment_service_allows_approver_to_post(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        post_kitchen_handover_adjustment(
            reconciliation_line=self.line,
            verified_quantity=Decimal("18.000"),
            user=self.approver,
        )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("18.000"))

    def test_adjustment_service_blocks_roles_outside_authorised_management(self):
        from kitchen.reconciliation_adjustments import post_kitchen_handover_adjustment

        general_manager = User.objects.create_user(
            username="adjustment_general_manager",
            password="test-password",
            role="GENERAL_MANAGER",
            organization=self.organization,
        )
        with self.assertRaises(ValidationError):
            post_kitchen_handover_adjustment(
                reconciliation_line=self.line,
                verified_quantity=Decimal("18.000"),
                user=general_manager,
            )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("20.000"))

class KitchenSnackTransferTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="Snack Transfer Org")
        self.hotel = Hotel.objects.create(organization=organization, name="Snack Transfer Hotel")
        self.kitchen = Department.objects.create(
            hotel=self.hotel, code="KTS", name="Snack Transfer Kitchen", department_type="KITCHEN"
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="RTS", name="Snack Transfer Restaurant", department_type="RESTAURANT"
        )
        self.kitchen_user = User.objects.create_user(
            username="snack_transfer_kitchen", password="test-password",
            role="KITCHEN", hotel=self.hotel, department=self.kitchen,
        )
        self.restaurant_user = User.objects.create_user(
            username="snack_transfer_restaurant", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.product = Product.objects.create(
            hotel=self.hotel, name="Samosa", sku="SNACK-TRANSFER-SAMOSA",
            product_type="SNACK", usage_type="RESALE", base_unit="pcs", price=Decimal("500.00"),
        )
        self.kitchen_stock = Stock.objects.create(
            product=self.product, department=self.kitchen, quantity=Decimal("10.000")
        )
        StockCostLayer.objects.create(
            product=self.product, department=self.kitchen,
            source_reference="PROD-SNACK-LEGACY",
            quantity_received=Decimal("10.000"),
            quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("125.0000"),
        )

    def request_transfer(self, quantity="4.000"):
        self.client.force_login(self.kitchen_user)
        return self.client.post(
            reverse("kitchen_restaurant_transfers"),
            {"product": self.product.pk, "quantity": quantity, "note": "Snack handover"},
        )

    def test_kitchen_request_does_not_move_stock_before_restaurant_receipt(self):
        response = self.request_transfer()
        transfer = KitchenRestaurantTransfer.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(transfer.status, "PENDING")
        self.kitchen_stock.refresh_from_db()
        self.assertEqual(self.kitchen_stock.quantity, Decimal("10.000"))
        self.assertFalse(Stock.objects.filter(product=self.product, department=self.restaurant).exists())
        self.assertFalse(StockMovement.objects.filter(reference=f"KITCHEN-RESTAURANT-SNACK-{transfer.pk}").exists())

    def test_restaurant_confirmation_moves_stock_and_preserves_fifo_cost(self):
        self.request_transfer()
        transfer = KitchenRestaurantTransfer.objects.get()
        self.client.force_login(self.restaurant_user)
        response = self.client.post(
            reverse("kitchen_restaurant_transfer_receive", args=[transfer.pk])
        )
        transfer.refresh_from_db()
        self.kitchen_stock.refresh_from_db()
        restaurant_stock = Stock.objects.get(product=self.product, department=self.restaurant)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(transfer.status, "RECEIVED")
        self.assertEqual(transfer.received_by, self.restaurant_user)
        self.assertEqual(transfer.to_department, self.restaurant)
        self.assertEqual(self.kitchen_stock.quantity, Decimal("6.000"))
        self.assertEqual(restaurant_stock.quantity, Decimal("4.000"))
        self.assertEqual(
            StockCostLayer.objects.filter(
                product=self.product, department=self.restaurant,
                source_reference="PROD-SNACK-LEGACY",
                quantity_remaining=Decimal("4.000"),
                unit_cost=Decimal("125.0000"),
            ).count(),
            1,
        )
        movement = StockMovement.objects.get(
            reference=f"KITCHEN-RESTAURANT-SNACK-{transfer.pk}",
            movement_type="TRANSFER",
        )
        self.assertEqual(movement.quantity, Decimal("4.000"))

    def test_restaurant_rejection_leaves_kitchen_stock_unchanged(self):
        self.request_transfer()
        transfer = KitchenRestaurantTransfer.objects.get()
        self.client.force_login(self.restaurant_user)
        response = self.client.post(
            reverse("kitchen_restaurant_transfer_reject", args=[transfer.pk]),
            {"rejection_note": "Quantity does not match delivery."},
        )
        transfer.refresh_from_db()
        self.kitchen_stock.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(transfer.status, "REJECTED")
        self.assertEqual(self.kitchen_stock.quantity, Decimal("10.000"))
        self.assertFalse(StockMovement.objects.filter(reference=f"KITCHEN-RESTAURANT-SNACK-{transfer.pk}").exists())

    def test_kitchen_cannot_request_more_than_unreserved_stock(self):
        self.request_transfer(quantity="8.000")
        self.request_transfer(quantity="3.000")
        self.assertEqual(KitchenRestaurantTransfer.objects.count(), 1)
        self.kitchen_stock.refresh_from_db()
        self.assertEqual(self.kitchen_stock.quantity, Decimal("10.000"))

    def test_failed_fifo_receipt_keeps_transfer_pending_and_stock_unchanged(self):
        self.request_transfer()
        transfer = KitchenRestaurantTransfer.objects.get()
        StockCostLayer.objects.filter(
            product=self.product, department=self.kitchen
        ).delete()

        self.client.force_login(self.restaurant_user)
        response = self.client.post(
            reverse("kitchen_restaurant_transfer_receive", args=[transfer.pk])
        )

        transfer.refresh_from_db()
        self.kitchen_stock.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(transfer.status, "PENDING")
        self.assertIsNone(transfer.to_department_id)
        self.assertEqual(self.kitchen_stock.quantity, Decimal("10.000"))
        self.assertFalse(Stock.objects.filter(product=self.product, department=self.restaurant).exists())
        self.assertFalse(
            StockMovement.objects.filter(
                reference=f"KITCHEN-RESTAURANT-SNACK-{transfer.pk}"
            ).exists()
        )

    def test_received_transfer_cannot_be_received_twice(self):
        self.request_transfer()
        transfer = KitchenRestaurantTransfer.objects.get()
        self.client.force_login(self.restaurant_user)
        url = reverse("kitchen_restaurant_transfer_receive", args=[transfer.pk])
        first = self.client.post(url)
        second = self.client.post(url)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 404)
        self.assertEqual(
            StockMovement.objects.filter(
                reference=f"KITCHEN-RESTAURANT-SNACK-{transfer.pk}",
                movement_type="TRANSFER",
            ).count(),
            1,
        )

    def test_snack_is_valid_recipe_output_and_appears_as_food_menu_item(self):
        self.product.full_clean()
        recipe = Recipe(name="Samosa Recipe", product=self.product)
        recipe.full_clean()
        menu_item = MenuItem.objects.create(
            name=self.product.name, product=self.product, price=Decimal("500.00")
        )
        self.assertEqual(menu_item.category, "FOOD")

class KitchenFoodSalesShiftAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Food Audit Test Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Food Audit Test Hotel",
        )
        cls.restaurant = Department.objects.create(
            hotel=cls.hotel,
            code="FAR",
            name="Food Audit Restaurant",
            department_type="RESTAURANT",
        )
        cls.cashier = User.objects.create_user(
            username="food_audit_cashier",
            password="test-password",
            role="RESTAURANT",
            hotel=cls.hotel,
            department=cls.restaurant,
        )
        cls.manager = User.objects.create_user(
            username="food_audit_manager",
            password="test-password",
            role="MANAGER",
            hotel=cls.hotel,
        )
        cls.kitchen_head = User.objects.create_user(
            username="food_audit_kitchen_head",
            password="test-password",
            role="KITCHEN",
            hotel=cls.hotel,
            is_department_head=True,
        )
        cls.kitchen_staff = User.objects.create_user(
            username="food_audit_kitchen_staff",
            password="test-password",
            role="KITCHEN",
            hotel=cls.hotel,
            is_department_head=False,
        )
        cls.product = Product.objects.create(
            hotel=cls.hotel,
            name="Audit Jollof Rice",
            sku="FOOD-AUDIT-JOLLOF",
            product_type="FOOD",
            base_unit="portion",
        )
        cls.menu_item = MenuItem.objects.create(
            name="Audit Jollof Rice",
            product=cls.product,
            price=Decimal("100.00"),
            category="FOOD",
        )
        cls.guest = Guest.objects.create(
            hotel=cls.hotel,
            first_name="Audit",
            last_name="Guest",
        )
        cls.folio = Folio.objects.create(
            hotel=cls.hotel,
            folio_type="WALKIN",
            guest=cls.guest,
        )
        cls.shift_one = Shift.objects.create(
            user=cls.cashier,
            department=cls.restaurant,
            status="CLOSED",
            opening_cash=Decimal("0.00"),
        )
        cls.shift_two = Shift.objects.create(
            user=cls.cashier,
            department=cls.restaurant,
            status="CLOSED",
            opening_cash=Decimal("0.00"),
        )

        cls.order_one = POSOrder.objects.create(
            department=cls.restaurant,
            created_by=cls.cashier,
            folio=cls.folio,
            shift=cls.shift_one,
            status="PAID",
            total_amount=Decimal("200.00"),
        )
        POSOrderItem.objects.create(
            order=cls.order_one,
            menu_item=cls.menu_item,
            quantity=2,
            price=Decimal("100.00"),
        )

        cls.order_two = POSOrder.objects.create(
            department=cls.restaurant,
            created_by=cls.cashier,
            folio=cls.folio,
            shift=cls.shift_two,
            status="CHARGED",
            total_amount=Decimal("300.00"),
        )
        POSOrderItem.objects.create(
            order=cls.order_two,
            menu_item=cls.menu_item,
            quantity=3,
            price=Decimal("100.00"),
        )

        cls.unassigned_order = POSOrder.objects.create(
            department=cls.restaurant,
            created_by=cls.cashier,
            folio=cls.folio,
            shift=None,
            status="PAID",
            total_amount=Decimal("100.00"),
        )
        POSOrderItem.objects.create(
            order=cls.unassigned_order,
            menu_item=cls.menu_item,
            quantity=1,
            price=Decimal("100.00"),
        )

    def setUp(self):
        self.client.force_login(self.manager)

    def test_audit_groups_sales_by_shift_and_includes_unassigned_orders(self):
        response = self.client.get(reverse("kitchen_food_sales_report"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_quantity"], 6)
        self.assertEqual(response.context["total_revenue"], Decimal("600.00"))

        summaries = {
            row["shift_id"]: row
            for row in response.context["shift_summaries"]
        }
        self.assertEqual(set(summaries), {self.shift_one.pk, self.shift_two.pk, None})
        self.assertEqual(summaries[self.shift_one.pk]["quantity"], 2)
        self.assertEqual(summaries[self.shift_one.pk]["revenue"], Decimal("200.00"))
        self.assertEqual(summaries[self.shift_one.pk]["sale_lines"], 1)
        self.assertEqual(summaries[self.shift_two.pk]["quantity"], 3)
        self.assertEqual(summaries[self.shift_two.pk]["revenue"], Decimal("300.00"))
        self.assertEqual(summaries[None]["quantity"], 1)
        self.assertEqual(summaries[None]["revenue"], Decimal("100.00"))

    def test_shift_filter_limits_detail_rows_and_all_summary_totals(self):
        response = self.client.get(
            reverse("kitchen_food_sales_report"),
            {"shift": str(self.shift_one.pk)},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_shift"], str(self.shift_one.pk))
        self.assertEqual(response.context["total_quantity"], 2)
        self.assertEqual(response.context["total_revenue"], Decimal("200.00"))
        self.assertEqual(len(response.context["sales_rows"]), 1)
        self.assertEqual(len(response.context["shift_summaries"]), 1)
        self.assertEqual(
            response.context["shift_summaries"][0]["shift_id"],
            self.shift_one.pk,
        )

    def test_unassigned_shift_filter_shows_only_orders_without_a_shift(self):
        response = self.client.get(
            reverse("kitchen_food_sales_report"),
            {"shift": "unassigned"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_shift"], "unassigned")
        self.assertEqual(response.context["total_quantity"], 1)
        self.assertEqual(response.context["total_revenue"], Decimal("100.00"))
        self.assertEqual(len(response.context["shift_summaries"]), 1)
        self.assertIsNone(response.context["shift_summaries"][0]["shift_id"])

    def test_kitchen_department_head_can_access_food_sales_and_dashboard_link(self):
        self.client.force_login(self.kitchen_head)
        report = self.client.get(reverse("kitchen_food_sales_report"))
        self.assertEqual(report.status_code, 200)
        self.assertEqual(report.context["total_quantity"], 6)
        dashboard = self.client.get(reverse("kitchen_dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "Food Sales &amp; Shift History", html=False)

    def test_regular_kitchen_staff_cannot_access_food_sales_or_dashboard_link(self):
        self.client.force_login(self.kitchen_staff)
        report = self.client.get(reverse("kitchen_food_sales_report"))
        self.assertEqual(report.status_code, 403)
        dashboard = self.client.get(reverse("kitchen_dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertNotContains(dashboard, "Audit food sales, cashier shifts and revenue")

    def test_csv_export_contains_shift_summary_and_applies_shift_filter(self):
        response = self.client.get(
            reverse("kitchen_food_sales_report"),
            {"shift": str(self.shift_two.pk), "export": "csv"},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8-sig")
        self.assertIn("Sales by shift", content)
        self.assertIn("300.00", content)
        rows = list(csv.reader(content.splitlines()))
        order_ids = {row[1] for row in rows if len(row) > 2 and row[1].isdigit()}
        self.assertIn(str(self.order_two.pk), order_ids)
        self.assertNotIn(str(self.order_one.pk), order_ids)
        self.assertNotIn(str(self.unassigned_order.pk), order_ids)

class KitchenIngredientPurchaseUnitDisplayTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Kitchen Unit Display Org")
        self.hotel = Hotel.objects.create(
            organization=self.organization,
            name="Kitchen Unit Display Hotel",
        )
        self.kitchen = Department.objects.create(
            hotel=self.hotel,
            department_type="KITCHEN",
            code="KUD",
            name="Kitchen Unit Display",
        )
        self.chef = User.objects.create_user(
            username="kitchen_unit_display_chef",
            password="test-password",
            role="KITCHEN",
            hotel=self.hotel,
            department=self.kitchen,
            is_department_head=True,
        )
        self.egg = Product.objects.create(
            hotel=self.hotel,
            name="Egg",
            sku="EGG-UNIT-DISPLAY",
            product_type="RAW",
            base_unit="pieces",
            purchase_unit="crates",
            unit_multiplier=30,
            cost_price=Decimal("40.00"),
            requires_preparation=True,
            standard_portion_size=Decimal("2.000"),
            portion_unit="portions",
        )
        self.egg.departments.add(self.kitchen)
        Stock.objects.create(
            product=self.egg,
            department=self.kitchen,
            quantity=Decimal("150.000"),
        )

    def test_ingredient_list_shows_purchase_quantity_and_base_stock(self):
        self.client.force_login(self.chef)
        response = self.client.get(reverse("kitchen_ingredients"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "5.000 crates")
        self.assertContains(response, "150.000 pieces in inventory")



class BulkRecipeIngredientEditorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Bulk Recipe Org")
        cls.hotel = Hotel.objects.create(organization=cls.organization, name="Bulk Recipe Hotel")
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, department_type="KITCHEN", code="BRK", name="Bulk Recipe Kitchen"
        )
        cls.head = User.objects.create_user(
            username="bulk_recipe_head", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.kitchen, is_department_head=True,
        )
        cls.flour = Product.objects.create(
            hotel=cls.hotel, name="Bulk Recipe Flour", sku="BULK-RECIPE-FLOUR",
            product_type="RAW", base_unit="kg", cost_price=Decimal("10.00"),
        )
        cls.salt = Product.objects.create(
            hotel=cls.hotel, name="Bulk Recipe Salt", sku="BULK-RECIPE-SALT",
            product_type="RAW", base_unit="kg", cost_price=Decimal("2.00"),
        )
        cls.food = Product.objects.create(
            hotel=cls.hotel, name="Bulk Recipe Bread", sku="BULK-RECIPE-BREAD",
            product_type="FOOD", base_unit="each", cost_price=Decimal("0.00"),
        )
        cls.flour.departments.add(cls.kitchen)
        cls.salt.departments.add(cls.kitchen)
        cls.food.departments.add(cls.kitchen)
        cls.recipe = Recipe.objects.create(name="Bulk Recipe Bread", product=cls.food)
        cls.draft = RecipeVersion.objects.create(
            recipe=cls.recipe, version_number=1, status="DRAFT", created_by=cls.head,
        )

    def setUp(self):
        self.client.force_login(self.head)

    def test_recipe_version_history_page_renders_for_kitchen_head(self):
        response = self.client.get(
            reverse("kitchen_recipe_version_history", args=[self.recipe.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recipe version history")
        self.assertContains(response, "Add ingredients to this draft")
        self.assertContains(response, "No ingredient snapshot is recorded for this version.")

    def test_multiple_ingredients_are_saved_together_with_unit_conversion(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_item_add", args=[self.draft.pk]),
            {
                "ingredient_id": [str(self.flour.pk), str(self.salt.pk)],
                "quantity": ["500", "20"],
                "unit": ["g", "g"],
                "control_mode": ["STRICT", "TOLERANCE"],
                "tolerance_percent": ["0", "5"],
                "tolerance_quantity": ["", "0.050"],
            },
        )
        self.assertEqual(response.status_code, 302)
        flour_item = RecipeVersionItem.objects.get(recipe_version=self.draft, ingredient=self.flour)
        salt_item = RecipeVersionItem.objects.get(recipe_version=self.draft, ingredient=self.salt)
        self.assertEqual(flour_item.quantity, Decimal("0.500"))
        self.assertEqual(salt_item.quantity, Decimal("0.020"))
        self.assertEqual(salt_item.tolerance_percent, Decimal("5"))
        self.assertEqual(salt_item.tolerance_quantity, Decimal("0.050"))
        self.assertFalse(self.recipe.items.exists())

    def test_invalid_row_prevents_every_ingredient_from_being_saved(self):
        response = self.client.post(
            reverse("kitchen_recipe_version_item_add", args=[self.draft.pk]),
            {
                "ingredient_id": [str(self.flour.pk), str(self.salt.pk)],
                "quantity": ["500", "0"],
                "unit": ["g", "g"],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.draft.items.exists())

    def test_prepared_food_manage_route_creates_recipe_and_opens_version_history(self):
        response = self.client.get(
            reverse("kitchen_recipe_manage_for_food", args=[self.food.pk])
        )
        self.assertEqual(response.status_code, 302)
        recipe = Recipe.objects.get(product=self.food)
        self.assertEqual(response.url, reverse("kitchen_recipe_version_history", args=[recipe.pk]))

    def test_kitchen_non_head_cannot_open_recipe_management(self):
        staff = User.objects.create_user(
            username="bulk_recipe_staff", password="test-password", role="KITCHEN",
            hotel=self.hotel, department=self.kitchen, is_department_head=False,
        )
        self.client.force_login(staff)
        response = self.client.get(
            reverse("kitchen_recipe_manage_for_food", args=[self.food.pk])
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Recipe.objects.filter(product=self.food).count(), 1)
        self.assertEqual(Recipe.objects.get(product=self.food).pk, self.recipe.pk)


class MealCombinationConfigurationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Meal Combination Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Meal Combination Hotel",
        )
        cls.other_hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Other Meal Combination Hotel",
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel,
            code="MCCK",
            name="Meal Combination Kitchen",
            department_type="KITCHEN",
        )
        cls.combo = Product.objects.create(
            hotel=cls.hotel,
            name="Egusi and Fish Combo",
            sku="MEAL-COMBO-EGUSI-FISH",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
            price=Decimal("6500.00"),
        )
        cls.egusi = Product.objects.create(
            hotel=cls.hotel,
            name="Egusi Soup",
            sku="MEAL-COMP-EGUSI",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
        )
        cls.semo = Product.objects.create(
            hotel=cls.hotel,
            name="Semo",
            sku="MEAL-COMP-SEMO",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
        )
        cls.fish = Product.objects.create(
            hotel=cls.hotel,
            name="Fish Portion",
            sku="MEAL-COMP-FISH",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
        )
        cls.foreign = Product.objects.create(
            hotel=cls.other_hotel,
            name="Foreign Rice",
            sku="MEAL-COMP-FOREIGN",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
        )
        cls.egusi.departments.add(cls.kitchen)
        cls.semo.departments.add(cls.kitchen)
        cls.fish.departments.add(cls.kitchen)

    def test_component_is_one_fixed_portion_and_must_be_same_hotel(self):
        combination = MealCombination.objects.create(product=self.combo)
        component = MealCombinationComponent(
            combination=combination,
            component_product=self.egusi,
            display_order=1,
        )
        component.full_clean()
        component.save()
        self.assertEqual(combination.components.count(), 1)

        foreign_component = MealCombinationComponent(
            combination=combination,
            component_product=self.foreign,
        )
        with self.assertRaises(ValidationError):
            foreign_component.full_clean()

    def test_combination_cannot_contain_itself_or_another_combination(self):
        combination = MealCombination.objects.create(product=self.combo)
        self_component = MealCombinationComponent(
            combination=combination,
            component_product=self.combo,
        )
        with self.assertRaises(ValidationError):
            self_component.full_clean()

        nested_product = Product.objects.create(
            hotel=self.hotel,
            name="Nested Combo",
            sku="MEAL-NESTED-COMBO",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
        )
        nested_product.departments.add(self.kitchen)
        MealCombination.objects.create(product=nested_product)
        nested_component = MealCombinationComponent(
            combination=combination,
            component_product=nested_product,
        )
        with self.assertRaises(ValidationError):
            nested_component.full_clean()

    def test_setup_form_requires_at_least_two_components_and_is_hotel_scoped(self):
        from kitchen.forms import MealCombinationSetupForm

        form = MealCombinationSetupForm(
            data={"components": [str(self.egusi.pk)]},
            hotel=self.hotel,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("components", form.errors)

        valid_form = MealCombinationSetupForm(
            data={"components": [str(self.egusi.pk), str(self.semo.pk)]},
            hotel=self.hotel,
        )
        self.assertTrue(valid_form.is_valid(), valid_form.errors)
        self.assertFalse(
            valid_form.fields["components"].queryset.filter(pk=self.foreign.pk).exists()
        )

    def test_existing_combination_product_is_not_available_as_a_component(self):
        MealCombination.objects.create(product=self.combo)
        from kitchen.forms import MealCombinationSetupForm

        form = MealCombinationSetupForm(hotel=self.hotel)
        self.assertFalse(
            form.fields["components"].queryset.filter(pk=self.combo.pk).exists()
        )
