from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone
from unittest.mock import patch

from inventory.models import Department, HotelFeature, Product, Stock, StockMovement
from personnel.models import EmployeeProfile
from .services.orders import create_salon_order
from .services.materials import record_salon_material_usage

from inventory.models import Hotel, Organization
from .models import SalonDiscountPolicy, SalonMaterialUsage, SalonOrder, SalonService, SalonServiceCategory


class SalonFoundationModelTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Salon Foundation Group")
        self.hotel = Hotel.objects.create(name="Salon Foundation Hotel", organization=self.organization)
        self.category = SalonServiceCategory.objects.create(
            hotel=self.hotel,
            name="Hair",
        )

    def test_employee_discount_policy_defaults_to_current_cch_rate(self):
        policy = SalonDiscountPolicy.objects.create(organization=self.organization)
        self.assertEqual(policy.employee_discount_percent, Decimal("50.00"))
        self.assertTrue(policy.is_active)

    def test_service_category_is_hotel_scoped(self):
        another_hotel = Hotel.objects.create(name="Another Salon Hotel", organization=self.organization)
        with self.assertRaises(ValidationError):
            SalonService(
                hotel=another_hotel,
                category=self.category,
                name="Haircut",
                price=Decimal("5000.00"),
            ).full_clean()

    def test_service_rejects_negative_price(self):
        service = SalonService(
            hotel=self.hotel,
            category=self.category,
            name="Haircut",
            price=Decimal("-1.00"),
        )
        with self.assertRaises(ValidationError):
            service.full_clean()

    def test_service_accepts_valid_hotel_category_pair(self):
        service = SalonService.objects.create(
            hotel=self.hotel,
            category=self.category,
            name="Haircut",
            price=Decimal("5000.00"),
        )
        self.assertEqual(service.hotel_id, self.category.hotel_id)
        self.assertEqual(service.price, Decimal("5000.00"))



class SalonOrderServiceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="CCH Salon Group")
        self.hotel = Hotel.objects.create(name="CCH Salon Hotel", organization=self.organization)
        self.salon_department = Department.objects.get(
            hotel=self.hotel, department_type="SALON"
        )
        self.hr_department, _ = Department.objects.get_or_create(
            hotel=self.hotel,
            department_type="HUMAN_RESOURCES",
            defaults={"code": "HR", "name": "Human Resources"},
        )
        User = get_user_model()
        self.salon_user = User.objects.create_user(
            username="salon-stylist",
            password="test-password",
            role="SALON",
            department=self.salon_department,
        )
        self.employee = EmployeeProfile.objects.create(
            hotel=self.hotel,
            department=self.hr_department,
            first_name="Amina",
            last_name="Bello",
            job_title="HR Officer",
            hire_date=timezone.localdate(),
            created_by=self.salon_user,
            updated_by=self.salon_user,
        )
        self.category = SalonServiceCategory.objects.create(
            hotel=self.hotel, name="Hair"
        )
        self.service = SalonService.objects.create(
            hotel=self.hotel,
            category=self.category,
            name="Hair Treatment",
            price=Decimal("10000.00"),
        )
        SalonDiscountPolicy.objects.create(organization=self.organization)

    def test_employee_order_uses_hr_record_and_applies_organization_discount(self):
        order = create_salon_order(
            user=self.salon_user,
            customer_type=SalonOrder.EMPLOYEE,
            employee_id=self.employee.pk,
            items=[{
                "service_id": self.service.pk,
                "quantity": 1,
                "performed_by_id": self.salon_user.pk,
            }],
        )
        item = order.items.get()
        self.assertEqual(order.employee_id, self.employee.pk)
        self.assertEqual(item.discount_percentage, Decimal("50.00"))
        self.assertEqual(item.discount_amount, Decimal("5000.00"))
        self.assertEqual(item.line_total, Decimal("5000.00"))
        self.assertEqual(order.total_amount, Decimal("5000.00"))
        self.assertEqual(item.performed_by_id, self.salon_user.pk)

    def test_inactive_employee_cannot_receive_discount(self):
        self.employee.employment_status = EmployeeProfile.SUSPENDED
        self.employee.save(update_fields=["employment_status"])
        with self.assertRaises(ValidationError):
            create_salon_order(
                user=self.salon_user,
                customer_type=SalonOrder.EMPLOYEE,
                employee_id=self.employee.pk,
                items=[{
                    "service_id": self.service.pk,
                    "quantity": 1,
                    "performed_by_id": self.salon_user.pk,
                }],
            )

    def test_actual_salon_material_usage_is_recorded_and_posts_fifo_cost(self):
        order = create_salon_order(
            user=self.salon_user,
            customer_type=SalonOrder.WALK_IN,
            walkin_name="Material Test Customer",
            items=[{
                "service_id": self.service.pk,
                "quantity": 1,
                "performed_by_id": self.salon_user.pk,
            }],
        )
        order.status = SalonOrder.PAID
        order.save(update_fields=["status", "updated_at"])
        material = Product.objects.create(
            hotel=self.hotel,
            name="Salon Shampoo",
            sku="SALON-TEST-SHAMPOO",
            product_type="HOUSEKEEPING",
            usage_type="CONSUMABLE",
            base_unit="ml",
            cost_price=Decimal("2.00"),
        )
        material.departments.add(self.salon_department)
        Stock.objects.create(
            product=material,
            department=self.salon_department,
            quantity=Decimal("100.000"),
        )
        movement = StockMovement.objects.create(
            product=material,
            from_department=self.salon_department,
            quantity=Decimal("25.000"),
            movement_type="OUT",
            created_by=self.salon_user,
            reference=f"SALON-MATERIAL-ORDER-{order.pk}",
        )
        with patch(
            "salon.services.materials.stock_out",
            return_value={"movement": movement, "total_cost": Decimal("50.00")},
        ) as stock_out_mock, patch(
            "salon.services.materials.record_transaction"
        ) as journal_mock:
            usages = record_salon_material_usage(
                order_item_id=order.items.get().pk,
                user=self.salon_user,
                materials=[{
                    "product_id": str(material.pk),
                    "quantity": "25",
                    "notes": "Used during treatment",
                }],
            )

        usage = SalonMaterialUsage.objects.get()
        self.assertEqual(len(usages), 1)
        self.assertEqual(usage.quantity, Decimal("25"))
        self.assertEqual(usage.total_cost, Decimal("50.00"))
        self.assertEqual(usage.stock_movement_id, movement.pk)
        stock_out_mock.assert_called_once()
        self.assertEqual(stock_out_mock.call_args.kwargs["quantity"], Decimal("25"))
        self.assertEqual(stock_out_mock.call_args.kwargs["department"], self.salon_department)
        journal_mock.assert_called_once()
        self.assertEqual(journal_mock.call_args.kwargs["amount"], Decimal("50.00"))
        self.assertEqual(journal_mock.call_args.kwargs["debit_system_key"], "cost_of_goods_sold")
        self.assertEqual(journal_mock.call_args.kwargs["credit_system_key"], "inventory_asset")

    def test_actual_material_usage_cannot_be_recorded_twice_for_same_service_line(self):
        order = create_salon_order(
            user=self.salon_user,
            customer_type=SalonOrder.WALK_IN,
            walkin_name="Duplicate Material Customer",
            items=[{
                "service_id": self.service.pk,
                "quantity": 1,
                "performed_by_id": self.salon_user.pk,
            }],
        )
        order.status = SalonOrder.PAID
        order.save(update_fields=["status", "updated_at"])
        material = Product.objects.create(
            hotel=self.hotel,
            name="Salon Conditioner",
            sku="SALON-TEST-CONDITIONER",
            product_type="HOUSEKEEPING",
            usage_type="INTERNAL",
            base_unit="ml",
            cost_price=Decimal("1.00"),
        )
        material.departments.add(self.salon_department)
        Stock.objects.create(
            product=material,
            department=self.salon_department,
            quantity=Decimal("100.000"),
        )
        movement = StockMovement.objects.create(
            product=material,
            from_department=self.salon_department,
            quantity=Decimal("10.000"),
            movement_type="OUT",
            created_by=self.salon_user,
            reference=f"SALON-MATERIAL-ORDER-{order.pk}",
        )
        with patch(
            "salon.services.materials.stock_out",
            return_value={"movement": movement, "total_cost": Decimal("10.00")},
        ), patch("salon.services.materials.record_transaction"):
            record_salon_material_usage(
                order_item_id=order.items.get().pk,
                user=self.salon_user,
                materials=[{"product_id": str(material.pk), "quantity": "10"}],
            )

        with self.assertRaises(ValidationError):
            record_salon_material_usage(
                order_item_id=order.items.get().pk,
                user=self.salon_user,
                materials=[{"product_id": str(material.pk), "quantity": "5"}],
            )

    def test_service_price_is_snapshotted_on_order_item(self):
        order = create_salon_order(
            user=self.salon_user,
            customer_type=SalonOrder.WALK_IN,
            walkin_name="Walk-in Customer",
            items=[{
                "service_id": self.service.pk,
                "quantity": 2,
                "performed_by_id": self.salon_user.pk,
            }],
        )
        item = order.items.get()
        self.service.price = Decimal("15000.00")
        self.service.save(update_fields=["price", "updated_at"])
        item.refresh_from_db()
        self.assertEqual(item.unit_price, Decimal("10000.00"))
        self.assertEqual(item.line_total, Decimal("20000.00"))


class SalonOrderHistoryViewTests(TestCase):
    def setUp(self):
        SalonOrderServiceTests.setUp(self)

    def _create_order(self):
        HotelFeature.objects.update_or_create(
            hotel=self.hotel, feature="SALON", defaults={"is_active": True}
        )
        return create_salon_order(
            user=self.salon_user,
            customer_type=SalonOrder.WALK_IN,
            walkin_name="Test Walk-in",
            walkin_phone="08012345678",
            items=[{
                "service_id": self.service.pk,
                "quantity": 1,
                "performed_by_id": self.salon_user.pk,
            }],
        )

    def test_salon_staff_can_view_hotel_order_register(self):
        self._create_order()
        self.client.force_login(self.salon_user)
        response = self.client.get(reverse("salon_order_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Previous Orders")
        self.assertContains(response, "Test Walk-in")

    def test_salon_staff_can_open_order_detail_for_own_hotel(self):
        order = self._create_order()
        self.client.force_login(self.salon_user)
        response = self.client.get(reverse("salon_order_detail", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"SAL-{order.pk}")
        self.assertContains(response, "Hair Treatment")
        self.assertContains(response, "Complete checkout & take payment")
        self.assertContains(response, reverse("salon_checkout", args=[order.pk]))

    def test_order_register_searches_walkin_phone(self):
        self._create_order()
        self.client.force_login(self.salon_user)
        response = self.client.get(reverse("salon_order_list"), {"q": "08012345678"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test Walk-in")


class SalonManagerReportingAccessTests(SalonOrderHistoryViewTests):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.manager = User.objects.create_user(
            username="salon-manager",
            password="test-password",
            role="MANAGER",
            hotel=self.hotel,
        )
        HotelFeature.objects.update_or_create(
            hotel=self.hotel,
            feature="SALON",
            defaults={"is_active": True},
        )

    def test_manager_can_view_salon_management_dashboard_and_reports(self):
        self.client.force_login(self.manager)
        dashboard = self.client.get(reverse("salon_management_dashboard"))
        reports = self.client.get(reverse("salon_reports"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(reports.status_code, 200)

    def test_manager_cannot_change_salon_configuration(self):
        self.client.force_login(self.manager)
        catalogue = self.client.get(reverse("salon_service_catalogue"))
        discount_policy = self.client.get(reverse("salon_discount_policy"))
        self.assertEqual(catalogue.status_code, 403)
        self.assertEqual(discount_policy.status_code, 403)
