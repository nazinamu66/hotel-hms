from types import SimpleNamespace
from decimal import Decimal

from django.test import RequestFactory, SimpleTestCase, TestCase

from restaurant.views import cart_clear


class ServicePOSChargeTests(TestCase):
    def setUp(self):
        from accounts.models import User
        from billing.models import Folio
        from inventory.models import Department, Hotel, Organization, Product, Stock
        from restaurant.models import MenuItem, POSOrder, POSOrderItem
        from kitchen.models import KitchenTicket

        org = Organization.objects.create(name="Service POS Org")
        self.hotel = Hotel.objects.create(organization=org, name="Service POS Hotel")
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="SVR", name="Service Restaurant",
            department_type="RESTAURANT",
        )
        self.cashier = User.objects.create_user(
            username="service_pos_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.product = Product.objects.create(
            hotel=self.hotel, name="Warming", sku="SERVICE-WARMING",
            product_type="SERVICE", usage_type="INTERNAL",
            base_unit="plate", price=Decimal("350.00"),
        )
        self.product.departments.add(self.restaurant)
        self.menu_item = MenuItem.objects.create(
            product=self.product, name="Warming", price=Decimal("350.00"),
        )
        self.folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        self.order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.cashier, folio=self.folio,
        )
        self.line = POSOrderItem.objects.create(
            order=self.order, menu_item=self.menu_item,
            quantity=3, price=Decimal("350.00"),
        )
        self.KitchenTicket = KitchenTicket
        self.Stock = Stock

    def test_service_menu_category_is_service(self):
        self.assertEqual(self.menu_item.category, "SERVICE")

    def test_service_only_order_charges_without_kitchen_or_stock(self):
        self.order.charge_order()

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "CHARGED")
        self.assertEqual(self.order.total_amount, Decimal("1050.00"))
        self.assertFalse(self.KitchenTicket.objects.filter(order=self.order).exists())
        self.assertFalse(self.Stock.objects.filter(product=self.product).exists())
        from billing.models import Charge
        charge = Charge.objects.get(reference=f"POS-{self.order.pk}")
        self.assertEqual(charge.amount, Decimal("1050.00"))
        self.assertEqual(self.line.cost_at_sale, Decimal("0.000000"))




class RestaurantOperationalOrderAccessTests(TestCase):
    def setUp(self):
        from accounts.models import User
        from inventory.models import Department, Hotel, Organization

        organization = Organization.objects.create(name="Restaurant Access Org")
        self.hotel = Hotel.objects.create(
            organization=organization,
            name="Restaurant Access Hotel",
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel,
            code="RAC",
            name="Access Restaurant",
            department_type="RESTAURANT",
        )
        self.manager = User.objects.create_user(
            username="restaurant_access_manager",
            password="test-password",
            role="MANAGER",
            hotel=self.hotel,
        )
        self.admin = User.objects.create_user(
            username="restaurant_access_admin",
            password="test-password",
            role="ADMIN",
        )

    def test_manager_cannot_open_operational_previous_orders_or_receipts(self):
        self.client.force_login(self.manager)

        order_list = self.client.get("/restaurant/orders/")
        receipt = self.client.get("/restaurant/orders/999999/receipt/")

        self.assertEqual(order_list.status_code, 403)
        self.assertEqual(receipt.status_code, 403)

    def test_manager_retains_read_only_order_detail_oversight(self):
        self.client.force_login(self.manager)

        response = self.client.get("/restaurant/orders/999999/")

        # A 404 means the Manager passed the role check and the missing order
        # lookup ran; a 403 would mean management detail access was removed.
        self.assertEqual(response.status_code, 404)

    def test_admin_retains_order_history_and_receipt_access(self):
        self.client.force_login(self.admin)

        order_list = self.client.get("/restaurant/orders/")
        receipt = self.client.get("/restaurant/orders/999999/receipt/")

        self.assertEqual(order_list.status_code, 200)
        self.assertEqual(receipt.status_code, 404)


class CartClearMethodTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def make_request(self, method):
        request = getattr(self.factory, method.lower())("/restaurant/cart/clear/")
        request.user = SimpleNamespace(
            is_authenticated=True,
            is_active=True,
            role="RESTAURANT",
        )
        request.session = {
            "pos_cart": {
                "items": {"12": {"name": "Tea", "qty": 2}},
                "charge_type": "WALKIN",
                "room_id": None,
            }
        }
        return request

    def test_get_cannot_clear_cart(self):
        response = cart_clear(self.make_request("GET"))

        self.assertEqual(response.status_code, 405)

    def test_post_clears_cart(self):
        request = self.make_request("POST")

        response = cart_clear(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            request.session["pos_cart"],
            {"items": {}, "charge_type": "WALKIN", "room_id": None},
        )


from decimal import Decimal
from unittest.mock import patch

from restaurant.workflows.refund_order import record_refunded_food_waste


class RefundedFoodWasteAccountingTests(SimpleTestCase):
    def make_order(self, *, cogs_posted, unit_cost="120.00"):
        product = SimpleNamespace(
            product_type="FOOD",
            name="Jollof Rice",
            is_stock_item=lambda: True,
        )
        item = SimpleNamespace(
            pk=17,
            menu_item=SimpleNamespace(product=product),
            cost_at_sale=Decimal(unit_cost),
            quantity=Decimal("2"),
        )
        return SimpleNamespace(
            id=44,
            is_cogs_posted=cogs_posted,
            items=SimpleNamespace(
                select_related=lambda *args, **kwargs: [item],
            ),
        )

    @patch("restaurant.workflows.refund_order.record_transaction")
    @patch("kitchen.models.KitchenSpoilageRecord.objects.create")
    def test_prepared_waste_reclassifies_posted_food_cogs_to_spoilage(
        self, create_record, record_transaction
    ):
        create_record.return_value = SimpleNamespace(pk=8)
        order = self.make_order(cogs_posted=True)

        record_refunded_food_waste(
            order, SimpleNamespace(pk=1), SimpleNamespace(hotel=SimpleNamespace()),
            "Customer complaint",
        )

        kwargs = record_transaction.call_args.kwargs
        self.assertEqual(kwargs["debit_system_key"], "spoilage_expense")
        self.assertEqual(kwargs["credit_system_key"], "cost_of_goods_sold")
        self.assertEqual(kwargs["amount"], Decimal("240.00"))
        self.assertEqual(kwargs["reference"], "SPOILAGE-REFUND-44-17")
        self.assertEqual(
            create_record.call_args.kwargs["cost_amount"], Decimal("240.00")
        )

    @patch("restaurant.workflows.refund_order.record_transaction")
    @patch("kitchen.models.KitchenSpoilageRecord.objects.create")
    def test_prepared_waste_without_posted_cogs_credits_finished_goods_inventory(
        self, create_record, record_transaction
    ):
        create_record.return_value = SimpleNamespace(pk=9)
        order = self.make_order(cogs_posted=False)

        record_refunded_food_waste(
            order, SimpleNamespace(pk=1), SimpleNamespace(hotel=SimpleNamespace()),
            "Prepared and wasted",
        )

        kwargs = record_transaction.call_args.kwargs
        self.assertEqual(kwargs["debit_system_key"], "spoilage_expense")
        self.assertEqual(kwargs["credit_system_key"], "finished_goods_inventory")
        self.assertEqual(kwargs["amount"], Decimal("240.00"))

    @patch("restaurant.workflows.refund_order.record_transaction")
    @patch("kitchen.models.KitchenSpoilageRecord.objects.create")
    def test_zero_cost_waste_record_does_not_post_zero_value_journal(
        self, create_record, record_transaction
    ):
        create_record.return_value = SimpleNamespace(pk=10)
        order = self.make_order(cogs_posted=True, unit_cost="0.00")

        record_refunded_food_waste(
            order, SimpleNamespace(pk=1), SimpleNamespace(hotel=SimpleNamespace()),
            "No cost available",
        )

        record_transaction.assert_not_called()



class RefundShiftReconciliationTests(SimpleTestCase):
    @patch("restaurant.workflows.refund_order.Payment.objects.create")
    def test_refund_payment_is_excluded_from_originating_shift_and_keeps_actual_payout_method(
        self, create_payment
    ):
        shift = SimpleNamespace(pk=31)
        folio = SimpleNamespace(pk=42)
        order = SimpleNamespace(
            status="PAID",
            id=77,
            total_amount=Decimal("1250.00"),
            folio=folio,
            shift=shift,
        )
        user = SimpleNamespace(pk=9)
        account = SimpleNamespace(pk=15)

        from restaurant.workflows.refund_order import reverse_payment

        reverse_payment(
            order,
            user,
            method="TRANSFER",
            account=account,
            reference="BANK-REFUND-778",
            note="Refund sent by bank transfer",
        )

        create_payment.assert_called_once_with(
            folio=folio,
            amount=Decimal("-1250.00"),
            method="TRANSFER",
            account=account,
            shift=None,
            collected_by=user,
            reference="BANK-REFUND-778",
            note="Refund sent by bank transfer",
        )

    @patch("restaurant.workflows.refund_order.Payment.objects.create")
    def test_room_charge_refund_does_not_create_a_cash_payment(
        self, create_payment
    ):
        order = SimpleNamespace(status="CHARGED")

        from restaurant.workflows.refund_order import reverse_payment

        reverse_payment(order, SimpleNamespace(pk=9), method="CASH")

        create_payment.assert_not_called()


class PendingShiftHandoverPOSGuardTests(SimpleTestCase):
    databases = {"default"}

    @patch("core.services.operations.pos_flow.CashHandover.objects.filter")
    @patch("core.services.operations.pos_flow.Shift.objects.select_for_update")
    def test_pos_order_is_rejected_while_its_shift_handover_is_pending(
        self, select_for_update, handover_filter
    ):
        from core.services.operations.pos_flow import process_pos_order

        restaurant = SimpleNamespace(
            department_type="RESTAURANT",
            hotel_id=5,
            hotel=SimpleNamespace(pk=5),
        )
        user = SimpleNamespace(department=restaurant)
        shift = SimpleNamespace(pk=31)

        select_for_update.return_value.filter.return_value.first.return_value = shift
        handover_filter.return_value.exists.return_value = True

        with self.assertRaisesMessage(
            ValueError,
            "A cash handover is pending for this shift.",
        ):
            process_pos_order(
                user=user,
                cart={"items": {"12": {"qty": 1}}},
                settlement="PAY_NOW",
                payment_method="CASH",
            )

        select_for_update.return_value.filter.assert_called_once_with(
            user=user,
            department=restaurant,
            status="OPEN",
        )
        handover_filter.assert_called_once_with(
            shift=shift,
            from_user=user,
            status="PENDING",
        )

class PartialCashHandoverTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        from inventory.models import Department, Hotel, Organization
        from restaurant.models import Shift
        from core.models import CashHandover

        self.User = get_user_model()
        self.reverse = reverse
        self.CashHandover = CashHandover

        organization = Organization.objects.create(name="Partial Handover Org")
        self.hotel = Hotel.objects.create(
            organization=organization,
            name="Partial Handover Hotel",
        )
        self.department = Department.objects.create(
            hotel=self.hotel,
            code="PHR",
            name="Partial Handover Restaurant",
            department_type="RESTAURANT",
        )
        self.cashier = self.User.objects.create_user(
            username="partial_handover_cashier",
            password="test-password",
            role="RESTAURANT",
            hotel=self.hotel,
            department=self.department,
        )
        self.manager = self.User.objects.create_user(
            username="partial_handover_manager",
            password="test-password",
            role="MANAGER",
            hotel=self.hotel,
        )
        self.accountant = self.User.objects.create_user(
            username="partial_handover_accountant",
            password="test-password",
            role="ACCOUNTANT",
            hotel=self.hotel,
        )
        self.other_cashier = self.User.objects.create_user(
            username="partial_handover_other_cashier",
            password="test-password",
            role="RESTAURANT",
            hotel=self.hotel,
            department=self.department,
        )
        self.shift = Shift.objects.create(
            user=self.cashier,
            department=self.department,
            opening_cash=Decimal("1500.00"),
            status="OPEN",
        )

    def submit_partial_handover(self, amount="400.00"):
        self.client.force_login(self.cashier)
        return self.client.post(
            self.reverse("restaurant_partial_cash_handover", args=[self.shift.pk]),
            {
                "handover_amount": amount,
                "recipient": str(self.manager.pk),
            },
        )

    def test_partial_handover_is_accepted_without_closing_shift_and_reduces_till_balance(self):
        response = self.submit_partial_handover()
        handover = self.CashHandover.objects.get()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            self.reverse("restaurant_shift_detail", args=[self.shift.pk]),
        )
        self.assertEqual(handover.custody_type, "PARTIAL")
        self.assertEqual(handover.expected_amount, Decimal("400.00"))
        self.assertEqual(handover.sender_count, Decimal("400.00"))
        self.assertEqual(handover.status, "PENDING")

        self.shift.refresh_from_db()
        self.assertEqual(self.shift.status, "OPEN")

        self.client.force_login(self.manager)
        accept_response = self.client.post(
            self.reverse("cash_handover_accept", args=[handover.pk]),
            {"recipient_count": "400.00"},
        )
        handover.refresh_from_db()
        self.shift.refresh_from_db()

        self.assertEqual(accept_response.status_code, 302)
        self.assertEqual(
            accept_response.url,
            self.reverse("restaurant_shift_detail", args=[self.shift.pk]),
        )
        self.assertEqual(handover.status, "ACCEPTED")
        self.assertEqual(self.shift.status, "OPEN")

        self.client.force_login(self.cashier)
        detail = self.client.get(
            self.reverse("restaurant_shift_detail", args=[self.shift.pk])
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["partial_cash_handed_over"], Decimal("400.00"))
        self.assertEqual(detail.context["expected_cash"], Decimal("1100.00"))

    def test_manager_can_accept_pending_cash_custody_from_detail_workflow(self):
        from core.services.cash.handover import create_handover

        handover = create_handover(
            from_user=self.cashier,
            to_user=self.manager,
            department=self.department,
            expected_amount=Decimal("900.00"),
            sender_count=Decimal("900.00"),
            shift=self.shift,
            custody_type="CUSTODY",
        )

        self.client.force_login(self.manager)
        dashboard = self.client.get(self.reverse("cash_custody_dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "Count & Accept", html=True)
        self.assertContains(
            dashboard,
            self.reverse("cash_handover_accept", args=[handover.pk]),
        )

        detail = self.client.get(
            self.reverse("cash_custody_detail", args=[handover.pk])
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Accept Custody")
        self.assertContains(
            detail,
            self.reverse("cash_handover_accept", args=[handover.pk]),
        )

        accept_response = self.client.post(
            self.reverse("cash_handover_accept", args=[handover.pk]),
            {"recipient_count": "900.00"},
        )
        handover.refresh_from_db()
        self.shift.refresh_from_db()

        self.assertEqual(accept_response.status_code, 302)
        self.assertEqual(handover.status, "ACCEPTED")
        self.assertIsNotNone(handover.accepted_at)
        self.assertEqual(handover.recipient_count, Decimal("900.00"))
        self.assertEqual(self.shift.status, "CLOSED")

    def test_sender_can_cancel_pending_cash_custody_and_keeps_shift_open(self):
        from core.services.cash.handover import create_handover

        handover = create_handover(
            from_user=self.cashier,
            to_user=self.manager,
            department=self.department,
            expected_amount=Decimal("900.00"),
            sender_count=Decimal("900.00"),
            shift=self.shift,
            custody_type="CUSTODY",
        )

        self.client.force_login(self.cashier)
        detail = self.client.get(
            self.reverse("restaurant_shift_detail", args=[self.shift.pk])
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Cancel pending handover")

        response = self.client.post(
            self.reverse("cash_handover_cancel", args=[handover.pk])
        )
        handover.refresh_from_db()
        self.shift.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "CANCELLED")
        self.assertEqual(self.shift.status, "OPEN")

    def test_only_sender_can_cancel_pending_cash_custody(self):
        from core.services.cash.handover import create_handover

        handover = create_handover(
            from_user=self.cashier,
            to_user=self.manager,
            department=self.department,
            expected_amount=Decimal("900.00"),
            sender_count=Decimal("900.00"),
            shift=self.shift,
            custody_type="CUSTODY",
        )

        # Another Restaurant user is authorized to reach this endpoint,
        # but must not cancel a handover they did not create.
        self.client.force_login(self.other_cashier)
        response = self.client.post(
            self.reverse("cash_handover_cancel", args=[handover.pk])
        )

        handover.refresh_from_db()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(handover.status, "PENDING")

    def test_partial_handover_cannot_exceed_available_till_cash(self):
        response = self.submit_partial_handover(amount="1500.01")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "at most the available expected till cash")
        self.assertFalse(self.CashHandover.objects.filter(shift=self.shift).exists())

        self.shift.refresh_from_db()
        self.assertEqual(self.shift.status, "OPEN")

    def test_partial_handover_can_only_be_sent_to_manager_or_accountant(self):
        self.client.force_login(self.cashier)
        response = self.client.post(
            self.reverse("restaurant_partial_cash_handover", args=[self.shift.pk]),
            {
                "handover_amount": "400.00",
                "recipient": str(self.other_cashier.pk),
            },
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.CashHandover.objects.filter(shift=self.shift).exists())

    def test_accountant_can_accept_partial_handover_without_receiving_a_new_shift(self):
        self.client.force_login(self.cashier)
        response = self.client.post(
            self.reverse("restaurant_partial_cash_handover", args=[self.shift.pk]),
            {
                "handover_amount": "300.00",
                "recipient": str(self.accountant.pk),
            },
        )
        handover = self.CashHandover.objects.get()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.to_user_id, self.accountant.pk)

        self.client.force_login(self.accountant)
        accept_response = self.client.post(
            self.reverse("cash_handover_accept", args=[handover.pk]),
            {"recipient_count": "300.00"},
        )
        handover.refresh_from_db()
        self.shift.refresh_from_db()

        self.assertEqual(accept_response.status_code, 302)
        self.assertEqual(
            accept_response.url,
            self.reverse("cash_custody_detail", args=[handover.pk]),
        )
        self.assertEqual(handover.status, "ACCEPTED")
        self.assertEqual(self.shift.status, "OPEN")

    def test_sender_can_cancel_pending_partial_handover_and_restore_till_balance(self):
        self.submit_partial_handover()
        handover = self.CashHandover.objects.get()

        self.client.force_login(self.cashier)
        response = self.client.post(
            self.reverse("restaurant_partial_cash_handover_cancel", args=[handover.pk])
        )
        handover.refresh_from_db()
        self.shift.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(handover.status, "CANCELLED")
        self.assertEqual(self.shift.status, "OPEN")

        detail = self.client.get(
            self.reverse("restaurant_shift_detail", args=[self.shift.pk])
        )
        self.assertEqual(detail.context["partial_cash_handed_over"], Decimal("0.00"))
        self.assertEqual(detail.context["expected_cash"], Decimal("1500.00"))

    def test_final_shift_handover_uses_cash_remaining_after_partial_handover(self):
        self.submit_partial_handover(amount="400.00")
        partial = self.CashHandover.objects.get(custody_type="PARTIAL")

        self.client.force_login(self.manager)
        self.client.post(
            self.reverse("cash_handover_accept", args=[partial.pk]),
            {"recipient_count": "400.00"},
        )
        self.shift.refresh_from_db()
        self.assertEqual(self.shift.status, "OPEN")

        self.client.force_login(self.cashier)
        close_response = self.client.post(
            self.reverse("restaurant_shift_close"),
            {
                "sender_count": "1100.00",
                "recipient": str(self.manager.pk),
            },
        )
        self.assertEqual(close_response.status_code, 302)

        final_handover = self.CashHandover.objects.get(
            shift=self.shift,
            custody_type="CUSTODY",
        )
        self.assertEqual(final_handover.expected_amount, Decimal("1100.00"))
        self.assertEqual(final_handover.sender_count, Decimal("1100.00"))

        self.client.force_login(self.manager)
        self.client.post(
            self.reverse("cash_handover_accept", args=[final_handover.pk]),
            {"recipient_count": "1100.00"},
        )
        self.shift.refresh_from_db()
        self.assertEqual(self.shift.status, "CLOSED")
        self.assertEqual(self.shift.closing_cash, Decimal("1100.00"))

    def test_partial_handover_variance_keeps_shift_open_and_blocks_final_close(self):
        self.submit_partial_handover()
        handover = self.CashHandover.objects.get()

        self.client.force_login(self.manager)
        response = self.client.post(
            self.reverse("cash_handover_accept", args=[handover.pk]),
            {
                "recipient_count": "390.00",
                "variance_note": "Ten naira difference on the independent count.",
            },
        )
        handover.refresh_from_db()
        self.shift.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            self.reverse("cash_custody_detail", args=[handover.pk]),
        )
        self.assertEqual(handover.status, "VARIANCE")
        self.assertEqual(self.shift.status, "OPEN")

        self.client.force_login(self.cashier)
        detail = self.client.get(
            self.reverse("restaurant_shift_detail", args=[self.shift.pk])
        )
        self.assertEqual(detail.context["expected_cash"], Decimal("1100.00"))

        close_response = self.client.post(self.reverse("restaurant_shift_close"), {})
        self.assertEqual(close_response.status_code, 302)
        self.assertEqual(
            close_response.url,
            self.reverse("restaurant_shift_detail", args=[self.shift.pk]),
        )
        self.shift.refresh_from_db()
        self.assertEqual(self.shift.status, "OPEN")


class SnackPOSInventoryRoutingTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from inventory.models import Department, Hotel, Organization, Product
        from billing.models import Folio
        from restaurant.models import MenuItem, POSOrder, POSOrderItem

        self.User = get_user_model()
        organization = Organization.objects.create(name="Snack POS Org")
        self.hotel = Hotel.objects.create(organization=organization, name="Snack POS Hotel")
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="SNR", name="Snack POS Restaurant", department_type="RESTAURANT"
        )
        self.kitchen = Department.objects.create(
            hotel=self.hotel, code="SNK", name="Snack POS Kitchen", department_type="KITCHEN"
        )
        self.user = self.User.objects.create_user(
            username="snack_pos_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.product = Product.objects.create(
            hotel=self.hotel, name="Samosa POS", sku="SNACK-POS-SAMOSA",
            product_type="SNACK", usage_type="RESALE", base_unit="pcs",
            price=Decimal("500.00"),
        )
        self.menu_item = MenuItem.objects.create(
            name="Samosa POS", product=self.product, price=Decimal("500.00")
        )
        self.folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        self.order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.user, folio=self.folio,
        )
        POSOrderItem.objects.create(
            order=self.order, menu_item=self.menu_item, quantity=2, price=Decimal("500.00")
        )

    @patch("restaurant.models.stock_out")
    @patch("restaurant.models.Charge.objects.create")
    @patch("restaurant.models.KitchenTicket.objects.create")
    def test_snack_sale_deducts_restaurant_stock_without_creating_kitchen_ticket(
        self, create_ticket, create_charge, stock_out
    ):
        stock_out.return_value = {"total_cost": Decimal("250.00")}

        self.order.charge_order()

        stock_out.assert_called_once()
        self.assertEqual(stock_out.call_args.kwargs["department"], self.restaurant)
        create_ticket.assert_not_called()
        create_charge.assert_called_once()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "CHARGED")
        self.assertEqual(self.menu_item.category, "FOOD")

class RefundedSnackWasteAccountingTests(SimpleTestCase):
    @patch("restaurant.workflows.refund_order.record_transaction")
    @patch("kitchen.models.KitchenSpoilageRecord.objects.create")
    def test_refunded_snack_waste_is_audited_under_restaurant_custody(
        self, create_record, record_transaction
    ):
        from restaurant.workflows.refund_order import record_refunded_food_waste

        kitchen = SimpleNamespace(hotel=SimpleNamespace())
        restaurant = SimpleNamespace(name="Restaurant")
        product = SimpleNamespace(
            product_type="SNACK",
            name="Samosa",
            is_stock_item=lambda: True,
        )
        item = SimpleNamespace(
            pk=91,
            menu_item=SimpleNamespace(product=product),
            cost_at_sale=Decimal("75.00"),
            quantity=2,
        )
        order = SimpleNamespace(
            id=92,
            is_cogs_posted=True,
            items=SimpleNamespace(select_related=lambda *args, **kwargs: [item]),
        )
        create_record.return_value = SimpleNamespace(pk=93)

        record_refunded_food_waste(
            order,
            SimpleNamespace(pk=9),
            kitchen,
            "Customer returned prepared snack",
            restaurant=restaurant,
        )

        self.assertIs(create_record.call_args.kwargs["department"], restaurant)
        self.assertEqual(create_record.call_args.kwargs["product"], product)
        self.assertEqual(create_record.call_args.kwargs["cost_amount"], Decimal("150.00"))
        self.assertEqual(
            record_transaction.call_args.kwargs["credit_system_key"],
            "cost_of_goods_sold",
        )


class RestaurantSpoilageApprovalTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from inventory.models import Department, Hotel, Organization, Product, Stock
        from restaurant.models import RestaurantSpoilageRecord

        User = get_user_model()
        org = Organization.objects.create(name="Restaurant Spoilage Org")
        self.hotel = Hotel.objects.create(organization=org, name="Restaurant Spoilage Hotel")
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="RSP", name="Spoilage Restaurant",
            department_type="RESTAURANT",
        )
        self.cashier = User.objects.create_user(
            username="spoilage_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.manager = User.objects.create_user(
            username="spoilage_manager", password="test-password",
            role="MANAGER", hotel=self.hotel,
        )
        self.product = Product.objects.create(
            hotel=self.hotel, name="Cola Can", sku="SPOILAGE-COLA",
            product_type="DRINK", usage_type="RESALE", base_unit="can",
            price=Decimal("500.00"), cost_price=Decimal("250.00"),
        )
        self.stock = Stock.objects.create(
            product=self.product, department=self.restaurant, quantity=Decimal("12"),
        )
        self.Record = RestaurantSpoilageRecord

    def report_spoilage(self):
        self.client.force_login(self.cashier)
        return self.client.post("/restaurant/spoilage/", {
            "product": self.product.pk,
            "quantity": "2",
            "reason_code": "OPENED",
            "notes": "Can opened during service",
        })

    def test_report_stays_pending_without_stock_or_accounting_mutation(self):
        from unittest.mock import patch

        with patch("restaurant.views.stock_out") as stock_out:
            response = self.report_spoilage()
        self.assertEqual(response.status_code, 302)
        record = self.Record.objects.get()
        self.assertEqual(record.status, "PENDING")
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("12"))
        stock_out.assert_not_called()
        self.assertIsNone(record.stock_movement_id)
        self.assertEqual(record.cost_amount, Decimal("0.00"))

    @patch("accounting.services.journal.post_journal_entry")
    @patch("accounting.services.journal.get_system_account")
    @patch("restaurant.views.stock_out")
    def test_manager_approval_deducts_stock_and_posts_spoilage_journal(
        self, stock_out_mock, get_account, post_journal
    ):
        from inventory.models import StockMovement

        self.report_spoilage()
        record = self.Record.objects.get()
        movement = StockMovement.objects.create(
            product=self.product,
            from_department=self.restaurant,
            quantity=Decimal("2"),
            movement_type="OUT",
            created_by=self.manager,
            reference=f"RESTAURANT-SPOILAGE-{record.pk}",
        )
        stock_out_mock.return_value = {
            "movement": movement,
            "total_cost": Decimal("500.00"),
            "uncosted_quantity": Decimal("0"),
        }
        expense = SimpleNamespace(pk=1)
        inventory = SimpleNamespace(pk=2)
        get_account.side_effect = [expense, inventory]
        from accounting.models import JournalEntry
        from django.utils import timezone

        journal = JournalEntry.objects.create(
            hotel=self.hotel,
            date=timezone.localdate(),
            description="Test Restaurant spoilage journal",
            reference=f"RESTAURANT-SPOILAGE-{record.pk}",
            entry_type="NORMAL",
            created_by=self.manager,
        )
        post_journal.return_value = journal

        self.client.force_login(self.manager)
        response = self.client.post(
            f"/restaurant/spoilage/{record.pk}/review/",
            {"decision": "APPROVE", "review_note": "Verified"},
        )

        self.assertEqual(response.status_code, 302)
        stock_out_mock.assert_called_once()
        self.assertEqual(stock_out_mock.call_args.kwargs["department"], self.restaurant)
        self.assertEqual(stock_out_mock.call_args.kwargs["quantity"], Decimal("2"))
        post_journal.assert_called_once()
        journal_kwargs = post_journal.call_args.kwargs
        self.assertEqual(journal_kwargs["reference"], f"RESTAURANT-SPOILAGE-{record.pk}")
        self.assertEqual(journal_kwargs["lines"][0]["debit"], Decimal("500.00"))
        self.assertEqual(journal_kwargs["lines"][1]["credit"], Decimal("500.00"))
        record.refresh_from_db()
        self.assertEqual(record.status, "APPROVED")
        self.assertEqual(record.cost_amount, Decimal("500.00"))
        self.assertEqual(record.stock_movement_id, movement.pk)
        self.assertEqual(record.journal_entry_id, journal.pk)

    def test_reporter_cannot_approve_own_report(self):
        from django.core.exceptions import PermissionDenied

        self.report_spoilage()
        record = self.Record.objects.get()
        self.client.force_login(self.cashier)
        response = self.client.post(
            f"/restaurant/spoilage/{record.pk}/review/",
            {"decision": "APPROVE"},
        )
        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.status, "PENDING")

    def test_rejection_does_not_deduct_stock(self):
        from unittest.mock import patch

        self.report_spoilage()
        record = self.Record.objects.get()
        self.client.force_login(self.manager)
        with patch("restaurant.views.stock_out") as stock_out:
            response = self.client.post(
                f"/restaurant/spoilage/{record.pk}/review/",
                {"decision": "REJECT", "review_note": "Not sufficiently documented"},
            )
        self.assertEqual(response.status_code, 302)
        stock_out.assert_not_called()
        record.refresh_from_db()
        self.assertEqual(record.status, "REJECTED")
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("12"))


class MealCombinationPOSInventoryTests(TestCase):
    def setUp(self):
        from decimal import Decimal
        from django.contrib.auth import get_user_model
        from inventory.models import (
            Department, Hotel, Organization, Product, Stock, StockCostLayer,
        )
        from billing.models import Folio
        from restaurant.models import MenuItem, POSOrder, POSOrderItem
        from kitchen.models import MealCombination, MealCombinationComponent

        User = get_user_model()
        organization = Organization.objects.create(name="Meal Combo POS Org")
        self.hotel = Hotel.objects.create(
            organization=organization, name="Meal Combo POS Hotel"
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="MCR", name="Meal Combo Restaurant",
            department_type="RESTAURANT",
        )
        self.kitchen = Department.objects.filter(
            hotel=self.hotel,
            department_type="KITCHEN",
            is_active=True,
        ).order_by("pk").first()
        if self.kitchen is None:
            self.kitchen = Department.objects.create(
                hotel=self.hotel, code="MCK", name="Meal Combo Kitchen",
                department_type="KITCHEN",
            )
        self.cashier = User.objects.create_user(
            username="meal_combo_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )

        self.combo = Product.objects.create(
            hotel=self.hotel, name="Egusi and Fish Combo",
            sku="POS-MEAL-COMBO", product_type="FOOD",
            usage_type="RESALE", base_unit="portion",
            price=Decimal("6500.00"),
        )
        self.components = []
        for name, sku, unit_cost in (
            ("Egusi Soup", "POS-COMP-EGUSI", Decimal("120.0000")),
            ("Semo", "POS-COMP-SEMO", Decimal("40.0000")),
            ("Fish Portion", "POS-COMP-FISH", Decimal("300.0000")),
        ):
            product = Product.objects.create(
                hotel=self.hotel, name=name, sku=sku,
                product_type="FOOD", usage_type="RESALE",
                base_unit="portion",
            )
            Stock.objects.create(
                product=product, department=self.kitchen,
                quantity=Decimal("5.000"),
            )
            StockCostLayer.objects.create(
                product=product, department=self.kitchen,
                quantity_received=Decimal("5.000"),
                quantity_remaining=Decimal("5.000"),
                unit_cost=unit_cost,
            )
            product.departments.add(self.kitchen)
            self.components.append((product, unit_cost))

        combination = MealCombination.objects.create(product=self.combo)
        for order, (product, _unit_cost) in enumerate(self.components, start=1):
            MealCombinationComponent.objects.create(
                combination=combination,
                component_product=product,
                display_order=order,
            )

        self.menu_item = MenuItem.objects.create(
            name="Egusi and Fish Combo", product=self.combo,
            price=Decimal("6500.00"),
        )
        folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        self.order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.cashier, folio=folio,
        )
        POSOrderItem.objects.create(
            order=self.order, menu_item=self.menu_item,
            quantity=2, price=Decimal("6500.00"),
        )

    def test_combo_charge_consumes_each_component_fifo_and_records_snapshot(self):
        from inventory.models import Stock
        from kitchen.models import KitchenTicketItem, MealCombinationTicketComponent

        self.order.charge_order()

        self.order.refresh_from_db()
        line = self.order.items.get()
        self.assertEqual(self.order.status, "CHARGED")
        self.assertEqual(line.cost_at_sale, Decimal("460.000000"))
        self.assertEqual(line.precooked_quantity, 2)
        self.assertEqual(line.fresh_quantity, 0)

        ticket_item = KitchenTicketItem.objects.get(ticket__order=self.order)
        self.assertEqual(ticket_item.fulfillment_source, "COMBINATION")
        self.assertEqual(ticket_item.quantity, 2)
        self.assertEqual(
            MealCombinationTicketComponent.objects.filter(ticket_item=ticket_item).count(),
            3,
        )
        for product, _unit_cost in self.components:
            stock = Stock.objects.get(product=product, department=self.kitchen)
            self.assertEqual(stock.quantity, Decimal("3.000"))
        self.assertFalse(
            Stock.objects.filter(product=self.combo, department=self.kitchen).exists()
        )

    def test_unprepared_refund_restores_component_stock_and_fifo_cost(self):
        from inventory.models import Stock, StockCostLayer
        from restaurant.workflows.refund_order import restore_inventory

        self.order.charge_order()
        restore_inventory(
            self.order, self.cashier, self.kitchen, self.restaurant,
            include_food=True,
        )

        for product, unit_cost in self.components:
            stock = Stock.objects.get(product=product, department=self.kitchen)
            self.assertEqual(stock.quantity, Decimal("5.000"))
            restored_layer = StockCostLayer.objects.filter(
                product=product, department=self.kitchen,
                source_reference__startswith=f"POS-REFUND-{self.order.id}-COMBO-",
            ).order_by("-pk").first()
            self.assertIsNotNone(restored_layer)
            self.assertEqual(restored_layer.unit_cost, unit_cost)

    def test_combo_charge_rejects_insufficient_component_stock_atomically(self):
        from django.core.exceptions import ValidationError
        from inventory.models import Stock
        from kitchen.models import KitchenTicket

        product, _unit_cost = self.components[1]
        Stock.objects.filter(product=product, department=self.kitchen).update(
            quantity=Decimal("1.000")
        )

        with self.assertRaises(ValidationError):
            self.order.charge_order()

        self.assertEqual(self.order.items.get().cost_at_sale, Decimal("0.000000"))
        self.assertFalse(KitchenTicket.objects.filter(order=self.order).exists())
        for component, _cost in self.components:
            self.assertTrue(
                Stock.objects.filter(
                    product=component, department=self.kitchen,
                    quantity=Decimal("5.000") if component != product else Decimal("1.000"),
                ).exists()
            )

    def test_combo_component_cost_is_posted_as_finished_food_cogs(self):
        from unittest.mock import patch
        from accounting.services.postings.cogs import post_cogs_for_order

        self.order.charge_order()
        with patch("accounting.services.postings.cogs.record_transaction") as record:
            result = post_cogs_for_order(self.order)

        self.assertEqual(result["food_cogs"], Decimal("920.00"))
        record.assert_called_once()
        self.assertEqual(record.call_args.kwargs["amount"], Decimal("920.00"))
        self.assertEqual(
            record.call_args.kwargs["reference"],
            f"FOOD-COGS-{self.order.pk}",
        )

    def test_prepared_waste_refund_does_not_restore_combo_components(self):
        from inventory.models import Stock
        from restaurant.workflows.refund_order import restore_inventory

        self.order.charge_order()
        restore_inventory(
            self.order, self.cashier, self.kitchen, self.restaurant,
            include_food=False,
        )

        for product, _unit_cost in self.components:
            stock = Stock.objects.get(product=product, department=self.kitchen)
            self.assertEqual(stock.quantity, Decimal("3.000"))


    def test_combo_mixes_prepared_component_with_fresh_recipe_component(self):
        from kitchen.models import (
            KitchenTicketItem, MealCombinationTicketComponent, Recipe,
            RecipeVersion, RecipeVersionItem, RecipeIngredientReservation,
        )
        from inventory.models import Stock, StockCostLayer, Product
        from restaurant.models import MenuItem

        egusi, _ = self.components[0]
        Stock.objects.filter(product=egusi, department=self.kitchen).update(
            quantity=Decimal("1.000")
        )
        StockCostLayer.objects.filter(
            product=egusi, department=self.kitchen
        ).update(
            quantity_received=Decimal("1.000"),
            quantity_remaining=Decimal("1.000"),
        )

        raw = Product.objects.create(
            hotel=self.hotel,
            name="Fresh Egusi Test Ingredient",
            sku="POS-COMBO-FRESH-EGUSI-RAW",
            product_type="RAW",
            base_unit="kg",
            cost_price=Decimal("25.00"),
        )
        raw.departments.add(self.kitchen)
        Stock.objects.create(
            product=raw, department=self.kitchen, quantity=Decimal("10.000")
        )
        StockCostLayer.objects.create(
            product=raw, department=self.kitchen,
            quantity_received=Decimal("10.000"),
            quantity_remaining=Decimal("10.000"),
            unit_cost=Decimal("25.0000"),
        )
        recipe = Recipe.objects.create(name="Fresh Egusi Test Recipe", product=egusi)
        version = RecipeVersion.objects.create(
            recipe=recipe, version_number=1, status="APPROVED",
            created_by=self.cashier, approved_by=self.cashier,
        )
        RecipeVersionItem.objects.create(
            recipe_version=version, ingredient=raw,
            quantity=Decimal("1.000"), unit="kg",
        )
        recipe.active_version = version
        recipe.save(update_fields=["active_version"])
        MenuItem.objects.create(
            name=egusi.name, product=egusi, price=Decimal("100.00")
        )

        self.order.charge_order()

        parent = KitchenTicketItem.objects.get(
            ticket__order=self.order,
            fulfillment_source="COMBINATION",
        )
        snapshot = MealCombinationTicketComponent.objects.get(
            ticket_item=parent, component_product=egusi
        )
        self.assertEqual(snapshot.prepared_quantity, Decimal("1.000"))
        self.assertEqual(snapshot.fresh_quantity, Decimal("1.000"))
        self.assertEqual(snapshot.source, "MIXED")

        child = KitchenTicketItem.objects.get(parent_combination_item=parent)
        self.assertEqual(child.menu_item.product, egusi)
        self.assertEqual(child.quantity, 1)
        self.assertEqual(child.fulfillment_source, "MADE_TO_ORDER")
        self.assertEqual(
            RecipeIngredientReservation.objects.filter(
                ticket_item=child, status="RESERVED"
            ).count(),
            1,
        )
        self.order.refresh_from_db()
        self.assertEqual(
            self.order.items.get().cost_at_sale,
            Decimal("400.000000"),
        )

        # A restock refund restores only the one prepared Egusi portion;
        # the fresh portion is represented by its separately released hold.
        from restaurant.workflows.refund_order import restore_inventory
        from kitchen.services.pos_fulfillment import release_recipe_reservations
        restore_inventory(
            self.order, self.cashier, self.kitchen, self.restaurant,
            include_food=True,
        )
        egusi_stock = Stock.objects.get(product=egusi, department=self.kitchen)
        self.assertEqual(egusi_stock.quantity, Decimal("1.000"))
        release_recipe_reservations(ticket_item=child)
        self.assertEqual(
            RecipeIngredientReservation.objects.get(ticket_item=child).status,
            "RELEASED",
        )


class POSOrderPaymentSummaryTests(SimpleTestCase):
    @patch("restaurant.views.Charge.objects.filter")
    @patch("billing.services.charge_allocations.charge_outstanding")
    def test_fully_allocated_charge_is_paid_even_if_order_status_is_charged(
        self, charge_outstanding, charge_filter
    ):
        from restaurant.views import _pos_order_payment_summary

        charge = SimpleNamespace(pk=91)
        charge_filter.return_value.first.return_value = charge
        charge_outstanding.return_value = Decimal("0.00")
        order = SimpleNamespace(
            pk=62,
            folio=SimpleNamespace(pk=218),
            department=SimpleNamespace(pk=3),
            total_amount=Decimal("11500.00"),
            status="CHARGED",
        )

        summary = _pos_order_payment_summary(order)

        self.assertEqual(summary["paid_amount"], Decimal("11500.00"))
        self.assertEqual(summary["outstanding_amount"], Decimal("0.00"))
        self.assertEqual(summary["display_status"], "PAID")

    @patch("restaurant.views.Charge.objects.filter")
    @patch("billing.services.charge_allocations.charge_outstanding")
    def test_partially_allocated_charge_reports_paid_and_outstanding_amounts(
        self, charge_outstanding, charge_filter
    ):
        from restaurant.views import _pos_order_payment_summary

        charge_filter.return_value.first.return_value = SimpleNamespace(pk=92)
        charge_outstanding.return_value = Decimal("4500.00")
        order = SimpleNamespace(
            pk=63,
            folio=SimpleNamespace(pk=218),
            department=SimpleNamespace(pk=3),
            total_amount=Decimal("11500.00"),
            status="CHARGED",
        )

        summary = _pos_order_payment_summary(order)

        self.assertEqual(summary["paid_amount"], Decimal("7000.00"))
        self.assertEqual(summary["outstanding_amount"], Decimal("4500.00"))
        self.assertEqual(summary["display_status"], "PARTIALLY PAID")


class CashRefundShiftAccountingTests(SimpleTestCase):
    def test_cash_refund_payment_is_attached_to_original_shift(self):
        from unittest.mock import patch
        from restaurant.workflows.refund_order import reverse_payment

        shift = SimpleNamespace(pk=17)
        order = SimpleNamespace(
            id=81,
            status="PAID",
            total_amount=Decimal("2400.00"),
            shift=shift,
            folio=SimpleNamespace(pk=9),
        )
        cashier = SimpleNamespace(pk=5)
        cash_account = SimpleNamespace(pk=22)

        with patch("restaurant.workflows.refund_order.Payment.objects.create") as create_payment:
            reverse_payment(
                order,
                cashier,
                amount=Decimal("2400.00"),
                method="CASH",
                account=cash_account,
                reference="CASH-REFUND-POS-81",
            )

        values = create_payment.call_args.kwargs
        self.assertEqual(values["amount"], Decimal("-2400.00"))
        self.assertEqual(values["method"], "CASH")
        self.assertEqual(values["shift"], shift)
        self.assertEqual(values["account"], cash_account)

    def test_cash_refund_revenue_reversal_credits_cash_account(self):
        from unittest.mock import patch
        from restaurant.workflows.refund_order import reverse_revenue

        hotel = SimpleNamespace(id=3, pk=3)
        cashier = SimpleNamespace(pk=5)
        cash_account = SimpleNamespace(
            pk=22,
            hotel_id=3,
            account_type="cash",
            is_active=True,
            allow_posting=True,
        )
        order = SimpleNamespace(
            id=81,
            status="PAID",
            total_amount=Decimal("2400.00"),
        )

        with patch("restaurant.workflows.refund_order.record_transaction") as record:
            reverse_revenue(
                order,
                hotel,
                cashier,
                refund_account=cash_account,
                amount=Decimal("2400.00"),
                refund_method="CASH",
            )

        self.assertEqual(record.call_args.kwargs["credit_account"], cash_account)
        self.assertEqual(record.call_args.kwargs["amount"], Decimal("2400.00"))


class WaitingOrderCancellationRoutingTests(TestCase):
    def setUp(self):
        from accounts.models import User
        from billing.models import Charge, ChargePaymentAllocation, Folio, Payment
        from inventory.models import Department, Hotel, Organization, Product
        from restaurant.models import MenuItem, POSOrder, POSOrderItem, Shift
        from kitchen.models import KitchenTicket

        organization = Organization.objects.create(name="Waiting Cancel Org")
        self.hotel = Hotel.objects.create(organization=organization, name="Waiting Cancel Hotel")
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="WCR", name="Waiting Cancel Restaurant",
            department_type="RESTAURANT",
        )
        self.kitchen = Department.objects.create(
            hotel=self.hotel, code="WCK", name="Waiting Cancel Kitchen",
            department_type="KITCHEN",
        )
        self.cashier = User.objects.create_user(
            username="waiting_cancel_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.shift = Shift.objects.create(
            user=self.cashier, department=self.restaurant, opening_cash=Decimal("0.00"),
        )
        self.product = Product.objects.create(
            hotel=self.hotel, name="Waiting meal", sku="WAITING-MEAL",
            product_type="FOOD", usage_type="RESALE",
            base_unit="portion", price=Decimal("2400.00"),
        )
        self.product.departments.add(self.restaurant)
        self.menu_item = MenuItem.objects.create(
            product=self.product, name="Waiting meal", price=Decimal("2400.00"),
        )
        self.folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        self.order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.cashier, folio=self.folio,
            shift=self.shift, total_amount=Decimal("2400.00"), status="PAID",
        )
        POSOrderItem.objects.create(
            order=self.order, menu_item=self.menu_item,
            quantity=1, price=Decimal("2400.00"),
        )
        self.charge = Charge.objects.create(
            folio=self.folio, description="Restaurant Order",
            department=self.restaurant, amount=Decimal("2400.00"),
            reference=f"POS-{self.order.pk}",
        )
        self.ticket = KitchenTicket.objects.create(order=self.order)
        self.Payment = Payment
        self.ChargePaymentAllocation = ChargePaymentAllocation

    def _add_receipt(self, method):
        payment = self.Payment.objects.create(
            folio=self.folio, amount=Decimal("2400.00"),
            allocation_tracking_enabled=True, applied_amount=Decimal("2400.00"),
            method=method, reference=f"POS-{self.order.pk}",
            collected_by=self.cashier, shift=self.shift,
        )
        self.ChargePaymentAllocation.objects.create(
            charge=self.charge, payment=payment,
            amount=Decimal("2400.00"), allocation_type="POS_DIRECT",
            created_by=self.cashier,
        )
        return payment

    def test_cashier_cash_cancellation_uses_original_shift_refund(self):
        from unittest.mock import patch
        self._add_receipt("CASH")
        self.client.force_login(self.cashier)

        with patch("accounting.services.journal.get_system_account") as get_cash:
            with patch("restaurant.workflows.refund_order.refund_order") as refund:
                get_cash.return_value = SimpleNamespace(account_type="cash")
                response = self.client.post(
                    f"/restaurant/orders/{self.order.pk}/cancel/",
                    {"reason": "Guest changed the order"},
                )

        self.assertEqual(response.status_code, 302)
        refund.assert_called_once()
        self.assertEqual(refund.call_args.kwargs["refund_method"], "CASH")
        self.assertEqual(refund.call_args.kwargs["refund_amount"], Decimal("2400.00"))

    def test_pos_cancellation_creates_existing_management_refund_request(self):
        from unittest.mock import patch
        self._add_receipt("POS")
        self.client.force_login(self.cashier)

        with patch("billing.workflows.refunds.create_refund_request") as create_request:
            create_request.return_value = SimpleNamespace(pk=72)
            response = self.client.post(
                f"/restaurant/orders/{self.order.pk}/cancel/",
                {"reason": "Guest changed the order"},
            )

        self.assertEqual(response.status_code, 302)
        create_request.assert_called_once()
        self.assertEqual(create_request.call_args.kwargs["source_type"], "POS_ORDER")
        self.assertEqual(create_request.call_args.kwargs["pos_order"], self.order)

        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, "CANCELLED")


class DeferredWalkinPOSFlowTests(TestCase):
    def setUp(self):
        from accounts.models import User
        from inventory.models import Department, Hotel, Organization, Product
        from restaurant.models import MenuItem, Shift

        organization = Organization.objects.create(name="Deferred Walk-in Org")
        self.hotel = Hotel.objects.create(
            organization=organization,
            name="Deferred Walk-in Hotel",
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel,
            code="DWI",
            name="Deferred Walk-in Restaurant",
            department_type="RESTAURANT",
        )
        self.cashier = User.objects.create_user(
            username="deferred_walkin_cashier",
            password="test-password",
            role="RESTAURANT",
            hotel=self.hotel,
            department=self.restaurant,
        )
        product = Product.objects.create(
            hotel=self.hotel,
            name="Service Item",
            sku="DEFERRED-SERVICE-001",
            product_type="SERVICE",
            usage_type="INTERNAL",
            base_unit="item",
            price=Decimal("500.00"),
        )
        product.departments.add(self.restaurant)
        self.menu_item = MenuItem.objects.create(
            product=product,
            name="Service Item",
            price=Decimal("500.00"),
        )
        self.shift = Shift.objects.create(
            user=self.cashier,
            department=self.restaurant,
            opening_cash=Decimal("0.00"),
            status="OPEN",
        )

    @patch("core.services.operations.pos_flow.record_transaction")
    @patch("core.services.operations.pos_flow.finalize_order")
    @patch("core.services.operations.pos_flow.get_current_business_day", return_value=None)
    def test_defer_payment_creates_walkin_charge_without_receiving_money(
        self, _business_day, finalize_order_mock, record_transaction_mock
    ):
        from core.services.operations.pos_flow import process_pos_order
        from restaurant.models import POSOrder
        from billing.models import Payment, Folio

        order = process_pos_order(
            user=self.cashier,
            cart={"items": {str(self.menu_item.pk): {"qty": 1}}},
            settlement="DEFER",
            payment_method=None,
        )

        order.refresh_from_db()
        self.assertEqual(order.folio.folio_type, "WALKIN")
        self.assertEqual(order.status, "CHARGED")
        self.assertEqual(order.total_amount, Decimal("500.00"))
        self.assertTrue(
            order.folio.charges.filter(reference=f"POS-{order.pk}").exists()
        )
        self.assertFalse(Payment.objects.filter(folio=order.folio).exists())
        record_transaction_mock.assert_called_once()
        posting = record_transaction_mock.call_args.kwargs
        self.assertEqual(posting["debit_system_key"], "accounts_receivable")
        self.assertEqual(posting["credit_system_key"], "restaurant_revenue")
        self.assertEqual(posting["reference"], f"POS-{order.pk}")
        self.assertIn("Deferred Walk-in", posting["description"])
        finalize_order_mock.assert_called_once_with(order)

    def test_deferred_payment_is_rejected_when_a_room_is_supplied(self):
        from core.services.operations.pos_flow import process_pos_order

        with self.assertRaisesMessage(
            ValueError,
            "Deferred payment is available for walk-in orders only.",
        ):
            process_pos_order(
                user=self.cashier,
                cart={"items": {str(self.menu_item.pk): {"qty": 1}}},
                settlement="DEFER",
                payment_method=None,
                room_id="225",
            )
