from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from inventory.models import (
    Department,
    Hotel,
    Organization,
    Product,
    Stock,
    StockCostLayer,
    StockMovement,
    stock_out,
)
from kitchen.models import IngredientPreparationBatch
from kitchen.services.preparation import prepare_raw_ingredient


User = get_user_model()


class IngredientPreparationServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Preparation Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Preparation Test Hotel",
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel,
            code="PREP",
            name="Preparation Kitchen",
            department_type="KITCHEN",
        )
        cls.user = User.objects.create_user(
            username="prep_head_chef",
            password="test-password",
            role="KITCHEN",
            hotel=cls.hotel,
            department=cls.kitchen,
            is_department_head=True,
        )
        cls.ingredient = Product.objects.create(
            hotel=cls.hotel,
            name="Potatoes",
            sku="PREP-POTATO",
            product_type="RAW",
            usage_type="CONSUMABLE",
            base_unit="kg",
            purchase_unit="bag",
            unit_multiplier=1,
            cost_price=Decimal("100.00"),
        )
        cls.ingredient.departments.add(cls.kitchen)

    def setUp(self):
        self.stock = Stock.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            quantity=Decimal("20.000"),
        )
        self.input_layer = StockCostLayer.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            source_reference="PO-PREP-TEST",
            quantity_received=Decimal("20.000"),
            quantity_remaining=Decimal("20.000"),
            unit_cost=Decimal("100.0000"),
        )

    def prepare(self, **overrides):
        values = {
            "product": self.ingredient,
            "department": self.kitchen,
            "input_quantity": Decimal("20.000"),
            "usable_quantity": Decimal("18.000"),
            "portion_size": Decimal("0.250"),
            "user": self.user,
            "notes": "Washed, peeled and portioned",
        }
        values.update(overrides)
        return prepare_raw_ingredient(**values)

    def test_bulk_preparation_records_yield_and_returns_fifo_costed_portions(self):
        batch = self.prepare()

        self.stock.refresh_from_db()
        self.input_layer.refresh_from_db()
        output_layer = StockCostLayer.objects.get(source_reference=f"PREP-{batch.pk}")
        self.assertEqual(batch.input_quantity, Decimal("20.000"))
        self.assertEqual(batch.usable_quantity, Decimal("18.000"))
        self.assertEqual(batch.waste_quantity, Decimal("2.000"))
        self.assertEqual(batch.portion_count, 72)
        self.assertEqual(batch.total_cost, Decimal("2000.00"))
        self.assertEqual(batch.output_unit_cost, Decimal("111.1111"))
        self.assertTrue(batch.is_completed)
        self.assertEqual(self.stock.quantity, Decimal("18.000"))
        self.assertEqual(self.input_layer.quantity_remaining, Decimal("0.000"))
        self.assertEqual(output_layer.quantity_remaining, Decimal("18.000"))
        self.assertEqual(output_layer.unit_cost, Decimal("111.1111"))
        self.assertEqual(batch.input_movement.movement_type, "OUT")
        self.assertEqual(batch.input_movement.quantity, Decimal("20.000"))
        self.assertEqual(batch.output_movement.movement_type, "IN")
        self.assertEqual(batch.output_movement.quantity, Decimal("18.000"))
        self.assertEqual(
            StockMovement.objects.filter(reference__startswith=f"PREP-{batch.pk}-").count(),
            2,
        )

    def test_insufficient_bulk_stock_rolls_back_batch_movements_and_fifo(self):
        with self.assertRaises(ValidationError):
            self.prepare(input_quantity=Decimal("21.000"), usable_quantity=Decimal("19.000"))

        self.stock.refresh_from_db()
        self.input_layer.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("20.000"))
        self.assertEqual(self.input_layer.quantity_remaining, Decimal("20.000"))
        self.assertFalse(IngredientPreparationBatch.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

    def test_missing_fifo_cost_coverage_rolls_back_physical_stock(self):
        self.input_layer.delete()

        with self.assertRaises(ValidationError):
            self.prepare()

        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("20.000"))
        self.assertFalse(IngredientPreparationBatch.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

    def test_preparation_rejects_ingredient_not_assigned_to_kitchen(self):
        self.ingredient.departments.remove(self.kitchen)

        with self.assertRaises(PermissionDenied):
            self.prepare()

        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("20.000"))
        self.assertFalse(IngredientPreparationBatch.objects.exists())

    def test_preparation_rejects_non_kitchen_user(self):
        manager = User.objects.create_user(
            username="prep_manager",
            password="test-password",
            role="MANAGER",
            hotel=self.hotel,
        )

        with self.assertRaises(PermissionDenied):
            self.prepare(user=manager)

        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("20.000"))
        self.assertFalse(IngredientPreparationBatch.objects.exists())

    def test_completed_preparation_record_is_immutable(self):
        batch = self.prepare()
        batch.notes = "Attempted edit"

        with self.assertRaises(ValidationError):
            batch.save()

        batch.refresh_from_db()
        self.assertEqual(batch.notes, "Washed, peeled and portioned")

    def test_remaining_prepared_portions_follow_fifo_consumption(self):
        batch = self.prepare()
        stock_out(
            product=self.ingredient,
            department=self.kitchen,
            quantity=Decimal("0.500"),
            user=self.user,
            reason="Recipe ingredient use",
            reference="TEST-PREP-RECIPE-USE",
        )

        batch.refresh_from_db()
        self.assertEqual(batch.remaining_usable_quantity, Decimal("17.500"))
        self.assertEqual(batch.remaining_portions, 70)

    def test_head_chef_can_open_preparation_page(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("kitchen_ingredient_preparation"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ingredient Preparation")
        self.assertContains(response, "Bulk quantity issued")

    def test_regular_kitchen_staff_cannot_open_preparation_page(self):
        staff = User.objects.create_user(
            username="prep_regular_staff",
            password="test-password",
            role="KITCHEN",
            hotel=self.hotel,
            department=self.kitchen,
            is_department_head=False,
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("kitchen_ingredient_preparation"))
        self.assertEqual(response.status_code, 403)

    def test_head_chef_can_post_a_preparation_batch(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("kitchen_ingredient_preparation"),
            {
                "product": str(self.ingredient.pk),
                "input_quantity": "20.000",
                "usable_quantity": "18.000",
                "portion_size": "0.250",
                "notes": "Prepared for service",
            },
        )

        self.assertEqual(response.status_code, 302)
        batch = IngredientPreparationBatch.objects.get()
        self.assertEqual(batch.portion_count, 72)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("18.000"))
