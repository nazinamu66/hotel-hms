from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from billing.workflows.refunds import execute_refund_request


class FakeItems:
    def __init__(self, items):
        self.items = items

    def select_related(self, *args):
        return self.items


class RefundKitchenGateTests(TestCase):
    @patch("billing.workflows.refunds.validate_execution")
    @patch("restaurant.workflows.refund_order.refund_order")
    def test_food_order_waits_for_kitchen_after_director_authorization(self, refund_order, validate):
        food = SimpleNamespace(menu_item=SimpleNamespace(product=SimpleNamespace(product_type="FOOD")))
        order = SimpleNamespace(items=FakeItems([food]), kitchen_ticket=object())
        request = SimpleNamespace(
            status="APPROVED",
            source_type="POS_ORDER",
            pos_order=order,
            pos_order_id=123,
            charge_id=None,
            reason="Guest complaint",
            save=lambda **kwargs: None,
            director_authorized_by=None,
            director_authorized_at=None,
        )
        director = SimpleNamespace(is_active=True)

        result = execute_refund_request(request, director)

        self.assertIs(result, request)
        self.assertEqual(request.status, "KITCHEN_CONFIRMATION")
        self.assertIs(request.director_authorized_by, director)
        self.assertIsNotNone(request.director_authorized_at)
        refund_order.assert_not_called()


from decimal import Decimal

from django.contrib.auth import get_user_model

from accounting.models import Account, JournalEntry
from billing.models import Folio, Payment, RefundExecution, RefundRequest
from inventory.models import Department, Hotel, Organization, Product, Stock
from kitchen.models import KitchenSpoilageRecord
from restaurant.models import MenuItem, POSOrder, POSOrderItem
from billing.workflows.refunds import confirm_kitchen_refund
from accounting.services.journal import record_transaction


class PreparedFoodRefundIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        organization = Organization.objects.create(name="Prepared Refund Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Prepared Refund Test Hotel",
        )
        cls.restaurant = Department.objects.create(
            hotel=cls.hotel,
            code="PRR",
            name="Prepared Refund Restaurant",
            department_type="RESTAURANT",
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel,
            code="PRK",
            name="Prepared Refund Kitchen",
            department_type="KITCHEN",
        )
        cls.restaurant_user = User.objects.create_user(
            username="prepared_refund_cashier",
            password="test-password",
            role="RESTAURANT",
            hotel=cls.hotel,
            department=cls.restaurant,
        )
        cls.director = User.objects.create_user(
            username="prepared_refund_director",
            password="test-password",
            role="DIRECTOR",
            hotel=cls.hotel,
        )
        cls.kitchen_user = User.objects.create_user(
            username="prepared_refund_kitchen",
            password="test-password",
            role="KITCHEN",
            hotel=cls.hotel,
            department=cls.kitchen,
        )

        cls.food = Product.objects.create(
            hotel=cls.hotel,
            name="Prepared Refund Fried Rice",
            sku="PREP-REFUND-RICE",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
        )
        cls.menu_item = MenuItem.objects.create(
            name="Prepared Refund Fried Rice",
            product=cls.food,
            price=Decimal("3000.00"),
        )
        cls.folio = Folio.objects.create(
            hotel=cls.hotel,
            folio_type="WALKIN",
        )
        cls.order = POSOrder.objects.create(
            department=cls.restaurant,
            created_by=cls.restaurant_user,
            folio=cls.folio,
            total_amount=Decimal("3000.00"),
            status="CHARGED",
            is_cogs_posted=True,
        )
        cls.order_item = POSOrderItem.objects.create(
            order=cls.order,
            menu_item=cls.menu_item,
            quantity=1,
            price=Decimal("3000.00"),
            cost_at_sale=Decimal("2000.000000"),
        )

        # This is the remaining stock after the original POS charge.
        cls.kitchen_stock = Stock.objects.create(
            product=cls.food,
            department=cls.kitchen,
            quantity=Decimal("4.000"),
        )

        account_specs = [
            ("9500", "Prepared Refund Test COGS", "cogs", "cost_of_goods_sold"),
            ("9501", "Prepared Refund Test Spoilage", "expense", "spoilage_expense"),
            ("9521", "Prepared Refund Test Finished Goods", "inventory", "finished_goods_inventory"),
            ("9510", "Prepared Refund Test Receivable", "current_asset", "accounts_receivable"),
            ("9540", "Prepared Refund Test Revenue", "income", "restaurant_revenue"),
        ]
        for code, name, account_type, system_key in account_specs:
            account = Account.objects.filter(
                hotel=cls.hotel,
                system_key=system_key,
                is_system=True,
            ).first()
            if account:
                continue

            Account.objects.create(
                hotel=cls.hotel,
                code=code,
                name=name,
                account_type=account_type,
                system_key=system_key,
                is_system=True,
            )

    @patch("restaurant.workflows.refund_order.refund_order")
    def test_paid_kitchen_refund_records_payout_after_order_is_cancelled(self, refund_order):
        bank = Account.objects.create(hotel=self.hotel, code="9590", name="Refund Test Bank", account_type="bank")
        Payment.objects.create(folio=self.folio, amount=Decimal("3000.00"), method="CASH", collected_by=self.restaurant_user, reference=f"POS-{self.order.pk}")
        self.order.status = "PAID"
        self.order.save(update_fields=["status"])

        refund = RefundRequest.objects.create(
            source_type="POS_ORDER", pos_order=self.order, reason="Partial refund after Kitchen review",
            requested_by=self.restaurant_user, status="KITCHEN_CONFIRMATION", director_authorized_by=self.director,
            execution_method="TRANSFER", execution_account=bank, execution_reference="TEST-BANK-REF",
            execution_amount=Decimal("2000.00"),
        )

        def cancel_order(**kwargs):
            order = kwargs["order"]
            order.status = "CANCELLED"
            order.save(update_fields=["status"])
            return order

        refund_order.side_effect = cancel_order
        completed = confirm_kitchen_refund(refund, self.kitchen_user, "UNPREPARED_RESTOCK", "Not served")
        payout = RefundExecution.objects.get(refund_request=completed)
        self.assertEqual(payout.amount, Decimal("2000.00"))
        self.assertEqual(payout.forfeited_amount, Decimal("1000.00"))
        self.assertEqual(payout.account, bank)
        self.assertEqual(payout.reference, "TEST-BANK-REF")
        self.assertEqual(payout.executed_by, self.director)
        self.assertEqual(completed.status, "COMPLETED")
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "CANCELLED")

    def test_prepared_waste_confirmation_posts_spoilage_and_does_not_restore_food_stock(self):
        record_transaction(
            debit_system_key="cost_of_goods_sold",
            credit_system_key="finished_goods_inventory",
            amount=Decimal("2000.00"),
            description=f"Food COGS for POS Order #{self.order.pk}",
            hotel=self.hotel,
            created_by=self.restaurant_user,
            entry_type="COGS",
            reference=f"FOOD-COGS-{self.order.pk}",
        )

        refund = RefundRequest.objects.create(
            source_type="POS_ORDER",
            pos_order=self.order,
            reason="Prepared food returned by guest",
            requested_by=self.restaurant_user,
            status="KITCHEN_CONFIRMATION",
            director_authorized_by=self.director,
        )

        completed = confirm_kitchen_refund(
            refund_request=refund,
            kitchen_user=self.kitchen_user,
            outcome="PREPARED_WASTE",
            note="Food was prepared and cannot be resold.",
        )

        self.assertEqual(completed.status, "COMPLETED")
        self.assertEqual(completed.kitchen_outcome, "PREPARED_WASTE")
        self.assertEqual(completed.kitchen_confirmed_by, self.kitchen_user)

        self.order.refresh_from_db()
        self.assertTrue(self.order.is_refunded)
        self.assertEqual(self.order.status, "CANCELLED")
        self.assertTrue(self.order.is_cogs_posted)

        self.kitchen_stock.refresh_from_db()
        self.assertEqual(self.kitchen_stock.quantity, Decimal("4.000"))

        spoilage = KitchenSpoilageRecord.objects.get(
            notes__contains=f"Refunded POS Order #{self.order.pk}"
        )
        self.assertEqual(spoilage.product, self.food)
        self.assertEqual(spoilage.quantity, Decimal("1.000"))
        self.assertEqual(spoilage.cost_amount, Decimal("2000.00"))
        self.assertIsNone(spoilage.stock_movement)

        original_cogs = JournalEntry.objects.get(
            hotel=self.hotel,
            reference=f"FOOD-COGS-{self.order.pk}",
            entry_type="COGS",
        )
        self.assertEqual(
            sum(line.debit for line in original_cogs.lines.all()),
            Decimal("2000.00"),
        )

        journal = JournalEntry.objects.get(
            hotel=self.hotel,
            reference=f"SPOILAGE-REFUND-{self.order.pk}-{self.order_item.pk}",
            entry_type="NORMAL",
        )
        lines = {
            line.account.system_key: (line.debit, line.credit)
            for line in journal.lines.select_related("account")
        }
        self.assertEqual(
            lines["spoilage_expense"],
            (Decimal("2000.00"), Decimal("0.00")),
        )
        self.assertEqual(
            lines["cost_of_goods_sold"],
            (Decimal("0.00"), Decimal("2000.00")),
        )

        # A completed request cannot be confirmed again to create duplicate waste.
        with self.assertRaisesMessage(Exception, "not awaiting Kitchen confirmation"):
            confirm_kitchen_refund(
                refund_request=completed,
                kitchen_user=self.kitchen_user,
                outcome="PREPARED_WASTE",
                note="Duplicate confirmation attempt",
            )

        self.assertEqual(
            KitchenSpoilageRecord.objects.filter(
                notes__contains=f"Refunded POS Order #{self.order.pk}"
            ).count(),
            1,
        )



from django.test import SimpleTestCase


class RefundBankTransferPolicyTests(TestCase):
    def _request(self, method="TRANSFER", account=None):
        hotel = SimpleNamespace(id=71)
        bank_account = account or SimpleNamespace(
            hotel_id=hotel.id,
            account_type="bank",
            is_active=True,
            allow_posting=True,
        )
        order = SimpleNamespace(
            status="PAID",
            total_amount=Decimal("100.00"),
            department=SimpleNamespace(hotel=hotel),
            items=FakeItems([]),
        )
        refund = SimpleNamespace(
            status="APPROVED",
            source_type="POS_ORDER",
            pos_order=order,
            execution_method=method,
            execution_amount=Decimal("100.00"),
            execution_account=bank_account,
            execution_reference="BANK-REF-001",
            execution_note="Refund paid by bank transfer",
            reason="Guest refund",
            save=lambda **kwargs: None,
            executed_by=None,
            executed_at=None,
        )
        return refund, SimpleNamespace(is_active=True)

    @patch("billing.workflows.refunds.validate_execution")
    @patch("restaurant.workflows.refund_order.refund_order")
    def test_paid_pos_refund_rejects_cash_or_pos_execution(self, refund_order, validate):
        for method in ("CASH", "POS"):
            refund, director = self._request(method=method)
            with self.subTest(method=method):
                with self.assertRaisesMessage(Exception, "bank transfer method"):
                    execute_refund_request(refund, director)
        refund_order.assert_not_called()

    @patch("billing.workflows.refunds.validate_execution")
    @patch("billing.workflows.refunds._create_pos_refund_payout")
    @patch("restaurant.workflows.refund_order.refund_order")
    def test_paid_pos_refund_uses_selected_bank_account(self, refund_order, create_payout, validate):
        refund, director = self._request()
        execute_refund_request(refund, director)
        refund_order.assert_called_once()
        self.assertEqual(refund_order.call_args.kwargs["refund_method"], "TRANSFER")
        self.assertIs(refund_order.call_args.kwargs["refund_account"], refund.execution_account)
        self.assertEqual(refund.status, "COMPLETED")



class PaidPOSPartialRefundAccountingIntegrationTests(TestCase):
    """Exercise the complete paid-POS refund and its financial records."""

    def test_partial_refund_preserves_original_receipt_and_balances_folio(self):
        User = get_user_model()
        organization = Organization.objects.create(name="Partial Refund Accounting Org")
        hotel = Hotel.objects.create(organization=organization, name="Partial Refund Accounting Hotel")
        restaurant = Department.objects.create(
            hotel=hotel, code="PRA", name="Partial Refund Restaurant",
            department_type="RESTAURANT",
        )
        kitchen = Department.objects.create(
            hotel=hotel, code="PAK", name="Partial Refund Kitchen",
            department_type="KITCHEN",
        )
        cashier = User.objects.create_user(
            username="partial_refund_cashier", password="test-password",
            role="RESTAURANT", hotel=hotel, department=restaurant,
        )
        director = User.objects.create_user(
            username="partial_refund_director", password="test-password",
            role="DIRECTOR", hotel=hotel,
        )

        from restaurant.models import Shift
        from billing.models import Charge

        shift = Shift.objects.create(user=cashier, department=restaurant)
        folio = Folio.objects.create(hotel=hotel, folio_type="WALKIN")
        product = Product.objects.create(
            hotel=hotel, name="Partial Refund Cola", sku="PARTIAL-REFUND-COLA",
            product_type="DRINK", usage_type="RESALE", base_unit="can",
        )
        menu_item = MenuItem.objects.create(
            name="Partial Refund Cola", product=product, price=Decimal("7000.00"),
        )
        Stock.objects.create(product=product, department=restaurant, quantity=Decimal("0.000"))

        order = POSOrder.objects.create(
            department=restaurant, created_by=cashier, folio=folio, shift=shift,
            total_amount=Decimal("7000.00"), status="PAID", is_cogs_posted=False,
        )
        POSOrderItem.objects.create(
            order=order, menu_item=menu_item, quantity=1, price=Decimal("7000.00"),
        )
        original_charge = Charge.objects.create(
            folio=folio, description=f"Restaurant Order #{order.pk}",
            department=restaurant, amount=Decimal("7000.00"),
            reference=f"POS-{order.pk}",
        )
        original_payment = Payment.objects.create(
            folio=folio, amount=Decimal("7000.00"), method="CASH",
            shift=shift, collected_by=cashier, reference=f"POS-{order.pk}",
        )

        # Hotel creation provisions the Chart of Accounts, including this
        # system account. Reuse it rather than creating a duplicate system key.
        revenue = Account.objects.get(
            hotel=hotel, system_key="restaurant_revenue", is_system=True,
        )
        bank = Account.objects.create(
            hotel=hotel, code="9720", name="Partial Refund Bank",
            account_type="bank",
        )
        refund = RefundRequest.objects.create(
            source_type="POS_ORDER", pos_order=order,
            requested_by=cashier, reason="Guest returned part of the order",
            status="APPROVED", execution_method="TRANSFER",
            execution_account=bank, execution_reference="BANK-PARTIAL-5000",
            execution_amount=Decimal("5000.00"),
        )

        completed = execute_refund_request(refund, director)

        self.assertEqual(completed.status, "COMPLETED")
        order.refresh_from_db()
        self.assertEqual(order.status, "CANCELLED")
        self.assertTrue(order.is_refunded)

        # The original receipt and its cashier shift are immutable.
        original_payment.refresh_from_db()
        self.assertEqual(original_payment.amount, Decimal("7000.00"))
        self.assertEqual(original_payment.shift_id, shift.pk)
        self.assertEqual(
            Payment.objects.filter(
                folio=folio, reference=f"POS-{order.pk}", amount__gt=0,
            ).count(),
            1,
        )

        refund_payment = Payment.objects.get(
            folio=folio, reference=f"POS-REFUND-{order.pk}", amount__lt=0,
        )
        self.assertEqual(refund_payment.amount, Decimal("-5000.00"))
        self.assertIsNone(refund_payment.shift_id)
        self.assertEqual(refund_payment.account, bank)

        # Folio charges and payments both retain the unrefunded ₦2,000.
        self.assertEqual(
            sum(folio.charges.values_list("amount", flat=True)),
            Decimal("2000.00"),
        )
        self.assertEqual(
            sum(folio.payments.values_list("amount", flat=True)),
            Decimal("2000.00"),
        )
        self.assertEqual(original_charge.amount, Decimal("7000.00"))

        payout = RefundExecution.objects.get(refund_request=completed)
        self.assertEqual(payout.amount, Decimal("5000.00"))
        self.assertEqual(payout.forfeited_amount, Decimal("2000.00"))
        self.assertEqual(payout.account, bank)
        self.assertEqual(payout.reference, "BANK-PARTIAL-5000")
        self.assertEqual(payout.executed_by, director)

        journal = JournalEntry.objects.get(
            hotel=hotel, reference=f"POS-REFUND-{order.pk}", entry_type="REFUND",
        )
        journal_lines = {
            line.account_id: (line.debit, line.credit)
            for line in journal.lines.select_related("account")
        }
        self.assertEqual(
            journal_lines[revenue.pk],
            (Decimal("5000.00"), Decimal("0.00")),
        )
        self.assertEqual(
            journal_lines[bank.pk],
            (Decimal("0.00"), Decimal("5000.00")),
        )


class POSChargeCorrectionPartialSettlementTests(TestCase):
    def setUp(self):
        from billing.models import (
            Charge, ChargePaymentAllocation, Guest, POSChargeCorrectionRequest,
        )
        from rooms.models import Room, RoomCategory

        self.User = get_user_model()
        self.organization = Organization.objects.create(name="POS Correction Audit Org")
        self.hotel = Hotel.objects.create(
            organization=self.organization,
            name="POS Correction Audit Hotel",
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel,
            code="PCA",
            name="POS Correction Audit Restaurant",
            department_type="RESTAURANT",
        )
        self.cashier = self.User.objects.create_user(
            username="pos_correction_cashier",
            password="test-password",
            role="RESTAURANT",
            hotel=self.hotel,
            department=self.restaurant,
        )
        self.manager = self.User.objects.create_user(
            username="pos_correction_manager",
            password="test-password",
            role="MANAGER",
            hotel=self.hotel,
        )
        category = RoomCategory.objects.create(hotel=self.hotel, name="Audit Standard")
        room = Room.objects.create(
            hotel=self.hotel, room_number="PC01", category=category,
        )
        guest = Guest.objects.create(
            hotel=self.hotel, first_name="Audit", last_name="Guest",
        )
        self.source_folio = Folio.objects.create(
            hotel=self.hotel, folio_type="ROOM", room=room, guest=guest,
        )
        self.order = POSOrder.objects.create(
            department=self.restaurant,
            created_by=self.cashier,
            folio=self.source_folio,
            total_amount=Decimal("1000.00"),
            status="CHARGED",
        )
        self.charge = Charge.objects.create(
            folio=self.source_folio,
            description=f"Restaurant Order #{self.order.pk}",
            department=self.restaurant,
            amount=Decimal("1000.00"),
            reference=f"POS-{self.order.pk}",
        )
        self.Charge = Charge
        self.ChargePaymentAllocation = ChargePaymentAllocation
        self.POSChargeCorrectionRequest = POSChargeCorrectionRequest

    def test_partial_payment_stays_on_original_folio_and_only_balance_moves(self):
        from billing.workflows.pos_charge_corrections import (
            create_pos_charge_correction_request,
            execute_pos_charge_correction,
        )

        receipt = Payment.objects.create(
            folio=self.source_folio,
            amount=Decimal("300.00"),
            applied_amount=Decimal("300.00"),
            allocation_tracking_enabled=True,
            method="CASH",
            collected_by=self.cashier,
            reference=f"POS-{self.order.pk}",
        )
        allocation = self.ChargePaymentAllocation.objects.create(
            charge=self.charge,
            payment=receipt,
            amount=Decimal("300.00"),
            allocation_type="POS_DIRECT",
            created_by=self.cashier,
        )
        correction = create_pos_charge_correction_request(
            order=self.order,
            destination_type="WALKIN",
            destination_room=None,
            reason="Charge belongs to walk-in guest",
            user=self.cashier,
        )
        correction.status = "APPROVED"
        correction.save(update_fields=["status"])

        completed = execute_pos_charge_correction(correction, self.manager)

        self.charge.refresh_from_db()
        receipt.refresh_from_db()
        allocation.refresh_from_db()
        self.order.refresh_from_db()
        completed.refresh_from_db()

        self.assertEqual(self.charge.folio_id, self.source_folio.pk)
        self.assertEqual(self.charge.amount, Decimal("300.00"))
        self.assertEqual(allocation.charge_id, self.charge.pk)
        self.assertEqual(allocation.payment_id, receipt.pk)
        self.assertEqual(receipt.folio_id, self.source_folio.pk)
        self.assertEqual(completed.destination_charge.amount, Decimal("700.00"))
        self.assertEqual(completed.destination_charge.folio_id, completed.to_folio_id)
        self.assertEqual(self.order.folio_id, completed.to_folio_id)
        self.assertEqual(self.charge.amount + completed.destination_charge.amount, self.order.total_amount)
        self.assertEqual(completed.status, "COMPLETED")

    def test_fully_unpaid_charge_moves_without_creating_duplicate_charge(self):
        from billing.workflows.pos_charge_corrections import (
            create_pos_charge_correction_request,
            execute_pos_charge_correction,
        )

        correction = create_pos_charge_correction_request(
            order=self.order,
            destination_type="WALKIN",
            destination_room=None,
            reason="Wrong room selected",
            user=self.cashier,
        )
        correction.status = "APPROVED"
        correction.save(update_fields=["status"])

        completed = execute_pos_charge_correction(correction, self.manager)

        self.charge.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.charge.folio_id, completed.to_folio_id)
        self.assertEqual(completed.destination_charge_id, self.charge.pk)
        self.assertEqual(self.charge.amount, Decimal("1000.00"))
        self.assertEqual(self.Charge.objects.filter(reference=f"POS-{self.order.pk}").count(), 1)
        self.assertEqual(self.order.folio_id, completed.to_folio_id)


from billing.models import Charge
from billing.services.charge_allocations import allocate_payment_fifo


class POSOrderAllocationStatusSyncTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        organization = Organization.objects.create(name="POS Allocation Sync Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="POS Allocation Sync Hotel",
        )
        cls.restaurant = Department.objects.create(
            hotel=cls.hotel,
            code="PASR",
            name="POS Allocation Sync Restaurant",
            department_type="RESTAURANT",
        )
        cls.frontdesk = Department.objects.create(
            hotel=cls.hotel,
            code="PASF",
            name="POS Allocation Sync Front Desk",
            department_type="FRONTDESK",
        )
        cls.cashier = User.objects.create_user(
            username="pos_allocation_sync_cashier",
            password="test-password",
            role="FRONTDESK",
            hotel=cls.hotel,
            department=cls.frontdesk,
        )
        cls.folio = Folio.objects.create(
            hotel=cls.hotel,
            folio_type="WALKIN",
        )
        cls.order = POSOrder.objects.create(
            department=cls.restaurant,
            created_by=cls.cashier,
            folio=cls.folio,
            total_amount=Decimal("5000.00"),
            status="CHARGED",
        )
        cls.pos_charge = Charge.objects.create(
            folio=cls.folio,
            department=cls.restaurant,
            description="POS order # allocation sync",
            amount=Decimal("5000.00"),
            reference=f"POS-{cls.order.pk}",
            allocation_enabled=True,
            billing_party="INDIVIDUAL",
        )

    def _payment(self, amount, reference):
        return Payment.objects.create(
            folio=self.folio,
            amount=Decimal(amount),
            method="CASH",
            reference=reference,
            collected_by=self.cashier,
        )

    def test_front_desk_fifo_allocation_marks_pos_order_paid(self):
        payment = self._payment("5000.00", "COMBINED-RECEIPT-1")

        allocations = allocate_payment_fifo(payment)

        self.assertEqual(len(allocations), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "PAID")
        self.assertEqual(allocations[0].amount, Decimal("5000.00"))

    def test_partial_front_desk_allocation_keeps_pos_order_charged(self):
        payment = self._payment("2000.00", "COMBINED-RECEIPT-2")

        allocations = allocate_payment_fifo(payment)

        self.assertEqual(len(allocations), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "CHARGED")
        self.assertEqual(self.pos_charge.amount - allocations[0].amount, Decimal("3000.00"))

    def test_room_charge_allocation_does_not_change_pos_order_status(self):
        room_department = Department.objects.create(
            hotel=self.hotel,
            code="PASX",
            name="POS Allocation Sync Other Department",
            department_type="FRONTDESK",
        )
        other_folio = Folio.objects.create(
            hotel=self.hotel,
            folio_type="WALKIN",
        )
        room_charge = Charge.objects.create(
            folio=other_folio,
            department=room_department,
            description="Room charge",
            amount=Decimal("1000.00"),
            reference="ROOM-ALLOCATION-SYNC",
            allocation_enabled=True,
            billing_party="INDIVIDUAL",
        )
        payment = Payment.objects.create(
            folio=other_folio,
            amount=Decimal("1000.00"),
            method="CASH",
            reference="ROOM-RECEIPT-1",
            collected_by=self.cashier,
        )

        allocations = allocate_payment_fifo(payment)

        self.assertEqual(allocations[0].charge_id, room_charge.pk)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "CHARGED")


from datetime import date, datetime
from decimal import Decimal
from django.utils import timezone
from billing.services.reservation_deposit import (
    calculate_required_guarantee,
    get_reservation_cancellation_forfeiture_percentage,
)


class ReservationFirstNightCancellationPolicyTests(TestCase):
    def hotel_time(self, hour, minute=0, day=10):
        return timezone.make_aware(
            datetime(2027, 1, day, hour, minute),
            timezone.get_current_timezone(),
        )

    def test_guarantee_requires_the_full_first_night_amount(self):
        self.assertEqual(
            calculate_required_guarantee(Decimal("50000.00")),
            Decimal("50000.00"),
        )

    def test_before_two_pm_releases_without_forfeiture(self):
        self.assertEqual(
            get_reservation_cancellation_forfeiture_percentage(
                date(2027, 1, 10), self.hotel_time(13, 59)
            ),
            Decimal("0.00"),
        )

    def test_two_to_four_pm_forfeits_twenty_percent(self):
        for hour, minute in ((14, 0), (15, 59)):
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(
                    get_reservation_cancellation_forfeiture_percentage(
                        date(2027, 1, 10), self.hotel_time(hour, minute)
                    ),
                    Decimal("0.20"),
                )

    def test_four_to_eight_pm_forfeits_thirty_percent(self):
        for hour, minute in ((16, 0), (19, 59)):
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(
                    get_reservation_cancellation_forfeiture_percentage(
                        date(2027, 1, 10), self.hotel_time(hour, minute)
                    ),
                    Decimal("0.30"),
                )

    def test_eight_pm_or_later_forfeits_one_hundred_percent(self):
        for hour, minute in ((20, 0), (23, 59)):
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(
                    get_reservation_cancellation_forfeiture_percentage(
                        date(2027, 1, 10), self.hotel_time(hour, minute)
                    ),
                    Decimal("1.00"),
                )

    def test_cancellation_after_arrival_date_forfeits_one_hundred_percent(self):
        self.assertEqual(
            get_reservation_cancellation_forfeiture_percentage(
                date(2027, 1, 10), self.hotel_time(9, 0, day=11)
            ),
            Decimal("1.00"),
        )

    def test_cancellation_before_arrival_date_has_no_forfeiture(self):
        self.assertEqual(
            get_reservation_cancellation_forfeiture_percentage(
                date(2027, 1, 10), self.hotel_time(23, 0, day=9)
            ),
            Decimal("0.00"),
        )
