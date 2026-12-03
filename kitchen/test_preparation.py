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
from kitchen.models import (
    IngredientPreparationBatch,
    PreparedIngredientStock,
    consume_prepared_ingredient,
    Recipe,
    RecipeVersion,
    RecipeVersionItem,
)
from kitchen.services.preparation import prepare_raw_ingredient
from kitchen.services.availability import calculate_recipe_makeable_portions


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
            requires_preparation=True,
            standard_portion_size=Decimal("0.250"),
            portion_unit="portion",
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
        self.assertEqual(self.stock.quantity, Decimal("0.000"))
        prepared_balance = PreparedIngredientStock.objects.get(product=self.ingredient, department=self.kitchen)
        self.assertEqual(prepared_balance.quantity, Decimal("18.000"))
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

    def test_preparation_adds_new_portions_to_existing_prepared_balance(self):
        # Existing prepared stock: 2 portions (0.500 kg).
        balance = PreparedIngredientStock.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            quantity=Decimal("0.500"),
        )
        StockCostLayer.objects.create(
            product=self.ingredient,
            department=self.kitchen,
            source_reference="PREP-OPENING-TEST",
            quantity_received=Decimal("0.500"),
            quantity_remaining=Decimal("0.500"),
            unit_cost=Decimal("100.0000"),
        )

        batch = self.prepare(
            input_quantity=Decimal("1.000"),
            usable_quantity=Decimal("2.500"),
        )

        balance.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(batch.portion_count, 10)
        self.assertEqual(balance.quantity, Decimal("3.000"))
        self.assertEqual(int(balance.quantity // Decimal("0.250")), 12)
        self.assertEqual(self.stock.quantity, Decimal("19.000"))
        self.assertEqual(batch.remaining_portions, 10)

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
        consume_prepared_ingredient(
            product=self.ingredient,
            department=self.kitchen,
            portion_quantity=Decimal("2"),
            portion_size=Decimal("0.250"),
            user=self.user,
            reference="TEST-PREP-RECIPE-USE",
        )
        prepared_balance = PreparedIngredientStock.objects.get(product=self.ingredient, department=self.kitchen)
        self.assertEqual(prepared_balance.quantity, Decimal("17.500"))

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
        self.assertEqual(self.stock.quantity, Decimal("0.000"))
        self.assertEqual(PreparedIngredientStock.objects.get(product=self.ingredient, department=self.kitchen).quantity, Decimal("18.000"))


class RecipeIngredientAvailabilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Recipe Availability Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Recipe Availability Hotel",
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel,
            code="AVAIL",
            name="Availability Kitchen",
            department_type="KITCHEN",
        )

    def make_raw(self, name, sku, unit, quantity):
        product = Product.objects.create(
            hotel=self.hotel,
            name=name,
            sku=sku,
            product_type="RAW",
            usage_type="CONSUMABLE",
            base_unit=unit,
            cost_price=Decimal("10.00"),
        )
        product.departments.add(self.kitchen)
        Stock.objects.create(
            product=product,
            department=self.kitchen,
            quantity=Decimal(quantity),
        )
        StockCostLayer.objects.create(
            product=product,
            department=self.kitchen,
            source_reference=f"AVAIL-{sku}",
            quantity_received=Decimal(quantity),
            quantity_remaining=Decimal(quantity),
            unit_cost=Decimal("10.0000"),
        )
        return product

    def make_recipe(self, name, ingredients):
        finished = Product.objects.create(
            hotel=self.hotel,
            name=name,
            sku=f"FIN-{name.upper().replace(' ', '-')}",
            product_type="FOOD",
            usage_type="RESALE",
            base_unit="portion",
            price=Decimal("500.00"),
        )
        recipe = Recipe.objects.create(name=name, product=finished)
        version = RecipeVersion.objects.create(
            recipe=recipe,
            version_number=1,
            status="APPROVED",
        )
        for ingredient, quantity in ingredients:
            RecipeVersionItem.objects.create(
                recipe_version=version,
                ingredient=ingredient,
                quantity=Decimal(quantity),
                unit=ingredient.base_unit,
            )
        recipe.active_version = version
        recipe.save(update_fields=["active_version"])
        return recipe

    def test_each_recipe_is_limited_by_its_own_ingredient_availability(self):
        yam = self.make_raw("Yam", "AVAIL-YAM", "tuber", "2.000")
        oil = self.make_raw("Vegetable Oil", "AVAIL-OIL", "litre", "0.200")
        eggs = self.make_raw("Eggs", "AVAIL-EGGS", "piece", "18.000")

        boiled_yam = self.make_recipe("Boiled Yam Availability", [(yam, "0.125")])
        fried_yam = self.make_recipe(
            "Fried Yam Availability",
            [(yam, "0.125"), (oil, "0.020")],
        )
        golden_yam = self.make_recipe(
            "Golden Yam Availability",
            [(yam, "0.125"), (oil, "0.020"), (eggs, "2.000")],
        )

        self.assertEqual(
            calculate_recipe_makeable_portions(recipe=boiled_yam, department=self.kitchen)["max_portions"],
            16,
        )
        self.assertEqual(
            calculate_recipe_makeable_portions(recipe=fried_yam, department=self.kitchen)["max_portions"],
            10,
        )
        self.assertEqual(
            calculate_recipe_makeable_portions(recipe=golden_yam, department=self.kitchen)["max_portions"],
            9,
        )

        Stock.objects.filter(product=eggs, department=self.kitchen).update(quantity=Decimal("0.000"))
        self.assertEqual(
            calculate_recipe_makeable_portions(recipe=golden_yam, department=self.kitchen)["max_portions"],
            0,
        )
        self.assertEqual(
            calculate_recipe_makeable_portions(recipe=fried_yam, department=self.kitchen)["max_portions"],
            10,
        )

    def test_prepared_raw_yield_counts_toward_recipe_availability(self):
        yam = self.make_raw("Prepared Yam", "AVAIL-PREP-YAM", "kg", "2.000")
        StockCostLayer.objects.create(
            product=yam,
            department=self.kitchen,
            source_reference="AVAIL-OPENING",
            quantity_received=Decimal("2.000"),
            quantity_remaining=Decimal("2.000"),
            unit_cost=Decimal("10.0000"),
        )
        chef = User.objects.create_user(
            username="availability_chef",
            password="test-password",
            role="KITCHEN",
            hotel=self.hotel,
            department=self.kitchen,
            is_department_head=True,
        )
        yam.requires_preparation = True
        yam.standard_portion_size = Decimal("0.125")
        yam.portion_unit = "portion"
        yam.save(update_fields=["requires_preparation", "standard_portion_size", "portion_unit"])
        recipe = self.make_recipe("Prepared Yam Recipe", [(yam, "0.125")])
        prepared_item = recipe.active_version.items.get(ingredient=yam)
        prepared_item.quantity = Decimal("1.000")
        prepared_item.unit = "portion"
        prepared_item.requires_preparation = True
        prepared_item.portion_size = Decimal("0.125")
        prepared_item.portion_unit = "portion"
        prepared_item.save(update_fields=["quantity", "unit", "requires_preparation", "portion_size", "portion_unit"])
        prepare_raw_ingredient(
            product=yam,
            department=self.kitchen,
            input_quantity=Decimal("2.000"),
            usable_quantity=Decimal("1.500"),
            portion_size=Decimal("0.125"),
            user=chef,
        )

        result = calculate_recipe_makeable_portions(
            recipe=recipe,
            department=self.kitchen,
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["max_portions"], 12)

    def test_uncosted_raw_stock_is_not_promised_as_fresh_pos_availability(self):
        yam = Product.objects.create(
            hotel=self.hotel,
            name="Uncosted Availability Yam",
            sku="AVAIL-UNCOSTED-YAM",
            product_type="RAW",
            usage_type="CONSUMABLE",
            base_unit="kg",
            cost_price=Decimal("10.00"),
        )
        yam.departments.add(self.kitchen)
        Stock.objects.create(
            product=yam, department=self.kitchen, quantity=Decimal("5.000")
        )
        recipe = self.make_recipe("Uncosted Availability Recipe", [(yam, "0.250")])

        result = calculate_recipe_makeable_portions(
            recipe=recipe, department=self.kitchen
        )

        self.assertFalse(result["available"])
        self.assertEqual(result["max_portions"], 0)

    def test_inactive_or_unapproved_recipe_is_not_available(self):
        yam = self.make_raw("Availability Yam", "AVAIL-INACTIVE-YAM", "kg", "5.000")
        recipe = self.make_recipe("Unapproved Recipe", [(yam, "0.250")])
        recipe.active_version.status = "DRAFT"
        recipe.active_version.save(update_fields=["status"])

        result = calculate_recipe_makeable_portions(
            recipe=recipe,
            department=self.kitchen,
        )
        self.assertFalse(result["available"])
        self.assertEqual(result["max_portions"], 0)
        self.assertEqual(result["reason"], "NO_APPROVED_RECIPE")
