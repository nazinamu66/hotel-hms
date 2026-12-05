from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounting.models import Account, JournalEntry, JournalLine
from inventory.models import (
    Department, Hotel, Organization, Product, Stock, StockCostLayer, StockMovement,
)
from kitchen.models import (
    KitchenOpeningStockBatch, KitchenOpeningStockLine,
    PreparedIngredientStock, PreparedIngredientCostLayer,
    PreparedIngredientMovement,
)
from kitchen.services.opening_stock import post_kitchen_opening_stock

User = get_user_model()


class KitchenOpeningStockPostingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Kitchen Opening Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization, name="Kitchen Opening Test Hotel"
        )
        cls.kitchen = Department.objects.create(
            hotel=cls.hotel, code="KOS", name="Opening Test Kitchen",
            department_type="KITCHEN",
        )
        cls.chef = User.objects.create_user(
            username="kitchen_opening_chef", password="test-password",
            role="KITCHEN", hotel=cls.hotel, department=cls.kitchen,
            is_department_head=True,
        )

        cls.yam = Product.objects.create(
            hotel=cls.hotel, name="Opening Yam", sku="OPEN-YAM",
            product_type="RAW", usage_type="CONSUMABLE", base_unit="tuber",
            cost_price=Decimal("5000.00"), requires_preparation=True,
            standard_portion_size=Decimal("1.000"), portion_unit="portion",
        )
        cls.food = Product.objects.create(
            hotel=cls.hotel, name="Opening Boiled Yam", sku="OPEN-BOILED-YAM",
            product_type="FOOD", usage_type="RESALE", base_unit="portion",
        )
        cls.yam.departments.add(cls.kitchen)
        cls.food.departments.add(cls.kitchen)

        for key, code, name, account_type in (
            ("inventory_asset", "1500", "Inventory Asset", "inventory"),
            ("finished_goods_inventory", "1510", "Finished Goods Inventory", "inventory"),
            ("opening_balance_equity", "3000", "Opening Balance Equity", "equity"),
        ):
            Account.objects.get_or_create(
                hotel=cls.hotel,
                system_key=key,
                defaults={
                    "code": code,
                    "name": name,
                    "account_type": account_type,
                    "is_system": True,
                    "is_active": True,
                },
            )

    def entries(self):
        return [
            {"product_id": self.yam.pk, "kind": "BULK",
             "quantity": Decimal("1.000"), "unit_cost": Decimal("5000.0000")},
            {"product_id": self.yam.pk, "kind": "PREPARED",
             "quantity": Decimal("6.000"), "unit_cost": Decimal("3000.0000")},
            {"product_id": self.food.pk, "kind": "FOOD",
             "quantity": Decimal("2.000"), "unit_cost": Decimal("4000.0000")},
        ]

    def post(self):
        return post_kitchen_opening_stock(
            department=self.kitchen, opening_date=timezone.localdate(),
            entries=self.entries(), user=self.chef,
        )

    def test_posts_bulk_prepared_and_finished_food_as_separate_balances(self):
        batch = self.post()

        bulk = Stock.objects.get(product=self.yam, department=self.kitchen)
        prepared = PreparedIngredientStock.objects.get(
            product=self.yam, department=self.kitchen
        )
        food = Stock.objects.get(product=self.food, department=self.kitchen)

        self.assertEqual(bulk.quantity, Decimal("1.000"))
        self.assertEqual(prepared.quantity, Decimal("6.000"))
        self.assertEqual(food.quantity, Decimal("2.000"))

        bulk_layer = StockCostLayer.objects.get(product=self.yam, department=self.kitchen)
        prepared_layer = PreparedIngredientCostLayer.objects.get(
            product=self.yam, department=self.kitchen
        )
        food_layer = StockCostLayer.objects.get(product=self.food, department=self.kitchen)

        self.assertEqual(bulk_layer.quantity_remaining, Decimal("1.000"))
        self.assertEqual(bulk_layer.unit_cost, Decimal("5000.0000"))
        self.assertTrue(bulk_layer.is_opening_balance)
        self.assertEqual(prepared_layer.quantity_remaining, Decimal("6.000"))
        self.assertEqual(prepared_layer.unit_cost, Decimal("3000.0000"))
        self.assertIsNone(prepared_layer.preparation_batch_id)
        self.assertEqual(prepared_layer.opening_batch_id, batch.pk)
        self.assertEqual(food_layer.quantity_remaining, Decimal("2.000"))
        self.assertEqual(food_layer.unit_cost, Decimal("4000.0000"))
        self.assertTrue(food_layer.is_opening_balance)

        prepared_movement = PreparedIngredientMovement.objects.get(
            product=self.yam, department=self.kitchen
        )
        self.assertEqual(prepared_movement.movement_type, "IN")
        self.assertEqual(prepared_movement.quantity, Decimal("6.000"))
        self.assertEqual(prepared_movement.opening_batch_id, batch.pk)

        self.assertEqual(
            StockMovement.objects.filter(
                to_department=self.kitchen, movement_type="IN"
            ).count(),
            2,
        )
        self.assertEqual(batch.total_value, Decimal("31000.00"))
        self.assertEqual(batch.lines.count(), 3)

        journal = batch.journal_entry
        lines = list(journal.lines.select_related("account"))
        self.assertEqual(sum((line.debit for line in lines), Decimal("0.00")), Decimal("31000.00"))
        self.assertEqual(sum((line.credit for line in lines), Decimal("0.00")), Decimal("31000.00"))
        self.assertEqual(
            sum((line.debit for line in lines if line.account.system_key == "inventory_asset"), Decimal("0.00")),
            Decimal("23000.00"),
        )
        self.assertEqual(
            sum((line.debit for line in lines if line.account.system_key == "finished_goods_inventory"), Decimal("0.00")),
            Decimal("8000.00"),
        )
        self.assertEqual(
            sum((line.credit for line in lines if line.account.system_key == "opening_balance_equity"), Decimal("0.00")),
            Decimal("31000.00"),
        )

    def test_second_posting_is_rejected_without_duplicate_stock_or_journal(self):
        self.post()
        with self.assertRaises(ValidationError):
            self.post()

        self.assertEqual(KitchenOpeningStockBatch.objects.filter(department=self.kitchen).count(), 1)
        self.assertEqual(JournalEntry.objects.filter(hotel=self.hotel, entry_type="OPENING").count(), 1)
        self.assertEqual(StockMovement.objects.filter(to_department=self.kitchen).count(), 2)
        self.assertEqual(
            PreparedIngredientMovement.objects.filter(department=self.kitchen).count(), 1
        )

    def test_invalid_prepared_cost_rolls_back_everything(self):
        entries = self.entries()
        entries[1]["unit_cost"] = Decimal("0.0000")

        with self.assertRaises(ValidationError):
            post_kitchen_opening_stock(
                department=self.kitchen, opening_date=timezone.localdate(),
                entries=entries, user=self.chef,
            )

        self.assertFalse(KitchenOpeningStockBatch.objects.exists())
        self.assertFalse(Stock.objects.filter(department=self.kitchen).exists())
        self.assertFalse(PreparedIngredientStock.objects.filter(department=self.kitchen).exists())
        self.assertFalse(StockMovement.objects.filter(to_department=self.kitchen).exists())
        self.assertFalse(JournalEntry.objects.filter(hotel=self.hotel).exists())

    def test_existing_bulk_stock_prevents_opening_without_partial_changes(self):
        Stock.objects.create(
            product=self.yam, department=self.kitchen, quantity=Decimal("1.000")
        )

        with self.assertRaises(ValidationError):
            self.post()

        self.assertFalse(KitchenOpeningStockBatch.objects.exists())
        self.assertFalse(StockMovement.objects.filter(to_department=self.kitchen).exists())
        self.assertFalse(JournalEntry.objects.filter(hotel=self.hotel).exists())

    def test_opening_stock_view_converts_purchase_units_and_purchase_cost(self):
        crate_item = Product.objects.create(
            hotel=self.hotel, name="Opening Eggs", sku="OPEN-EGGS",
            product_type="RAW", usage_type="CONSUMABLE",
            base_unit="piece", purchase_unit="crate",
            purchase_cost=Decimal("3000.00"), unit_multiplier=30,
            cost_price=Decimal("100.00"),
        )
        crate_item.departments.add(self.kitchen)
        self.client.force_login(self.chef)

        response = self.client.post(reverse("kitchen_opening_stock"), {
            "opening_date": timezone.localdate().isoformat(),
            f"bulk_{crate_item.pk}": "5",
            f"bulk_cost_{crate_item.pk}": "3000",
            f"bulk_{self.yam.pk}": "0",
            f"bulk_cost_{self.yam.pk}": "5000",
            f"prepared_{self.yam.pk}": "0",
            f"prepared_cost_{self.yam.pk}": "",
            f"food_{self.food.pk}": "0",
            f"food_cost_{self.food.pk}": "0",
        })

        self.assertEqual(response.status_code, 302)
        stock = Stock.objects.get(product=crate_item, department=self.kitchen)
        layer = StockCostLayer.objects.get(product=crate_item, department=self.kitchen)
        line = KitchenOpeningStockLine.objects.get(
            batch__department=self.kitchen, product=crate_item, line_type="BULK"
        )
        self.assertEqual(stock.quantity, Decimal("150.000"))
        self.assertEqual(layer.quantity_remaining, Decimal("150.000"))
        self.assertEqual(layer.unit_cost, Decimal("100.0000"))
        self.assertEqual(line.quantity, Decimal("150"))
        self.assertEqual(line.unit_cost, Decimal("100"))
        self.assertEqual(line.total_value, Decimal("15000.00"))
