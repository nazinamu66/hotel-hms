from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from billing.models import (
    Charge, Company, CompanyInvoice, Folio, GroupReservation,
    GroupReservationRoom, Guest,
)
from inventory.models import Department, Hotel, Organization
from rooms.models import RoomCategory


class CompanyBillingWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        org = Organization.objects.create(name="Billing Workspace Org")
        cls.hotel = Hotel.objects.create(organization=org, name="Billing Workspace Hotel")
        department = Department.objects.create(
            hotel=cls.hotel, code="CBW", name="Billing Workspace Frontdesk",
            department_type="FRONTDESK",
        )
        cls.user = User.objects.create_user(
            username="billing_workspace_user", password="test-password",
            role="FRONTDESK", hotel=cls.hotel, department=department,
        )
        cls.frontdesk_head = User.objects.create_user(
            username="billing_workspace_head", password="test-password",
            role="FRONTDESK", hotel=cls.hotel, department=department,
            is_department_head=True,
        )
        cls.company = Company.objects.create(hotel=cls.hotel, name="Workspace Client Ltd")
        cls.category = RoomCategory.objects.create(hotel=cls.hotel, name="Workspace Standard")
        cls.groups = []
        for index, amount in ((1, "70000.00"), (2, "25000.00")):
            group = GroupReservation.objects.create(
                hotel=cls.hotel, company=cls.company,
                reference=f"CBW-GROUP-{index:03d}",
                check_in_date=date(2026, 12, index),
                check_out_date=date(2026, 12, index + 1),
                status="COMPLETED",
            )
            guest = Guest.objects.create(
                hotel=cls.hotel, first_name=f"Guest{index}", last_name="Workspace",
            )
            folio = Folio.objects.create(hotel=cls.hotel, folio_type="WALKIN", guest=guest)
            allocation = GroupReservationRoom.objects.create(
                group_reservation=group, guest=guest, room_category=cls.category,
                folio=folio, check_in_date=group.check_in_date,
                check_out_date=group.check_out_date,
            )
            Charge.objects.create(
                folio=folio, department=department,
                description=f"Accommodation {index}", amount=Decimal(amount),
                billing_party="COMPANY", group_room_allocation=allocation,
            )
            cls.groups.append(group)

    def setUp(self):
        self.client.force_login(self.user)

    def test_workspace_shows_bookings_deposit_and_invoice_sections(self):
        response = self.client.get(
            reverse("frontdesk_company_billing_workspace", args=[self.company.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Group bookings and consolidated invoicing")
        self.assertContains(response, "Company invoices")
        self.assertContains(response, "Company deposit activity")
        self.assertContains(response, "CBW-GROUP-001")
        self.assertContains(response, "CBW-GROUP-002")

    def test_workspace_creates_one_invoice_for_selected_company_bookings(self):
        response = self.client.post(
            reverse("frontdesk_company_billing_workspace", args=[self.company.pk]),
            {
                "group_ids": [str(group.pk) for group in self.groups],
                "due_date": "2026-12-31",
                "notes": "Consolidated corporate billing",
            },
        )
        invoice = CompanyInvoice.objects.get(company=self.company)
        self.assertRedirects(
            response,
            reverse("frontdesk_company_invoice_detail", args=[invoice.pk]),
        )
        self.assertEqual(invoice.total_amount, Decimal("95000.00"))
        self.assertEqual(invoice.covered_groups.count(), 2)
        self.assertEqual(invoice.charge_lines.count(), 2)

    def test_frontdesk_head_can_view_individual_and_corporate_outstanding_accounts(self):
        folio = GroupReservationRoom.objects.get(
            group_reservation=self.groups[0]
        ).folio
        Charge.objects.create(
            folio=folio,
            department=self.user.department,
            description="Guest personal restaurant charge",
            amount=Decimal("12000.00"),
            billing_party="INDIVIDUAL",
        )
        self.client.force_login(self.frontdesk_head)

        response = self.client.get(reverse("frontdesk_outstanding_accounts"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Outstanding Accounts")
        self.assertContains(response, "Guest personal restaurant charge")
        self.assertContains(response, "Workspace Client Ltd")
        self.assertContains(response, "₦12,000.00")
        self.assertContains(response, "₦95,000.00")

    def test_regular_frontdesk_staff_cannot_open_outstanding_accounts(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("frontdesk_outstanding_accounts"))
        self.assertEqual(response.status_code, 403)

    def test_workspace_rejects_booking_from_another_company(self):
        other_company = Company.objects.create(hotel=self.hotel, name="Different Client Ltd")
        other_group = GroupReservation.objects.create(
            hotel=self.hotel, company=other_company, reference="OTHER-CBW-001",
            check_in_date=date(2026, 12, 10), check_out_date=date(2026, 12, 11),
        )
        response = self.client.post(
            reverse("frontdesk_company_billing_workspace", args=[self.company.pk]),
            {"group_ids": [str(self.groups[0].pk), str(other_group.pk)]},
        )
        self.assertRedirects(
            response,
            reverse("frontdesk_company_billing_workspace", args=[self.company.pk]),
        )
        self.assertFalse(CompanyInvoice.objects.filter(company=self.company).exists())
