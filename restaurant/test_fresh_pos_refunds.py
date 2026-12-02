from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from billing.models import Folio
from inventory.models import (
    Department, Hotel, Organization, Product, Stock, StockCostLayer,
)
from kitchen.models import (
    KitchenTicket, KitchenTicketItem, Recipe, RecipeVersion, RecipeVersionItem,
    RecipeIngredientReservation,
)
from kitchen.services.pos_fulfillment import (
    consume_recipe_reservations, reserve_recipe_ingredients,
)
from restaurant.models import MenuItem, POSOrder, POSOrderItem
from restaurant.workflows.refund_order import refund_order


User = get_user_model()


class FreshPOSRefundReservationTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="Fresh Refund Test Org")
        self.hotel = Hotel.objects.create(
            organization=organization, name="Fresh Refund Test Hotel"
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="FRF-R", name="Fresh Refund Restaurant",
            department_type="RESTAURANT",
        )
        self.kitchen = Department.objects.create(
            hotel=self.hotel, code="FRF-K", name="Fresh Refund Kitchen",
            department_type="KITCHEN",
        )
        self.cashier = User.objects.create_user(
            username="fresh_refund_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.chef = User.objects.create_user(
            username="fresh_refund_chef", password="test-password",
            role="KITCHEN", hotel=self.hotel, department=self.kitchen,
            is_department_head=True,
        )
        ingredient = Product.objects.create(
            hotel=self.hotel, name="Fresh Refund Yam", sku="FRF-YAM",
            product_type="RAW", usage_type="CONSUMABLE", base_unit="kg",
        )
        ingredient.departments.add(self.kitchen)
        self.stock = Stock.objects.create(
            product=ingredient, department=self.kitchen,
            quantity=Decimal("5.000"),
        )
        StockCostLayer.objects.create(
            product=ingredient, department=self.kitchen,
            source_reference="FRF-OPENING",
            quantity_received=Decimal("5.000"),
            quantity_remaining=Decimal("5.000"),
            unit_cost=Decimal("10.0000"),
        )
        finished = Product.objects.create(
            hotel=self.hotel, name="Fresh Refund Boiled Yam", sku="FRF-FOOD",
            product_type="FOOD", usage_type="RESALE", base_unit="portion",
        )
        recipe = Recipe.objects.create(name="Fresh Refund Recipe", product=finished)
        version = RecipeVersion.objects.create(
            recipe=recipe, version_number=1, status="APPROVED"
        )
        RecipeVersionItem.objects.create(
            recipe_version=version, ingredient=ingredient,
            quantity=Decimal("1.000"), unit="kg",
        )
        recipe.active_version = version
        recipe.save(update_fields=["active_version"])
        menu_item = MenuItem.objects.create(
            name="Fresh Refund Boiled Yam", product=finished,
            price=Decimal("500.00"),
        )
        folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        self.order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.cashier,
            folio=folio, status="CHARGED", is_cogs_posted=True,
        )
        POSOrderItem.objects.create(
            order=self.order, menu_item=menu_item, quantity=2,
            price=Decimal("500.00"), precooked_quantity=0, fresh_quantity=2,
        )
        ticket = KitchenTicket.objects.create(order=self.order)
        self.ticket_item = KitchenTicketItem.objects.create(
            ticket=ticket, menu_item=menu_item, quantity=2,
            fulfillment_source="MADE_TO_ORDER", recipe_version=version,
        )
        self.version = version
        self.ingredient = ingredient

    def reserve(self):
        return reserve_recipe_ingredients(
            ticket_item=self.ticket_item,
            recipe_version=self.version,
            department=self.kitchen,
        )

    @patch("restaurant.workflows.refund_order.finalize_refund")
    @patch("restaurant.workflows.refund_order.reverse_folio")
    @patch("restaurant.workflows.refund_order.reverse_payment")
    @patch("restaurant.workflows.refund_order.reverse_revenue")
    @patch("restaurant.workflows.refund_order.reverse_cogs_for_order")
    @patch("restaurant.workflows.refund_order.restore_inventory")
    def test_unstarted_fresh_order_refund_releases_reservation_without_consuming_stock(
        self, restore_inventory, reverse_cogs, reverse_revenue,
        reverse_payment, reverse_folio, finalize_refund,
    ):
        self.reserve()

        refund_order(self.order, self.cashier, "Guest cancelled before cooking")

        reservation = RecipeIngredientReservation.objects.get()
        self.stock.refresh_from_db()
        self.assertEqual(reservation.status, "RELEASED")
        self.assertEqual(self.stock.quantity, Decimal("5.000"))
        restore_inventory.assert_called_once_with(
            self.order, self.cashier, self.kitchen, self.restaurant,
            include_food=True,
        )
        reverse_cogs.assert_called_once_with(self.order, include_food=True)
        finalize_refund.assert_called_once()

    @patch("restaurant.workflows.refund_order.finalize_refund")
    @patch("restaurant.workflows.refund_order.reverse_folio")
    @patch("restaurant.workflows.refund_order.reverse_payment")
    @patch("restaurant.workflows.refund_order.reverse_revenue")
    @patch("restaurant.workflows.refund_order.reverse_cogs_for_order")
    @patch("restaurant.workflows.refund_order.record_refunded_food_waste")
    @patch("restaurant.workflows.refund_order.restore_inventory")
    def test_consumed_fresh_order_requires_prepared_waste_refund_outcome(
        self, restore_inventory, record_waste, reverse_cogs,
        reverse_revenue, reverse_payment, reverse_folio, finalize_refund,
    ):
        self.reserve()
        consume_recipe_reservations(
            ticket_item=self.ticket_item, user=self.chef
        )

        with self.assertRaisesMessage(
            ValidationError, "Fresh preparation has already started"
        ):
            refund_order(self.order, self.cashier, "Cancelled after cooking started")

        refund_order(
            self.order, self.cashier, "Cancelled after cooking started",
            kitchen_outcome="PREPARED_WASTE",
        )

        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("3.000"))
        self.assertEqual(
            RecipeIngredientReservation.objects.get().status, "CONSUMED"
        )
        restore_inventory.assert_called_once_with(
            self.order, self.cashier, self.kitchen, self.restaurant,
            include_food=False,
        )
        record_waste.assert_called_once()
        reverse_cogs.assert_called_once_with(self.order, include_food=False)
        finalize_refund.assert_called_once()
