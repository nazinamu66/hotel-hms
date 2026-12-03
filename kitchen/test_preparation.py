from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from inventory.models import Department, Hotel, Organization, Product, Stock, StockCostLayer, StockMovement
from kitchen.models import (
    IngredientPreparationBatch, PreparedIngredientStock,
    PreparedIngredientCostLayer, PreparedIngredientMovement,
    consume_prepared_ingredient,
)
from kitchen.services.preparation import prepare_raw_ingredient

User = get_user_model()


class IngredientPreparationServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        org = Organization.objects.create(name="Preparation Test Org")
        cls.hotel = Hotel.objects.create(organization=org, name="Preparation Test Hotel")
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, code="PREP", name="Preparation Kitchen",
            department_type="KITCHEN",
        )
        cls.chef = User.objects.create_user(
            username="prep_head_chef", password="test-password", role="KITCHEN",
            hotel=cls.hotel, department=cls.kitchen, is_department_head=True,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel, name="Yam", sku="PREP-YAM", product_type="RAW",
            usage_type="CONSUMABLE", base_unit="tuber", purchase_unit="basket",
            unit_multiplier=1, cost_price=Decimal("100.00"),
            requires_preparation=True, standard_portion_size=Decimal("1.000"),
            portion_unit="portion",
        )
        cls.ingredient.departments.add(cls.kitchen)

    def setUp(self):
        self.stock = Stock.objects.create(product=self.ingredient, department=self.kitchen, quantity=Decimal("5.000"))
        self.input_layer = StockCostLayer.objects.create(
            product=self.ingredient, department=self.kitchen, source_reference="PO-PREP-TEST",
            quantity_received=Decimal("5.000"), quantity_remaining=Decimal("5.000"),
            unit_cost=Decimal("100.0000"),
        )

    def prepare(self, **overrides):
        values = {
            "product": self.ingredient, "department": self.kitchen,
            "input_quantity": Decimal("1.000"), "portion_count": 8,
            "user": self.chef, "notes": "Cut into equal portions",
        }
        values.update(overrides)
        return prepare_raw_ingredient(**values)

    def test_actual_portion_count_is_not_calculated_from_standard_size(self):
        batch = self.prepare()
        balance = PreparedIngredientStock.objects.get(product=self.ingredient, department=self.kitchen)
        layer = PreparedIngredientCostLayer.objects.get(preparation_batch=batch)
        self.stock.refresh_from_db()
        self.input_layer.refresh_from_db()
        self.assertEqual(batch.portion_count, 8)
        self.assertEqual(batch.usable_quantity, None)
        self.assertEqual(batch.portion_size, None)
        self.assertEqual(balance.quantity, Decimal("8.000"))
        self.assertEqual(self.stock.quantity, Decimal("4.000"))
        self.assertEqual(self.input_layer.quantity_remaining, Decimal("4.000"))
        self.assertEqual(layer.quantity_received, Decimal("8.000"))
        self.assertEqual(layer.unit_cost, Decimal("12.5000"))
        self.assertEqual(batch.output_unit_cost, Decimal("12.5000"))
        self.assertEqual(PreparedIngredientMovement.objects.get(preparation_batch=batch).quantity, Decimal("8.000"))
        self.assertEqual(batch.remaining_portions, 8)

    def test_same_bulk_input_can_produce_different_actual_yields(self):
        small = self.prepare(portion_count=8)
        large = self.prepare(input_quantity=Decimal("1.000"), portion_count=16)
        self.assertEqual(small.portion_count, 8)
        self.assertEqual(large.portion_count, 16)
        self.assertEqual(small.output_unit_cost, Decimal("12.5000"))
        self.assertEqual(large.output_unit_cost, Decimal("6.2500"))

    def test_prepared_consumption_uses_portions_and_fifo(self):
        batch = self.prepare(portion_count=8)
        result = consume_prepared_ingredient(
            product=self.ingredient, department=self.kitchen,
            portion_quantity=Decimal("3"), user=self.chef, reference="TEST-USE",
        )
        balance = PreparedIngredientStock.objects.get(product=self.ingredient, department=self.kitchen)
        layer = PreparedIngredientCostLayer.objects.get(preparation_batch=batch)
        self.assertEqual(result["total_cost"], Decimal("37.50"))
        self.assertEqual(balance.quantity, Decimal("5.000"))
        self.assertEqual(layer.quantity_remaining, Decimal("5.000"))
        self.assertEqual(batch.remaining_portions, 5)

    def test_prepared_consumption_never_falls_back_to_bulk_stock(self):
        with self.assertRaises(ValidationError):
            consume_prepared_ingredient(
                product=self.ingredient, department=self.kitchen,
                portion_quantity=Decimal("1"), user=self.chef, reference="NO-FALLBACK",
            )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("5.000"))

    def test_insufficient_bulk_stock_rolls_back_batch_and_movements(self):
        with self.assertRaises(ValidationError):
            self.prepare(input_quantity=Decimal("6.000"), portion_count=12)
        self.stock.refresh_from_db()
        self.input_layer.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("5.000"))
        self.assertEqual(self.input_layer.quantity_remaining, Decimal("5.000"))
        self.assertFalse(IngredientPreparationBatch.objects.exists())
        self.assertFalse(PreparedIngredientMovement.objects.exists())

    def test_missing_fifo_cost_coverage_rolls_back_preparation(self):
        self.input_layer.delete()
        with self.assertRaises(ValidationError):
            self.prepare()
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("5.000"))
        self.assertFalse(IngredientPreparationBatch.objects.exists())

    def test_preparation_rejects_unassigned_ingredient(self):
        self.ingredient.departments.remove(self.kitchen)
        with self.assertRaises(PermissionDenied):
            self.prepare()
        self.assertEqual(Stock.objects.get(product=self.ingredient, department=self.kitchen).quantity, Decimal("5.000"))

    def test_preparation_rejects_non_kitchen_user(self):
        manager = User.objects.create_user(username="prep_manager", password="x", role="MANAGER", hotel=self.hotel)
        with self.assertRaises(PermissionDenied):
            self.prepare(user=manager)

    def test_completed_batch_is_immutable(self):
        batch = self.prepare()
        batch.notes = "Edited"
        with self.assertRaises(ValidationError):
            batch.save()

    def test_preparation_required_ingredient_status_uses_prepared_portions(self):
        self.ingredient.requires_preparation = True
        self.ingredient.save(update_fields=["requires_preparation"])
        PreparedIngredientStock.objects.create(
            product=self.ingredient, department=self.kitchen,
            quantity=Decimal("9.000"),
        )
        self.client.force_login(self.chef)
        response = self.client.get(reverse("kitchen_ingredients"))
        self.assertEqual(response.status_code, 200)
        row = next(
            item for item in response.context["ingredients"]
            if item["product"].pk == self.ingredient.pk
        )
        self.assertEqual(row["bulk_quantity"], Decimal("5.000"))
        self.assertEqual(row["prepared_quantity"], Decimal("9.000"))
        self.assertEqual(row["status"], "OK")
        self.assertTrue(row["is_available"])
        self.assertContains(response, "AVAILABLE")

    def test_preparation_required_ingredient_with_bulk_only_is_not_available(self):
        self.ingredient.requires_preparation = True
        self.ingredient.save(update_fields=["requires_preparation"])
        self.client.force_login(self.chef)
        response = self.client.get(reverse("kitchen_ingredients"))
        row = next(
            item for item in response.context["ingredients"]
            if item["product"].pk == self.ingredient.pk
        )
        self.assertEqual(row["status"], "OUT")
        self.assertFalse(row["is_available"])

    def test_head_chef_sees_only_ingredients_with_bulk_stock(self):
        self.client.force_login(self.chef)
        response = self.client.get(reverse("kitchen_ingredient_preparation"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Actual equal portions created")
        self.assertNotContains(response, "Usable quantity after preparation")

    def test_head_chef_can_post_actual_portion_yield(self):
        self.client.force_login(self.chef)
        response = self.client.post(reverse("kitchen_ingredient_preparation"), {
            "product": str(self.ingredient.pk), "input_quantity": "1.000",
            "portion_count": "8", "notes": "For lunch service",
        })
        self.assertEqual(response.status_code, 302)
        batch = IngredientPreparationBatch.objects.get()
        self.assertEqual(batch.portion_count, 8)

    def test_regular_kitchen_staff_cannot_open_preparation_page(self):
        staff = User.objects.create_user(
            username="prep_staff", password="x", role="KITCHEN", hotel=self.hotel,
            department=self.kitchen, is_department_head=False,
        )
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("kitchen_ingredient_preparation")).status_code, 403)
