from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from billing.models import Folio
from inventory.models import Department, Hotel, Organization, Product, Stock
from kitchen.models import (
    KitchenTicketItem, Recipe, RecipeVersion, RecipeVersionItem,
)
from restaurant.models import MenuItem, POSOrder, POSOrderItem


User = get_user_model()


class POSPrecookedFirstFulfillmentTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="POS Fulfillment Split Org")
        self.hotel = Hotel.objects.create(
            organization=organization, name="POS Fulfillment Split Hotel"
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="PFS-R", name="POS Fulfillment Restaurant",
            department_type="RESTAURANT",
        )
        # Hotel setup may provision its standard Kitchen department automatically.
        # Use the same active Kitchen that POSOrder.charge_order() resolves.
        self.kitchen = (
            Department.objects.filter(
                hotel=self.hotel, department_type="KITCHEN", is_active=True
            ).first()
        )
        if not self.kitchen:
            self.kitchen = Department.objects.create(
                hotel=self.hotel, code="PFS-K", name="POS Fulfillment Kitchen",
                department_type="KITCHEN",
            )
        self.cashier = User.objects.create_user(
            username="pos_split_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.ingredient = Product.objects.create(
            hotel=self.hotel, name="POS Split Ingredient", sku="PFS-RAW",
            product_type="RAW", usage_type="CONSUMABLE", base_unit="kg",
        )
        self.ingredient.departments.add(self.kitchen)
        finished = Product.objects.create(
            hotel=self.hotel, name="POS Split Food", sku="PFS-FOOD",
            product_type="FOOD", usage_type="RESALE", base_unit="portion",
        )
        self.recipe = Recipe.objects.create(name="POS Split Recipe", product=finished)
        self.version = RecipeVersion.objects.create(
            recipe=self.recipe, version_number=1, status="APPROVED"
        )
        RecipeVersionItem.objects.create(
            recipe_version=self.version, ingredient=self.ingredient,
            quantity=Decimal("0.250"), unit="kg",
        )
        self.recipe.active_version = self.version
        self.recipe.save(update_fields=["active_version"])
        self.menu_item = MenuItem.objects.create(
            name="POS Split Food", product=finished, price=Decimal("500.00")
        )
        self.finished_stock = Stock.objects.create(
            product=finished, department=self.kitchen, quantity=Decimal("2.000")
        )
        folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        self.order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.cashier, folio=folio,
        )
        self.order_item = POSOrderItem.objects.create(
            order=self.order, menu_item=self.menu_item, quantity=4,
            price=Decimal("500.00"),
        )

    @patch("kitchen.services.pos_fulfillment.reserve_recipe_ingredients")
    @patch("restaurant.models.Charge.objects.create")
    @patch("restaurant.models.stock_out")
    def test_order_uses_finished_stock_first_and_reserves_only_the_shortfall(
        self, stock_out_mock, charge_create, reserve_mock
    ):
        stock_out_mock.return_value = {"total_cost": Decimal("200.00")}

        # Verify the test fixture before exercising the POS fulfilment path.
        self.finished_stock.refresh_from_db()
        self.menu_item.refresh_from_db()
        self.assertEqual(self.finished_stock.quantity, Decimal("2.000"))
        self.assertEqual(self.menu_item.product_id, self.finished_stock.product_id)
        self.assertEqual(self.menu_item.product.usage_type, "RESALE")
        self.assertTrue(self.menu_item.product.is_stock_item())
        resolved_kitchen = Department.objects.filter(
            hotel=self.hotel, department_type="KITCHEN", is_active=True
        ).first()
        self.assertEqual(resolved_kitchen, self.kitchen)
        self.assertEqual(
            Stock.objects.filter(
                product=self.menu_item.product, department=resolved_kitchen
            ).values_list("quantity", flat=True).first(),
            Decimal("2.000"),
        )

        self.order.charge_order()

        self.order_item.refresh_from_db()
        ticket = self.order.kitchen_ticket
        lines = list(ticket.items.order_by("fulfillment_source"))
        self.assertEqual(self.order_item.precooked_quantity, 2)
        self.assertEqual(self.order_item.fresh_quantity, 2)
        self.assertEqual(self.order_item.cost_at_sale, Decimal("100.000000"))
        self.assertEqual(len(lines), 2)

        precooked = next(line for line in lines if line.fulfillment_source == "PRECOOKED")
        fresh = next(line for line in lines if line.fulfillment_source == "MADE_TO_ORDER")
        self.assertEqual(precooked.quantity, 2)
        self.assertEqual(fresh.quantity, 2)
        self.assertEqual(fresh.recipe_version_id, self.version.pk)
        stock_out_mock.assert_called_once()
        self.assertEqual(stock_out_mock.call_args.kwargs["quantity"], 2)
        self.assertEqual(stock_out_mock.call_args.kwargs["department"], self.kitchen)
        reserve_mock.assert_called_once()
        self.assertEqual(reserve_mock.call_args.kwargs["ticket_item"], fresh)
        charge_create.assert_called_once()
