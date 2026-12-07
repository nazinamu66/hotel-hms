from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse

from inventory.models import Department, Hotel, Organization, Product, Stock
from kitchen.models import PreparedIngredientStock


User = get_user_model()


class StoreDashboardInventoryTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="Store Dashboard Org")
        self.hotel = Hotel.objects.create(
            organization=organization,
            name="Store Dashboard Hotel",
        )
        self.store = Department.objects.create(
            hotel=self.hotel,
            code="DASH-ST",
            name="Dashboard Store",
            department_type="STORE",
        )
        self.user = User.objects.create_user(
            username="store-dashboard-user",
            password="test-password",
            role="STORE",
            department=self.store,
        )
        self.client = Client()
        self.client.force_login(self.user)

    def make_product(self, *, name, sku, requires_preparation=False, reorder_level=0):
        product = Product.objects.create(
            hotel=self.hotel,
            name=name,
            sku=sku,
            product_type="HOUSEKEEPING",
            base_unit="box",
            portion_unit="room portion",
            requires_preparation=requires_preparation,
            reorder_level=reorder_level,
        )
        product.departments.add(self.store)
        return product

    def test_missing_stock_record_is_included_in_low_stock_count(self):
        product = self.make_product(
            name="Unreceived Cleaning Supply",
            sku="DASH-NOSTOCK",
            reorder_level=2,
        )

        response = self.client.get(reverse("store_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_items"], 1)
        self.assertEqual(response.context["low_stock_count"], 1)
        row = response.context["stock_rows"][0]
        self.assertEqual(row["product"], product)
        self.assertEqual(row["bulk_quantity"], Decimal("0"))
        self.assertFalse(row["has_stock_record"])
        self.assertTrue(row["is_low"])
        self.assertContains(response, "Low Bulk Stock")

    def test_prepared_portions_are_displayed_separately_from_bulk_stock(self):
        product = self.make_product(
            name="Prepared Room Sugar",
            sku="DASH-SUGAR",
            requires_preparation=True,
            reorder_level=1,
        )
        Stock.objects.create(
            product=product,
            department=self.store,
            quantity=Decimal("4.000"),
            reorder_level=1,
        )
        PreparedIngredientStock.objects.create(
            product=product,
            department=self.store,
            quantity=Decimal("15.000"),
        )

        response = self.client.get(reverse("store_dashboard"))

        self.assertEqual(response.status_code, 200)
        row = response.context["stock_rows"][0]
        self.assertEqual(row["bulk_quantity"], Decimal("4.000"))
        self.assertEqual(row["prepared_quantity"], Decimal("15.000"))
        self.assertTrue(row["has_prepared_stock"])
        self.assertEqual(response.context["low_stock_count"], 0)
        self.assertContains(response, "Bulk Stock")
        self.assertContains(response, "Prepared Portions")
        self.assertContains(response, "15.000 room portion")
