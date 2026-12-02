from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from billing.models import Folio
from inventory.models import (
    Department, Hotel, Organization, Product, Stock, StockCostLayer, stock_out,
)
from kitchen.models import (
    KitchenTicket, KitchenTicketItem, Recipe, RecipeVersion,
    RecipeVersionItem, RecipeIngredientReservation,
)
from kitchen.services.availability import calculate_recipe_makeable_portions
from kitchen.services.pos_fulfillment import (
    consume_recipe_reservations,
    release_recipe_reservations,
    reserve_recipe_ingredients,
)
from restaurant.models import MenuItem, POSOrder
from django.contrib.auth import get_user_model


User = get_user_model()


class FreshPOSIngredientReservationTests(TestCase):
    def setUp(self):
        organization = Organization.objects.create(name="Fresh POS Reservation Org")
        self.hotel = Hotel.objects.create(
            organization=organization, name="Fresh POS Reservation Hotel"
        )
        self.kitchen = Department.objects.create(
            hotel=self.hotel, code="FPR-K", name="Fresh POS Kitchen",
            department_type="KITCHEN",
        )
        self.restaurant = Department.objects.create(
            hotel=self.hotel, code="FPR-R", name="Fresh POS Restaurant",
            department_type="RESTAURANT",
        )
        self.chef = User.objects.create_user(
            username="fresh_pos_chef", password="test-password",
            role="KITCHEN", hotel=self.hotel, department=self.kitchen,
            is_department_head=True,
        )
        self.cashier = User.objects.create_user(
            username="fresh_pos_cashier", password="test-password",
            role="RESTAURANT", hotel=self.hotel, department=self.restaurant,
        )
        self.ingredient = Product.objects.create(
            hotel=self.hotel, name="Fresh POS Yam", sku="FPR-YAM",
            product_type="RAW", usage_type="CONSUMABLE", base_unit="kg",
            cost_price=Decimal("10.00"),
        )
        self.ingredient.departments.add(self.kitchen)
        self.stock = Stock.objects.create(
            product=self.ingredient, department=self.kitchen,
            quantity=Decimal("5.000"),
        )
        self.layer = StockCostLayer.objects.create(
            product=self.ingredient, department=self.kitchen,
            source_reference="FPR-OPENING",
            quantity_received=Decimal("5.000"),
            quantity_remaining=Decimal("5.000"),
            unit_cost=Decimal("10.0000"),
        )
        finished = Product.objects.create(
            hotel=self.hotel, name="Fresh POS Boiled Yam", sku="FPR-BOILED-YAM",
            product_type="FOOD", usage_type="RESALE", base_unit="portion",
            price=Decimal("500.00"),
        )
        self.recipe = Recipe.objects.create(name="Fresh POS Boiled Yam Recipe", product=finished)
        self.version = RecipeVersion.objects.create(
            recipe=self.recipe, version_number=1, status="APPROVED"
        )
        RecipeVersionItem.objects.create(
            recipe_version=self.version, ingredient=self.ingredient,
            quantity=Decimal("1.000"), unit="kg",
        )
        self.recipe.active_version = self.version
        self.recipe.save(update_fields=["active_version"])
        menu_item = MenuItem.objects.create(
            name="Boiled Yam", product=finished, price=Decimal("500.00")
        )
        folio = Folio.objects.create(folio_type="WALKIN", hotel=self.hotel)
        order = POSOrder.objects.create(
            department=self.restaurant, created_by=self.cashier, folio=folio,
        )
        ticket = KitchenTicket.objects.create(order=order)
        self.ticket_item = KitchenTicketItem.objects.create(
            ticket=ticket, menu_item=menu_item, quantity=2,
            fulfillment_source="MADE_TO_ORDER", recipe_version=self.version,
        )

    def test_reservation_reduces_sellable_recipe_availability(self):
        reserve_recipe_ingredients(
            ticket_item=self.ticket_item,
            recipe_version=self.version,
            department=self.kitchen,
        )

        result = calculate_recipe_makeable_portions(
            recipe=self.recipe, department=self.kitchen
        )
        self.assertEqual(result["max_portions"], 3)
        self.assertEqual(
            RecipeIngredientReservation.objects.filter(
                ticket_item=self.ticket_item, status="RESERVED"
            ).count(),
            1,
        )

    def test_unrelated_kitchen_stock_out_cannot_consume_reserved_ingredients(self):
        reserve_recipe_ingredients(
            ticket_item=self.ticket_item,
            recipe_version=self.version,
            department=self.kitchen,
        )

        with self.assertRaisesMessage(
            ValidationError, "Insufficient unreserved stock"
        ):
            stock_out(
                product=self.ingredient,
                department=self.kitchen,
                quantity=Decimal("4.000"),
                user=self.chef,
                reference="TEST-OTHER-KITCHEN-ISSUE",
            )

        self.stock.refresh_from_db()
        self.layer.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("5.000"))
        self.assertEqual(self.layer.quantity_remaining, Decimal("5.000"))

    def test_unstarted_ticket_release_restores_recipe_availability(self):
        reserve_recipe_ingredients(
            ticket_item=self.ticket_item,
            recipe_version=self.version,
            department=self.kitchen,
        )

        released = release_recipe_reservations(ticket_item=self.ticket_item)

        self.assertEqual(released, 1)
        self.assertEqual(
            calculate_recipe_makeable_portions(
                recipe=self.recipe, department=self.kitchen
            )["max_portions"],
            5,
        )
        self.assertEqual(
            RecipeIngredientReservation.objects.get().status, "RELEASED"
        )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("5.000"))

    def test_kitchen_start_consumes_reserved_ingredients_once_using_fifo(self):
        reserve_recipe_ingredients(
            ticket_item=self.ticket_item,
            recipe_version=self.version,
            department=self.kitchen,
        )

        result = consume_recipe_reservations(
            ticket_item=self.ticket_item, user=self.chef
        )

        self.stock.refresh_from_db()
        self.layer.refresh_from_db()
        reservation = RecipeIngredientReservation.objects.get()
        self.assertEqual(self.stock.quantity, Decimal("3.000"))
        self.assertEqual(self.layer.quantity_remaining, Decimal("3.000"))
        self.assertEqual(result["total_cost"], Decimal("20.00"))
        self.assertEqual(reservation.status, "CONSUMED")
        self.assertEqual(reservation.quantity_consumed, Decimal("2.000"))
        self.assertIsNotNone(reservation.stock_movement_id)

        with self.assertRaises(ValidationError):
            consume_recipe_reservations(
                ticket_item=self.ticket_item, user=self.chef
            )

    @patch("accounting.services.journal.record_transaction")
    def test_kitchen_ticket_start_consumes_fresh_reservations_and_posts_raw_cogs(self, record_transaction):
        from django.urls import reverse

        reserve_recipe_ingredients(
            ticket_item=self.ticket_item,
            recipe_version=self.version,
            department=self.kitchen,
        )
        self.client.force_login(self.chef)
        response = self.client.post(
            reverse("kitchen_ticket_start", args=[self.ticket_item.ticket_id]),
            {"eta_minutes": "12"},
        )

        self.ticket_item.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.ticket_item.ticket.status, "PREPARING")
        self.assertEqual(self.stock.quantity, Decimal("3.000"))
        self.assertEqual(
            self.ticket_item.ingredient_reservations.get().status, "CONSUMED"
        )
        record_transaction.assert_called_once()
        self.assertEqual(
            record_transaction.call_args.kwargs["debit_system_key"],
            "cost_of_goods_sold",
        )
        self.assertEqual(
            record_transaction.call_args.kwargs["credit_system_key"],
            "inventory_asset",
        )
        self.assertEqual(
            record_transaction.call_args.kwargs["amount"],
            Decimal("20.00"),
        )

    def test_reservation_fails_without_enough_unreserved_ingredients(self):
        self.stock.quantity = Decimal("1.000")
        self.stock.save(update_fields=["quantity"])

        with self.assertRaises(ValidationError):
            reserve_recipe_ingredients(
                ticket_item=self.ticket_item,
                recipe_version=self.version,
                department=self.kitchen,
            )

        self.assertFalse(RecipeIngredientReservation.objects.exists())
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal("1.000"))
