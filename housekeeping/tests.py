from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse

from accounts.services.access import get_accessible_hotels
from housekeeping.models import (
    CleaningAssignment, CleaningLog, LostFoundItem,
    CleaningMaterialIssue, CleaningMaterialReturn, CleaningMaterialUsage,
)
from housekeeping.workflows.lost_found import can_manage_lost_found, claim_item, dispose_item
from inventory.models import Department, Hotel, Organization, Product, Stock
from rooms.models import Room, RoomCategory
from linen.models import CleaningLinenSubmission, LinenItem, LinenRequest


class HousekeepingAccessAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.org = Organization.objects.create(name="HK Access Test Org")
        cls.hotel_a = Hotel.objects.create(organization=cls.org, name="HK Access Hotel A")
        cls.hotel_b = Hotel.objects.create(organization=cls.org, name="HK Access Hotel B")
        cls.hk_a, _ = Department.objects.get_or_create(
            hotel=cls.hotel_a, name="Housekeeping",
            defaults={"code": "HK", "department_type": "HOUSEKEEPING", "is_active": True},
        )
        cls.hk_b, _ = Department.objects.get_or_create(
            hotel=cls.hotel_b, name="Housekeeping",
            defaults={"code": "HK", "department_type": "HOUSEKEEPING", "is_active": True},
        )
        cls.kitchen, _ = Department.objects.get_or_create(
            hotel=cls.hotel_a, name="Kitchen",
            defaults={"code": "KIT", "department_type": "KITCHEN", "is_active": True},
        )
        cls.salon, _ = Department.objects.get_or_create(
            hotel=cls.hotel_a, name="Salon",
            defaults={"code": "SAL", "department_type": "SALON", "is_active": True},
        )
        cls.category = RoomCategory.objects.create(hotel=cls.hotel_a, name="HK Access Standard")
        cls.other_category = RoomCategory.objects.create(hotel=cls.hotel_b, name="HK Access Standard")
        cls.room_a = Room.objects.create(hotel=cls.hotel_a, room_number="A101", category=cls.category)
        cls.room_b = Room.objects.create(hotel=cls.hotel_b, room_number="B101", category=cls.other_category)
        cls.hk_head = User.objects.create_user(
            username="access-hk-head", password="test", role="HOUSEKEEPING",
            hotel=cls.hotel_a, department=cls.hk_a, is_department_head=True,
        )
        cls.kitchen_head = User.objects.create_user(
            username="access-kitchen-head", password="test", role="KITCHEN",
            hotel=cls.hotel_a, department=cls.kitchen, is_department_head=True,
        )
        cls.manager = User.objects.create_user(
            username="access-manager", password="test", role="MANAGER", hotel=cls.hotel_a,
        )
        cls.gm = User.objects.create_user(
            username="access-gm", password="test", role="GENERAL_MANAGER", organization=cls.org,
        )
        cls.gm.assigned_hotels.add(cls.hotel_a, cls.hotel_b)
        cls.chief = User.objects.create_user(
            username="access-chief", password="test", role="CHIEF_ACCOUNTANT", organization=cls.org,
        )
        cls.staff = User.objects.create_user(
            username="access-hk-staff", password="test", role="HOUSEKEEPING",
            hotel=cls.hotel_a, department=cls.hk_a,
        )
        cls.salon_user = User.objects.create_user(
            username="access-salon-staff", password="test", role="SALON",
            hotel=cls.hotel_a, department=cls.salon,
        )

    def test_only_housekeeping_head_can_manage_lost_found_as_department_head(self):
        self.assertTrue(can_manage_lost_found(self.hk_head))
        self.assertFalse(can_manage_lost_found(self.kitchen_head))
        self.assertFalse(can_manage_lost_found(self.staff))

    def test_salon_staff_can_access_lost_found_and_report_maintenance(self):
        self.client.force_login(self.salon_user)
        lost_found = self.client.get(reverse("housekeeping_lost_found"))
        create_lost_found = self.client.get(reverse("housekeeping_lost_found_create"))
        maintenance_report = self.client.get(reverse("maintenance_create_ticket_room"))
        self.assertEqual(lost_found.status_code, 200)
        self.assertEqual(create_lost_found.status_code, 200)
        self.assertEqual(maintenance_report.status_code, 200)

    def test_housekeeping_can_submit_multiple_linen_items_in_one_request(self):
        products = []
        for name, sku in (("Request Bedsheet", "HK-REQ-BS"), ("Request Pillowcase", "HK-REQ-PC")):
            product = Product.objects.create(
                hotel=self.hotel_a,
                name=name,
                sku=sku,
                product_type="LAUNDRY",
                usage_type="ASSET",
                base_unit="piece",
                cost_price=Decimal("500.00"),
            )
            products.append(LinenItem.objects.create(product=product))

        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("housekeeping_request_laundry"),
            {
                "linen_item": [str(products[0].pk), str(products[1].pk)],
                "quantity": ["12", "8"],
                "note": "Room replenishment",
            },
        )

        self.assertEqual(response.status_code, 302)
        requests = LinenRequest.objects.filter(
            requested_by=self.staff, request_type="LAUNDRY"
        ).order_by("linen_item__product__name")
        self.assertEqual(requests.count(), 2)
        self.assertEqual(
            list(requests.values_list("linen_item__product__name", "quantity")),
            [("Request Bedsheet", 12), ("Request Pillowcase", 8)],
        )

    def test_kitchen_head_cannot_claim_or_dispose_lost_found(self):
        item = LostFoundItem.objects.create(
            hotel=self.hotel_a, room=self.room_a, description="Found wallet",
            found_by=self.staff,
        )
        with self.assertRaises(PermissionDenied):
            claim_item(item=item, user=self.kitchen_head, claimant="Guest")
        with self.assertRaises(PermissionDenied):
            dispose_item(item=item, user=self.kitchen_head)
        item.refresh_from_db()
        self.assertEqual(item.status, "FOUND")

    def test_housekeeping_head_can_claim_and_management_can_dispose(self):
        claim = LostFoundItem.objects.create(
            hotel=self.hotel_a, room=self.room_a, description="Found keys", found_by=self.staff,
        )
        claim_item(item=claim, user=self.hk_head, claimant="Guest A")
        claim.refresh_from_db()
        self.assertEqual(claim.status, "CLAIMED")
        self.assertEqual(claim.claimed_verified_by, self.hk_head)

        disposal = LostFoundItem.objects.create(
            hotel=self.hotel_a, room=self.room_a, description="Old umbrella", found_by=self.staff,
        )
        dispose_item(item=disposal, user=self.manager)
        disposal.refresh_from_db()
        self.assertEqual(disposal.status, "DISPOSED")
        self.assertEqual(disposal.disposed_by, self.manager)

    def test_cleaning_history_available_to_general_manager_and_chief_accountant_with_hotel_scope(self):
        CleaningLog.objects.create(
            room=self.room_a, cleaned_by=self.staff, previous_status="VACANT_DIRTY",
        )
        CleaningLog.objects.create(
            room=self.room_b, cleaned_by=self.staff, previous_status="OCCUPIED_DIRTY",
        )
        for user, expected_hotels in (
            (self.gm, {self.hotel_a.pk, self.hotel_b.pk}),
            (self.chief, {self.hotel_a.pk, self.hotel_b.pk}),
        ):
            self.client.force_login(user)
            response = self.client.get(reverse("housekeeping_cleaning_history"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                set(response.context["available_hotels"].values_list("pk", flat=True)),
                expected_hotels,
            )
            self.assertEqual(response.context["page_obj"].paginator.count, 2)

    def test_housekeeping_head_and_manager_remain_scoped_to_their_hotel(self):
        CleaningLog.objects.create(
            room=self.room_a, cleaned_by=self.staff, previous_status="VACANT_DIRTY",
        )
        CleaningLog.objects.create(
            room=self.room_b, cleaned_by=self.staff, previous_status="OCCUPIED_DIRTY",
        )
        for user in (self.hk_head, self.manager):
            self.client.force_login(user)
            response = self.client.get(reverse("housekeeping_cleaning_history"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                set(response.context["available_hotels"].values_list("pk", flat=True)),
                {self.hotel_a.pk},
            )
            self.assertEqual(response.context["page_obj"].paginator.count, 1)




    def test_manager_is_denied_housekeeping_operational_pages(self):
        operational_urls = (
            reverse("housekeeping_dashboard"),
            reverse("housekeeping_assign_room", args=[self.room_a.pk]),
            reverse("housekeeping_reassign_cleaning_assignment", args=[999999]),
            reverse("housekeeping_extend_cleaning_time", args=[999999]),
            reverse("housekeeping_finish_cleaning", args=[self.room_a.pk]),
            reverse("housekeeping_inspect_cleaning", args=[self.room_a.pk]),
            reverse("housekeeping_approve_cleaning", args=[self.room_a.pk]),
            reverse("housekeeping_stock_workspace"),
            reverse("housekeeping_stock"),
            reverse("housekeeping_stock_movements"),
            reverse("housekeeping_request_laundry"),
            reverse("housekeeping_linen_requests"),
            reverse("housekeeping_send_linen_to_laundry"),
        )
        self.client.force_login(self.manager)
        for url in operational_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    def test_manager_retains_housekeeping_management_history_and_approval_oversight(self):
        self.client.force_login(self.manager)
        for url in (
            reverse("housekeeping_cleaning_history"),
            reverse("housekeeping_material_returns"),
            reverse("housekeeping_linen_request_queue"),
            reverse("housekeeping_linen_movements"),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)

    def test_cleaning_history_displays_every_immutable_linen_submission(self):
        assignment = CleaningAssignment.objects.create(
            room=self.room_a,
            assigned_to=self.staff,
            assigned_by=self.hk_head,
            status="DONE",
        )
        CleaningLog.objects.create(
            room=self.room_a,
            cleaned_by=self.staff,
            previous_status="VACANT_DIRTY",
            assignment=assignment,
        )
        CleaningLinenSubmission.objects.create(
            assignment=assignment,
            sequence=1,
            inspection_count=0,
            submitted_by=self.staff,
            snapshot=[{
                "linen_item_id": 1,
                "linen_item_name": "Audit Bedsheet",
                "expected_quantity": 4,
                "found_quantity": 3,
                "dirty_collected_quantity": 2,
                "clean_issued_quantity": 1,
                "final_quantity": 2,
                "note": "First inspection attempt",
            }],
        )
        CleaningLinenSubmission.objects.create(
            assignment=assignment,
            sequence=2,
            inspection_count=1,
            submitted_by=self.staff,
            snapshot=[{
                "linen_item_id": 1,
                "linen_item_name": "Audit Bedsheet",
                "expected_quantity": 2,
                "found_quantity": 2,
                "dirty_collected_quantity": 0,
                "clean_issued_quantity": 0,
                "final_quantity": 2,
                "note": "Corrected after inspection",
            }],
        )

        self.client.force_login(self.hk_head)
        response = self.client.get(reverse("housekeeping_cleaning_history"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Audit trail: 2 submissions")
        self.assertContains(response, "Submission #1")
        self.assertContains(response, "Submission #2")
        self.assertContains(response, "First inspection attempt")
        self.assertContains(response, "Corrected after inspection")

    def test_regular_housekeeping_staff_only_sees_own_cleaning_history(self):
        other_staff = get_user_model().objects.create_user(
            username="access-other-hk", password="test", role="HOUSEKEEPING",
            hotel=self.hotel_a, department=self.hk_a,
        )
        CleaningLog.objects.create(
            room=self.room_a, cleaned_by=self.staff, previous_status="VACANT_DIRTY",
        )
        CleaningLog.objects.create(
            room=self.room_a, cleaned_by=other_staff, previous_status="OCCUPIED_DIRTY",
        )
        self.client.force_login(self.staff)
        response = self.client.get(reverse("housekeeping_cleaning_history"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertEqual(response.context["logs"][0].cleaned_by, self.staff)


class HousekeepingMaterialCustodyWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.org = Organization.objects.create(name="HK Material Custody Org")
        cls.hotel = Hotel.objects.create(organization=cls.org, name="HK Material Custody Hotel")
        cls.department, _ = Department.objects.get_or_create(
            hotel=cls.hotel,
            name="Housekeeping",
            defaults={
                "code": "HK",
                "department_type": "HOUSEKEEPING",
                "is_active": True,
            },
        )
        cls.staff = User.objects.create_user(
            username="custody-housekeeper", password="test", role="HOUSEKEEPING",
            hotel=cls.hotel, department=cls.department,
        )
        cls.head = User.objects.create_user(
            username="custody-hk-head", password="test", role="HOUSEKEEPING",
            hotel=cls.hotel, department=cls.department, is_department_head=True,
        )
        cls.kitchen, _ = Department.objects.get_or_create(
            hotel=cls.hotel,
            name="Kitchen",
            defaults={
                "code": "KIT",
                "department_type": "KITCHEN",
                "is_active": True,
            },
        )
        cls.kitchen_head = User.objects.create_user(
            username="custody-kitchen-head", password="test", role="KITCHEN",
            hotel=cls.hotel, department=cls.kitchen, is_department_head=True,
        )
        category = RoomCategory.objects.create(hotel=cls.hotel, name="Custody Standard")
        cls.room = Room.objects.create(hotel=cls.hotel, room_number="C101", category=category)
        cls.product = Product.objects.create(
            hotel=cls.hotel, name="Guest Water", sku="HK-WATER",
            product_type="HOUSEKEEPING", usage_type="CONSUMABLE", base_unit="bottle",
            is_guest_amenity=True,
        )
        cls.product.departments.add(cls.department)
        Stock.objects.create(product=cls.product, department=cls.department, quantity=Decimal("5.000"))

    def setUp(self):
        self.assignment = CleaningAssignment.objects.create(
            room=self.room, assigned_to=self.staff, assigned_by=self.head, status="IN_PROGRESS",
        )

    def test_only_housekeeping_management_can_issue_assignment_materials(self):
        from housekeeping.workflows.material_custody import issue_material_to_assignment

        with self.assertRaises(PermissionDenied):
            issue_material_to_assignment(
                assignment=self.assignment, product=self.product,
                quantity=Decimal("1"), issued_by=self.staff,
            )
        with self.assertRaises(PermissionDenied):
            issue_material_to_assignment(
                assignment=self.assignment, product=self.product,
                quantity=Decimal("1"), issued_by=self.kitchen_head,
            )

    def test_issues_reserve_stock_across_assignments(self):
        from django.core.exceptions import ValidationError
        from housekeeping.workflows.material_custody import issue_material_to_assignment

        issue_material_to_assignment(
            assignment=self.assignment, product=self.product,
            quantity=Decimal("5"), issued_by=self.head,
        )
        second_assignment = CleaningAssignment.objects.create(
            room=Room.objects.create(
                hotel=self.hotel, room_number="C102",
                category=self.room.category,
            ),
            assigned_to=self.staff, assigned_by=self.head, status="ASSIGNED",
        )
        with self.assertRaises(ValidationError):
            issue_material_to_assignment(
                assignment=second_assignment, product=self.product,
                quantity=Decimal("0.001"), issued_by=self.head,
            )

    def test_designated_resale_guest_amenity_can_be_issued_to_housekeeping(self):
        from housekeeping.workflows.material_custody import issue_material_to_assignment

        amenity = Product.objects.create(
            hotel=self.hotel, name="Resale Guest Water", sku="HK-RESALE-AMENITY",
            product_type="DRINK", usage_type="RESALE", base_unit="bottle",
            purchase_unit="carton", unit_multiplier=24,
            purchase_cost=Decimal("12000"), price=Decimal("800"),
            is_guest_amenity=True,
        )
        amenity.departments.add(self.department)
        Stock.objects.create(
            product=amenity, department=self.department,
            quantity=Decimal("12"),
        )

        issue = issue_material_to_assignment(
            assignment=self.assignment, product=amenity,
            quantity=Decimal("2"), issued_by=self.head,
        )
        self.assertEqual(issue.product, amenity)

    def test_consumption_is_limited_to_issue_and_records_room_replenishment_purpose(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError
        from housekeeping.workflows.material_custody import (
            consume_assigned_material, issue_material_to_assignment, issue_remaining,
        )

        issue = issue_material_to_assignment(
            assignment=self.assignment, product=self.product,
            quantity=Decimal("4.000"), issued_by=self.head,
        )
        with patch("housekeeping.workflows.material_custody.stock_out") as stock_out, patch(
            "accounting.services.postings.housekeeping.post_housekeeping_material_consumption"
        ) as post_consumption:
            stock_out.return_value = {
                "movement": type("Movement", (), {"pk": 901})(),
                "total_cost": Decimal("1250.00"),
            }
            usages = consume_assigned_material(
                assignment=self.assignment, product=self.product,
                quantity=Decimal("2.000"), user=self.staff,
                purpose="ROOM_REPLENISHMENT",
            )
        self.assertEqual(sum((item.quantity for item in usages), Decimal("0")), Decimal("2.000"))
        self.assertEqual(usages[0].purpose, "ROOM_REPLENISHMENT")
        self.assertEqual(issue_remaining(issue), Decimal("2.000"))
        post_consumption.assert_called_once()
        self.assertEqual(post_consumption.call_args.kwargs["purpose"], "ROOM_REPLENISHMENT")
        self.assertEqual(
            post_consumption.call_args.kwargs["stock_result"]["total_cost"],
            Decimal("1250.00"),
        )
        with patch("housekeeping.workflows.material_custody.stock_out"):
            with self.assertRaises(ValidationError):
                consume_assigned_material(
                    assignment=self.assignment, product=self.product,
                    quantity=Decimal("2.001"), user=self.staff,
                )

    def test_usage_purpose_must_match_guest_amenity_classification(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError
        from housekeeping.workflows.material_custody import (
            consume_assigned_material, issue_material_to_assignment,
        )

        amenity_issue = issue_material_to_assignment(
            assignment=self.assignment, product=self.product,
            quantity=Decimal("2"), issued_by=self.head,
        )
        with patch("housekeeping.workflows.material_custody.stock_out"), patch(
            "accounting.services.postings.housekeeping.post_housekeeping_material_consumption"
        ):
            with self.assertRaises(ValidationError):
                consume_assigned_material(
                    assignment=self.assignment, product=self.product,
                    quantity=Decimal("1"), user=self.staff, purpose="CLEANING",
                )

        cleaning_product = Product.objects.create(
            hotel=self.hotel, name="Floor Disinfectant", sku="HK-DISINFECTANT",
            product_type="HOUSEKEEPING", usage_type="INTERNAL", base_unit="litre",
        )
        cleaning_product.departments.add(self.department)
        Stock.objects.create(
            product=cleaning_product, department=self.department,
            quantity=Decimal("3"),
        )
        issue_material_to_assignment(
            assignment=self.assignment, product=cleaning_product,
            quantity=Decimal("2"), issued_by=self.head,
        )
        with patch("housekeeping.workflows.material_custody.stock_out"), patch(
            "accounting.services.postings.housekeeping.post_housekeeping_material_consumption"
        ):
            with self.assertRaises(ValidationError):
                consume_assigned_material(
                    assignment=self.assignment, product=cleaning_product,
                    quantity=Decimal("1"), user=self.staff,
                    purpose="ROOM_REPLENISHMENT",
                )

    def test_unused_material_return_requires_housekeeping_confirmation(self):
        from housekeeping.workflows.material_custody import (
            confirm_unused_material_return, issue_material_to_assignment,
            issue_remaining, request_unused_material_return,
        )

        issue = issue_material_to_assignment(
            assignment=self.assignment, product=self.product,
            quantity=Decimal("4.000"), issued_by=self.head,
        )
        returned = request_unused_material_return(
            issue=issue, quantity=Decimal("3.000"), returned_by=self.staff,
        )
        self.assertEqual(returned.status, "PENDING")
        self.assertEqual(issue_remaining(issue), Decimal("4.000"))
        confirm_unused_material_return(material_return=returned, confirmed_by=self.head)
        self.assertEqual(issue_remaining(issue), Decimal("1.000"))

    def test_only_explicitly_approved_resale_products_can_be_issued(self):
        from django.core.exceptions import ValidationError
        from housekeeping.workflows.material_custody import issue_material_to_assignment

        resale = Product.objects.create(
            hotel=self.hotel, name="Retail Juice", sku="HK-RESALE",
            product_type="DRINK", usage_type="RESALE", base_unit="bottle",
        )
        resale.departments.add(self.department)
        with self.assertRaises(ValidationError):
            issue_material_to_assignment(
                assignment=self.assignment, product=resale,
                quantity=Decimal("1"), issued_by=self.head,
            )

        resale.housekeeping_issue_eligible = True
        resale.save(update_fields=["housekeeping_issue_eligible"])
        Stock.objects.create(
            product=resale, department=self.department, quantity=Decimal("2.000"),
        )
        issue = issue_material_to_assignment(
            assignment=self.assignment, product=resale,
            quantity=Decimal("1"), issued_by=self.head,
        )
        self.assertEqual(issue.product, resale)

        self.client.force_login(self.head)
        custody_response = self.client.get(
            reverse("housekeeping_material_custody", args=[self.assignment.pk])
        )
        self.assertEqual(custody_response.status_code, 200)
        self.assertContains(custody_response, "Retail Juice")

        asset = Product.objects.create(
            hotel=self.hotel, name="Housekeeping Linen Asset", sku="HK-LINEN-ASSET",
            product_type="HOUSEKEEPING", usage_type="ASSET", base_unit="piece",
            housekeeping_issue_eligible=True,
        )
        asset.departments.add(self.department)
        with self.assertRaises(ValidationError):
            issue_material_to_assignment(
                assignment=self.assignment, product=asset,
                quantity=Decimal("1"), issued_by=self.head,
            )

    def test_material_returns_page_shows_confirmed_and_rejected_history(self):
        from housekeeping.workflows.material_custody import (
            confirm_unused_material_return, issue_material_to_assignment,
            reject_unused_material_return, request_unused_material_return,
        )

        issue = issue_material_to_assignment(
            assignment=self.assignment, product=self.product,
            quantity=Decimal("4.000"), issued_by=self.head,
        )
        confirmed = request_unused_material_return(
            issue=issue, quantity=Decimal("1.000"), returned_by=self.staff,
        )
        rejected = request_unused_material_return(
            issue=issue, quantity=Decimal("1.000"), returned_by=self.staff,
        )
        confirm_unused_material_return(material_return=confirmed, confirmed_by=self.head)
        reject_unused_material_return(
            material_return=rejected, rejected_by=self.head,
            notes="Quantity did not match the physical return.",
        )

        self.client.force_login(self.head)
        response = self.client.get(
            reverse("housekeeping_material_returns"), {"view": "history"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Processed return records")
        self.assertContains(response, "Confirmed")
        self.assertContains(response, "Rejected")
        self.assertContains(response, "Quantity did not match the physical return.")
        self.assertContains(response, "Guest Water")
        self.assertEqual(response.context["history_count"], 2)
        self.assertEqual(response.context["confirmed_count"], 1)
        self.assertEqual(response.context["rejected_count"], 1)

    def test_department_stock_shows_only_opted_in_resale_products(self):
        approved = Product.objects.create(
            hotel=self.hotel, name="Department Stock Fanta", sku="HK-STOCK-FANTA",
            product_type="DRINK", usage_type="RESALE", base_unit="bottle",
            housekeeping_issue_eligible=True,
        )
        approved.departments.add(self.department)
        excluded = Product.objects.create(
            hotel=self.hotel, name="Department Stock Beer", sku="HK-STOCK-BEER",
            product_type="DRINK", usage_type="RESALE", base_unit="bottle",
        )
        excluded.departments.add(self.department)
        Stock.objects.create(product=approved, department=self.department, quantity=Decimal("12"))
        Stock.objects.create(product=excluded, department=self.department, quantity=Decimal("8"))

        self.client.force_login(self.head)
        response = self.client.get(reverse("housekeeping_stock"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Department Stock Fanta")
        self.assertNotContains(response, "Department Stock Beer")

    def test_housekeeping_request_stock_shows_only_opted_in_resale_products(self):
        approved = Product.objects.create(
            hotel=self.hotel, name="Approved Room Fanta", sku="HK-FANTA-APPROVED",
            product_type="DRINK", usage_type="RESALE", base_unit="bottle",
            housekeeping_issue_eligible=True,
        )
        approved.departments.add(self.department)
        excluded = Product.objects.create(
            hotel=self.hotel, name="Bar Beer", sku="HK-BAR-BEER",
            product_type="DRINK", usage_type="RESALE", base_unit="bottle",
        )
        excluded.departments.add(self.department)

        self.client.force_login(self.head)
        response = self.client.get(reverse("housekeeping_request_stock"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Approved Room Fanta")
        self.assertNotContains(response, "Bar Beer")


    def test_staff_custody_issues_multiple_items_immediately(self):
        from django.core.exceptions import ValidationError
        from housekeeping.workflows.material_custody import (
            create_staff_material_custody,
        )
        second = Product.objects.create(
            hotel=self.hotel, name="Microfiber Cloth", sku="HK-CLOTH-STAFF",
            product_type="HOUSEKEEPING", usage_type="INTERNAL", base_unit="piece",
        )
        second.departments.add(self.department)
        Stock.objects.create(product=second, department=self.department, quantity=Decimal("6"))
        custody = create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "2"), (second, "3")], issued_by=self.head,
        )
        self.assertEqual(custody.status, "ACCEPTED")
        self.assertEqual(custody.lines.count(), 2)
        self.assertEqual(custody.accepted_by, self.staff)
        self.assertIsNotNone(custody.accepted_at)

    def test_issued_staff_custody_reserves_stock_and_cancellation_releases_it(self):
        from django.core.exceptions import ValidationError
        from housekeeping.workflows.material_custody import (
            create_staff_material_custody, cancel_staff_material_custody,
        )
        create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "5")], issued_by=self.head,
        )
        with self.assertRaises(ValidationError):
            create_staff_material_custody(
                hotel=self.hotel, staff=self.staff,
                items=[(self.product, "0.001")], issued_by=self.head,
            )
        custody = self.staff.housekeeping_material_custodies_received.first()
        cancel_staff_material_custody(custody=custody, cancelled_by=self.head)
        second = create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "5")], issued_by=self.head,
        )
        self.assertEqual(second.status, "ACCEPTED")

    def test_staff_custody_can_fund_room_consumption_immediately(self):
        from unittest.mock import patch
        from housekeeping.workflows.material_custody import (
            create_staff_material_custody, consume_assigned_material,
            staff_custody_line_remaining,
        )
        custody = create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "4")], issued_by=self.head,
        )
        line = custody.lines.get()
        with patch("housekeeping.workflows.material_custody.stock_out") as stock_out, patch(
            "accounting.services.postings.housekeeping.post_housekeeping_material_consumption"
        ):
            stock_out.return_value = {
                "movement": type("Movement", (), {"pk": 902})(),
                "total_cost": Decimal("500.00"),
            }
            usages = consume_assigned_material(
                assignment=self.assignment, product=self.product,
                quantity=Decimal("2"), user=self.staff, purpose="ROOM_REPLENISHMENT",
            )
        self.assertEqual(usages[0].staff_custody_line, line)
        self.assertEqual(staff_custody_line_remaining(line), Decimal("2.000"))

    def test_staff_can_return_unused_custody_for_head_confirmation(self):
        from housekeeping.workflows.material_custody import (
            create_staff_material_custody, request_staff_material_return,
            process_staff_material_return,
            staff_custody_line_remaining,
        )
        custody = create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "4")], issued_by=self.head,
        )
        line = custody.lines.get()
        returned = request_staff_material_return(
            line=line, quantity="3", returned_by=self.staff, notes="Unused",
        )
        self.assertEqual(returned.status, "PENDING")
        self.assertEqual(staff_custody_line_remaining(line), Decimal("4.000"))
        process_staff_material_return(
            material_return=returned, processed_by=self.head, action="confirm",
        )
        self.assertEqual(staff_custody_line_remaining(line), Decimal("1.000"))


    def test_regular_housekeeping_staff_do_not_see_stock_request_cards(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("housekeeping_stock_workspace"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My Staff Stock Custody")
        self.assertNotContains(response, "Request Stock")
        self.assertNotContains(response, "My Stock Requests")

    def test_staff_custody_page_shows_directly_issued_stock_without_acceptance_step(self):
        from housekeeping.workflows.material_custody import create_staff_material_custody
        create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "2")], issued_by=self.head,
        )
        self.client.force_login(self.staff)
        response = self.client.get(reverse("housekeeping_staff_material_custody"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My issued stock")
        self.assertContains(response, "Return unused")
        self.assertNotContains(response, "Accept custody")


    def test_regular_housekeeping_staff_cannot_open_department_stock_request_pages(self):
        self.client.force_login(self.staff)
        request_response = self.client.get(reverse("housekeeping_request_stock"))
        history_response = self.client.get(reverse("housekeeping_stock_requests"))
        self.assertEqual(request_response.status_code, 403)
        self.assertEqual(history_response.status_code, 403)

    def test_housekeeping_head_can_still_open_department_stock_request_pages(self):
        self.client.force_login(self.head)
        request_response = self.client.get(reverse("housekeeping_request_stock"))
        history_response = self.client.get(reverse("housekeeping_stock_requests"))
        self.assertEqual(request_response.status_code, 200)
        self.assertEqual(history_response.status_code, 200)

    def test_unified_finish_form_records_linen_and_direct_staff_custody_together(self):
        from unittest.mock import patch
        from linen.models import RoomLinenState
        from housekeeping.workflows.material_custody import create_staff_material_custody

        linen_product = Product.objects.create(
            hotel=self.hotel, name="Finish Test Bedsheet", sku="HK-FINISH-BEDSHEET",
            product_type="LAUNDRY", usage_type="ASSET", base_unit="piece",
        )
        linen_item = LinenItem.objects.create(product=linen_product)
        RoomLinenState.objects.create(
            room=self.room, linen_item=linen_item, quantity=2,
        )
        custody = create_staff_material_custody(
            hotel=self.hotel, staff=self.staff,
            items=[(self.product, "2")], issued_by=self.head,
        )
        custody_line = custody.lines.get(product=self.product)

        self.client.force_login(self.staff)
        url = reverse("housekeeping_finish_cleaning", args=[self.room.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Room linen checklist")
        self.assertContains(response, "Guest Water")
        self.assertContains(response, "Quantity placed in room")

        with patch("housekeeping.workflows.material_custody.stock_out") as stock_out, patch(
            "accounting.services.postings.housekeeping.post_housekeeping_material_consumption"
        ):
            stock_out.return_value = {
                "movement": type("Movement", (), {"pk": 903})(),
                "total_cost": Decimal("250.00"),
            }
            response = self.client.post(url, {
                f"linen_found_{linen_item.pk}": "2",
                f"linen_dirty_{linen_item.pk}": "0",
                f"linen_clean_{linen_item.pk}": "0",
                f"linen_note_{linen_item.pk}": "",
                f"replenish_{self.product.pk}": "1",
                f"return_{self.product.pk}": "0",
            })

        self.assertEqual(response.status_code, 302)
        usage = CleaningMaterialUsage.objects.get(
            assignment=self.assignment,
            product=self.product,
            purpose="ROOM_REPLENISHMENT",
        )
        self.assertEqual(usage.staff_custody_line_id, custody_line.pk)
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, "INSPECTION")
        self.assertTrue(self.assignment.linen_submissions.exists())


    def test_operational_units_convert_staff_issues_usage_and_returns_to_base_stock(self):
        from unittest.mock import patch
        from housekeeping.workflows.material_custody import (
            create_staff_material_custody,
            consume_assigned_material,
            request_staff_material_return,
        )

        measured_product = Product.objects.create(
            hotel=self.hotel,
            name="Measured Fresh Cleaner",
            sku="HK-MEASURED-FRESH",
            product_type="HOUSEKEEPING",
            usage_type="INTERNAL",
            base_unit="bottle",
            operational_unit_name="ml",
            operational_units_per_base_unit=Decimal("1000.000"),
        )
        measured_product.departments.add(self.department)
        Stock.objects.create(
            product=measured_product,
            department=self.department,
            quantity=Decimal("5.000"),
        )

        custody = create_staff_material_custody(
            hotel=self.hotel,
            staff=self.staff,
            items=[(measured_product, "250", "ml")],
            issued_by=self.head,
        )
        line = custody.lines.get(product=measured_product)
        self.assertEqual(line.quantity, Decimal("0.250"))
        self.assertEqual(line.issued_quantity, Decimal("250.000"))
        self.assertEqual(line.issued_unit, "ml")
        self.assertEqual(line.issued_units_per_base_unit, Decimal("1000.000"))

        with patch("housekeeping.workflows.material_custody.stock_out") as stock_out, patch(
            "accounting.services.postings.housekeeping.post_housekeeping_material_consumption"
        ):
            stock_out.return_value = {
                "movement": type("Movement", (), {"pk": 904})(),
                "total_cost": Decimal("25.00"),
            }
            usages = consume_assigned_material(
                assignment=self.assignment,
                product=measured_product,
                quantity=Decimal("0.100"),
                user=self.staff,
                purpose="CLEANING",
                entered_quantity=Decimal("100.000"),
                entered_unit="ml",
            )

        self.assertEqual(usages[0].quantity, Decimal("0.100"))
        self.assertEqual(usages[0].entered_quantity, Decimal("100.000"))
        self.assertEqual(usages[0].entered_unit, "ml")

        returned = request_staff_material_return(
            line=line,
            quantity=Decimal("0.050"),
            returned_by=self.staff,
            entered_quantity=Decimal("50.000"),
            entered_unit="ml",
        )
        self.assertEqual(returned.quantity, Decimal("0.050"))
        self.assertEqual(returned.entered_quantity, Decimal("50.000"))
        self.assertEqual(returned.entered_unit, "ml")

    def test_housekeeping_head_can_open_product_staff_custody_breakdown(self):
        from housekeeping.workflows.material_custody import create_staff_material_custody

        create_staff_material_custody(
            hotel=self.hotel,
            staff=self.staff,
            items=[(self.product, "2")],
            issued_by=self.head,
        )
        self.client.force_login(self.head)
        response = self.client.get(
            reverse("housekeeping_stock_item_custody", args=[self.product.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Individual staff balances")
        self.assertContains(response, self.staff.username)
        self.assertContains(response, "2.000")

        self.client.force_login(self.staff)
        denied = self.client.get(
            reverse("housekeeping_stock_item_custody", args=[self.product.pk])
        )
        self.assertEqual(denied.status_code, 403)
