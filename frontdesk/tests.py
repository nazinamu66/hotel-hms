from types import SimpleNamespace
from unittest.mock import Mock

from django.test import SimpleTestCase

from billing.services.group_reservations import sync_group_reservation_status


class AllocationQuery:
    def __init__(self, statuses):
        self.statuses = list(statuses)

    def exclude(self, **kwargs):
        field, value = next(iter(kwargs.items()))
        return AllocationQuery([status for status in self.statuses if status != value])

    def filter(self, **kwargs):
        field, value = next(iter(kwargs.items()))
        return AllocationQuery([status for status in self.statuses if status == value])

    def exists(self):
        return bool(self.statuses)


class GroupReservationStatusTests(SimpleTestCase):
    def group(self, statuses, current="CONFIRMED"):
        group = SimpleNamespace(
            status=current,
            room_allocations=AllocationQuery(statuses),
            save=Mock(),
        )
        return group

    def test_first_arrival_moves_group_to_in_house_without_completing_others(self):
        group = self.group(["CHECKED_IN", "RESERVED", "RESERVED"])

        sync_group_reservation_status(group)

        self.assertEqual(group.status, "IN_HOUSE")
        group.save.assert_called_once_with(update_fields=["status"])

    def test_group_completes_only_after_every_non_cancelled_occupant_checks_out(self):
        group = self.group(["CHECKED_OUT", "CHECKED_OUT", "CANCELLED"], current="IN_HOUSE")

        sync_group_reservation_status(group)

        self.assertEqual(group.status, "COMPLETED")
        group.save.assert_called_once_with(update_fields=["status"])

    def test_reserved_occupants_keep_group_status_unchanged(self):
        group = self.group(["CHECKED_OUT", "RESERVED"], current="IN_HOUSE")

        sync_group_reservation_status(group)

        self.assertEqual(group.status, "IN_HOUSE")
        group.save.assert_not_called()

    def test_all_cancelled_group_is_not_marked_completed_automatically(self):
        group = self.group(["CANCELLED", "CANCELLED"])

        sync_group_reservation_status(group)

        self.assertEqual(group.status, "CONFIRMED")
        group.save.assert_not_called()



from decimal import Decimal
from billing.models import CompanyInvoice
from frontdesk.company_invoice_views import _company_statement_metrics


class CompanyStatementMetricsTests(SimpleTestCase):
    GROUP_ID = 101

    def group(self, pk=None):
        return SimpleNamespace(pk=pk or self.GROUP_ID)

    def invoice(self, status, total, paid, balance, group_amount=None, group_id=None):
        total = Decimal(total)
        if group_amount is None:
            group_amount = total
        group_amount = Decimal(group_amount)
        allocation_id = group_id if group_id is not None else self.GROUP_ID
        lines = []
        if allocation_id is not None:
            allocation = SimpleNamespace(group_reservation_id=allocation_id)
            charge = SimpleNamespace(
                group_room_allocation_id=allocation_id,
                group_room_allocation=allocation,
            )
            lines.append(SimpleNamespace(amount=group_amount, charge=charge))
        return SimpleNamespace(
            status=status,
            total_amount=total,
            amount_paid=Decimal(paid),
            balance_due=Decimal(balance),
            charge_lines=SimpleNamespace(all=lambda: lines),
        )

    def test_statement_totals_include_issued_invoices_without_rewriting_them(self):
        group = self.group()
        issued_a = self.invoice("ISSUED", "60000.00", "60000.00", "0.00")
        issued_b = self.invoice("ISSUED", "30000.00", "30000.00", "0.00")
        draft = self.invoice("DRAFT", "12000.00", "0.00", "12000.00")
        void = self.invoice("VOID", "5000.00", "0.00", "5000.00")

        metrics = _company_statement_metrics(
            [issued_a, issued_b, draft, void],
            Decimal("15000.00"),
            Decimal("25000.00"),
            group,
        )

        self.assertEqual(metrics["invoiced_total"], Decimal("90000.00"))
        self.assertEqual(metrics["settled_total"], Decimal("90000.00"))
        self.assertEqual(metrics["outstanding_total"], Decimal("0.00"))
        self.assertEqual(metrics["unbilled_total"], Decimal("15000.00"))
        self.assertEqual(metrics["deposit_balance"], Decimal("25000.00"))
        self.assertEqual(issued_a.total_amount, Decimal("60000.00"))
        self.assertEqual(issued_b.total_amount, Decimal("30000.00"))

    def test_statement_allocates_shared_invoice_settlements_to_group_share(self):
        group = self.group()
        shared_invoice = self.invoice(
            "ISSUED", "100000.00", "50000.00", "50000.00",
            group_amount="40000.00",
        )
        another_groups_invoice = self.invoice(
            "ISSUED", "25000.00", "25000.00", "0.00",
            group_amount="25000.00", group_id=202,
        )

        metrics = _company_statement_metrics(
            [shared_invoice, another_groups_invoice],
            Decimal("0.00"),
            Decimal("0.00"),
            group,
        )

        self.assertEqual(metrics["invoiced_total"], Decimal("40000.00"))
        self.assertEqual(metrics["settled_total"], Decimal("20000.00"))
        self.assertEqual(metrics["outstanding_total"], Decimal("20000.00"))

    def test_statement_handles_no_invoices_or_deposit(self):
        metrics = _company_statement_metrics(
            [], Decimal("0.00"), Decimal("0.00"), self.group()
        )

        self.assertEqual(metrics["invoiced_total"], Decimal("0.00"))
        self.assertEqual(metrics["settled_total"], Decimal("0.00"))
        self.assertEqual(metrics["outstanding_total"], Decimal("0.00"))
        self.assertEqual(metrics["unbilled_total"], Decimal("0.00"))
        self.assertEqual(metrics["deposit_balance"], Decimal("0.00"))



from django.core.exceptions import ValidationError
from frontdesk.workflows.check_in import validate_check_in


class CheckInRoomReadinessTests(SimpleTestCase):
    def test_only_available_rooms_pass_the_shared_readiness_guard(self):
        for status in (
            "OCCUPIED",
            "OCCUPIED_DIRTY",
            "VACANT_DIRTY",
            "OUT_OF_ORDER",
            "UNRECOGNIZED_STATUS",
        ):
            with self.subTest(status=status):
                room = SimpleNamespace(status=status)
                with self.assertRaises(ValidationError):
                    validate_check_in(room)

    def test_available_room_passes_the_shared_readiness_guard(self):
        room = SimpleNamespace(status="AVAILABLE")
        self.assertIsNone(validate_check_in(room))

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory


class ManagerFrontDeskOperationalAccessTests(SimpleTestCase):
    def test_manager_is_denied_frontdesk_mutation_endpoints(self):
        from types import SimpleNamespace
        from frontdesk import views
        from frontdesk import group_booking_views

        manager = SimpleNamespace(
            is_authenticated=True, is_active=True, role="MANAGER",
        )
        request = RequestFactory().post("/")
        request.user = manager
        endpoints = [
            (views.room_board, ()),
            (views.mark_room_occupied_dirty, (1,)),
            (views.guest_deposit_receive, (1,)),
            (views.guest_create, ()),
            (views.guest_edit, (1,)),
            (views.extend_stay, (1,)),
            (views.change_room, (1,)),
            (views.take_folio_payment, (1,)),
            (views.checkout, (1,)),
            (views.create_reservation, ()),
            (views.reservation_checkin, (1,)),
            (views.reservation_allocation_update, (1, 1)),
            (views.reservation_allocation_checkin, (1, 1)),
            (views.reservation_allocation_no_show, (1, 1)),
            (views.reservation_allocation_restore_no_show, (1, 1)),
            (views.reservation_cancel, (1,)),
            (views.request_complimentary_room_nights, (1,)),
            (views.active_stay, (1,)),
            (views.reservation_list, ()),
            (views.reservation_detail, (1,)),
            (views.reservation_calendar, ()),
            (views.arrivals_departures_today, ()),
            (group_booking_views.company_list, ()),
            (group_booking_views.company_create, ()),
            (group_booking_views.company_edit, (1,)),
            (group_booking_views.group_reservation_dashboard, ()),
            (group_booking_views.group_reservation_create, ()),
            (group_booking_views.group_room_rates_update, (1,)),
            (group_booking_views.group_reservation_detail, (1,)),
            (group_booking_views.group_reservation_bulk_checkin, (1,)),
            (group_booking_views.group_room_allocation_update, (1, 1)),
            (group_booking_views.group_occupant_add, (1,)),
            (group_booking_views.company_deposit_manage, (1,)),
            (group_booking_views.event_dashboard, ()),
            (group_booking_views.event_create, ()),
            (group_booking_views.event_detail, (1,)),
        ]
        for view, args in endpoints:
            with self.subTest(view=view.__name__):
                with self.assertRaises(PermissionDenied):
                    view(request, *args)



class ManagerSidebarTemplateTests(SimpleTestCase):
    def test_manager_sidebar_renders_approval_links(self):
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        manager = SimpleNamespace(
            is_authenticated=True,
            is_active=True,
            is_staff=False,
            role="MANAGER",
            username="manager-test",
            department=None,
            hotel_id=None,
            groups=[],
            user_permissions=[],
        )
        request = RequestFactory().get("/billing/refunds/")
        request.user = manager

        html = render_to_string(
            "base/base.html",
            {
                "request": request,
                "user": manager,
                "pending_actions": [],
                "gym_enabled": False,
            },
            request=request,
        )

        self.assertIn('href="/', html)
        self.assertIn("Urgent Purchase Review", html)
        self.assertIn("Individual Rate Exceptions", html)


from decimal import Decimal
from unittest.mock import patch
from django.core.exceptions import ValidationError


class RestaurantPOSCheckoutGuardTests(SimpleTestCase):
    @patch("frontdesk.workflows.checkout.Charge.objects.filter")
    @patch("frontdesk.workflows.checkout.charge_outstanding")
    def test_unpaid_restaurant_pos_charge_blocks_checkout(self, outstanding, charge_filter):
        from frontdesk.workflows.checkout import validate_unpaid_restaurant_pos_charges

        charge = SimpleNamespace(allocation_enabled=True, reference="POS-42")
        query = Mock()
        query.select_related.return_value = [charge]
        charge_filter.return_value = query
        outstanding.return_value = Decimal("8500.00")

        with self.assertRaisesMessage(ValidationError, "Outstanding Restaurant POS bill POS-42"):
            validate_unpaid_restaurant_pos_charges(
                SimpleNamespace(balance=Decimal("8500.00"))
            )

    @patch("frontdesk.workflows.checkout.Charge.objects.filter")
    @patch("frontdesk.workflows.checkout.charge_outstanding")
    def test_fully_settled_folio_does_not_block_for_historical_unallocated_charge(
        self, outstanding, charge_filter
    ):
        from frontdesk.workflows.checkout import validate_unpaid_restaurant_pos_charges

        validate_unpaid_restaurant_pos_charges(
            SimpleNamespace(balance=Decimal("0.00"))
        )

        charge_filter.assert_not_called()
        outstanding.assert_not_called()

    @patch("frontdesk.workflows.checkout.Charge.objects.filter")
    @patch("frontdesk.workflows.checkout.charge_outstanding")
    def test_partially_paid_restaurant_pos_charge_blocks_remaining_debt_checkout(
        self, outstanding, charge_filter
    ):
        from frontdesk.workflows.checkout import validate_unpaid_restaurant_pos_charges

        charge = SimpleNamespace(allocation_enabled=True, reference="POS-43")
        query = Mock()
        query.select_related.return_value = [charge]
        charge_filter.return_value = query
        outstanding.return_value = Decimal("1200.00")

        with self.assertRaisesMessage(ValidationError, "₦1,200.00"):
            validate_unpaid_restaurant_pos_charges(
                SimpleNamespace(balance=Decimal("1200.00"))
            )

    @patch("frontdesk.workflows.checkout.Charge.objects.filter")
    def test_unreconciled_historical_restaurant_pos_charge_blocks_positive_balance(
        self, charge_filter
    ):
        from frontdesk.workflows.checkout import validate_unpaid_restaurant_pos_charges

        charge = SimpleNamespace(allocation_enabled=False, reference="POS-44")
        query = Mock()
        query.select_related.return_value = [charge]
        charge_filter.return_value = query

        with self.assertRaisesMessage(ValidationError, "must be reconciled"):
            validate_unpaid_restaurant_pos_charges(
                SimpleNamespace(balance=Decimal("500.00"))
            )
